"""Real time for the browsers: one Server-Sent Events stream per open tab.

The database announces each change (migration 0036: NOTIFY "chat_live" with only a kind and a
conversation id). One listening connection per API process receives them and hands them to every open
stream. The browser then reloads what it shows through the normal endpoints, so permissions stay where
they are and nothing private travels here. If the listener is down, the browsers are told
(`live: false`) and go back to asking every few seconds, as before."""
import asyncio
import json
import logging
from contextlib import asynccontextmanager, suppress

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse

from ...shared.config import settings
from ..social_live.security import require_scope

log = logging.getLogger(__name__)
router = APIRouter(prefix='/api/live', tags=['live'])
reader = require_scope('wa:read')

TOPIC = 'chat_live'
TRIGGER_NAMES = ('chat_messages_live', 'chat_conversations_live', 'crm_pipeline_cards_live',
                 'phone_registry_live')                     # migration 0036
HEARTBEAT_S = 20         # a comment line now and then keeps proxies from closing a quiet stream
LIFETIME_S = 600         # the browser reconnects with a fresh token (Clerk tokens are short-lived)
QUEUE_SIZE = 200
RETRY_S = 5

_streams: set[asyncio.Queue] = set()
_state = {'up': False}


def is_up() -> bool:
    return _state['up']


def publish(event: dict) -> None:
    for queue in list(_streams):
        try:
            queue.put_nowait(event)
        except asyncio.QueueFull:
            # A tab that cannot keep up is told to reload everything instead of every change.
            while not queue.empty():
                queue.get_nowait()
            queue.put_nowait({'k': 'resync'})


def _heard(_connection, _pid, _channel, payload: str) -> None:
    try:
        event = json.loads(payload)
    except ValueError:
        return
    if isinstance(event, dict):
        publish({'k': str(event.get('k', ''))[:2], 'c': event.get('c') if isinstance(event.get('c'), int) else None})


def _dsn() -> str | None:
    url = settings.database_url
    if not url.startswith('postgresql'):
        return None
    return 'postgresql://' + url.split('://', 1)[1]


async def _listen(dsn: str) -> None:
    import asyncpg
    while True:
        connection = None
        try:
            connection = await asyncpg.connect(dsn)
            installed = await connection.fetchval(
                'SELECT count(*) FROM pg_trigger WHERE tgname = ANY($1::text[])', list(TRIGGER_NAMES))
            if installed != len(TRIGGER_NAMES):
                # Without the announcements the browsers must keep polling: do not claim to be live.
                log.warning('Live updates off: %s of %s database triggers found', installed, len(TRIGGER_NAMES))
                await asyncio.sleep(300)
                continue
            await connection.add_listener(TOPIC, _heard)
            _state['up'] = True
            publish({'k': 'resync'})                        # whatever happened while we were away
            log.info('Live updates listening')
            while not connection.is_closed():
                await asyncio.sleep(HEARTBEAT_S)
                await connection.execute('SELECT 1')
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning('Live updates listener down (%s); retrying', type(exc).__name__)
        finally:
            if _state['up']:
                _state['up'] = False
                publish({'k': 'down'})
            if connection is not None:
                with suppress(Exception):
                    await connection.close()
        await asyncio.sleep(RETRY_S)


@asynccontextmanager
async def listening():
    dsn = _dsn()
    task = asyncio.create_task(_listen(dsn)) if dsn else None
    try:
        yield
    finally:
        if task:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task


def frame(event: dict) -> str:
    return f'data: {json.dumps(event, separators=(",", ":"))}\n\n'


async def events(lifetime: float | None = None, heartbeat: float | None = None):
    lifetime, heartbeat = lifetime or LIFETIME_S, heartbeat or HEARTBEAT_S
    queue: asyncio.Queue = asyncio.Queue(QUEUE_SIZE)
    _streams.add(queue)
    loop = asyncio.get_running_loop()
    try:
        yield f'retry: {RETRY_S * 1000}\n\n'
        yield frame({'k': 'hello', 'live': is_up()})
        end = loop.time() + lifetime
        while (left := end - loop.time()) > 0:
            try:
                event = await asyncio.wait_for(queue.get(), min(heartbeat, left))
            except TimeoutError:
                yield ': ping\n\n'
                continue
            yield frame(event)
    finally:
        _streams.discard(queue)


# No database session here on purpose: a stream stays open for minutes.
@router.get('/stream')
async def stream(who=Depends(reader)):
    return StreamingResponse(events(), media_type='text/event-stream', headers={
        'Cache-Control': 'no-store', 'X-Accel-Buffering': 'no', 'Connection': 'keep-alive'})
