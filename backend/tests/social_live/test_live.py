"""Real time: the stream hands every database announcement to every open tab, with only ids."""
import json

import pytest
from fastapi import HTTPException

from livepulse.modules.chat import live
from livepulse.shared import auth as clerk


@pytest.fixture
def people(monkeypatch):
    monkeypatch.setattr(clerk, 'clerk_configured', lambda: True)

    def verify(token):
        if token != 'ana':
            raise HTTPException(401)
        return {'id': 'ana', 'role': 'asesor'}

    monkeypatch.setattr(clerk, 'verify_token', verify)


def auth(user):
    return {'Authorization': f'Bearer {user}'}


def data(frame: str) -> dict:
    assert frame.startswith('data: ')
    return json.loads(frame[len('data: '):])


async def test_an_open_stream_gets_each_change_and_a_ping_when_quiet(monkeypatch):
    monkeypatch.setattr(live, '_state', {'up': True})
    stream = live.events(lifetime=5, heartbeat=0.05)
    assert (await anext(stream)).startswith('retry: ')
    assert data(await anext(stream)) == {'k': 'hello', 'live': True}
    live._heard(None, 1, live.TOPIC, '{"k": "m", "c": 42}')
    assert data(await anext(stream)) == {'k': 'm', 'c': 42}
    assert await anext(stream) == ': ping\n\n'
    await stream.aclose()
    assert not live._streams                                   # a closed tab is forgotten


async def test_the_stream_ends_so_the_browser_reconnects_with_a_fresh_token():
    frames = [f async for f in live.events(lifetime=0.1, heartbeat=0.02)]
    assert frames[1].startswith('data: ') and frames[-1] == ': ping\n\n'


async def test_a_tab_that_falls_behind_is_told_to_reload_everything():
    stream = live.events(lifetime=5, heartbeat=5)
    await anext(stream), await anext(stream)
    for i in range(live.QUEUE_SIZE + 5):
        live.publish({'k': 'm', 'c': i})
    assert data(await anext(stream)) == {'k': 'resync'}
    await stream.aclose()


async def test_only_ids_travel_whatever_the_database_sends():
    stream = live.events(lifetime=5, heartbeat=5)
    await anext(stream), await anext(stream)
    live._heard(None, 1, live.TOPIC, '{"k": "message", "c": "Rosa", "body": "secreto"}')
    live._heard(None, 1, live.TOPIC, 'no es json')
    live._heard(None, 1, live.TOPIC, '{"k": "r", "c": null}')
    assert data(await anext(stream)) == {'k': 'me', 'c': None}
    assert data(await anext(stream)) == {'k': 'r', 'c': None}
    await stream.aclose()


async def test_the_stream_needs_a_signed_in_person_with_chat_access(env, people):
    client, _ = env
    assert (await client.get('/api/live/stream')).status_code == 401
    assert (await client.get('/api/live/stream', headers=auth('nadie'))).status_code == 401


async def test_a_signed_in_person_gets_an_event_stream(env, people, monkeypatch):
    client, _ = env
    monkeypatch.setattr(live, 'LIFETIME_S', 0.1)
    monkeypatch.setattr(live, 'HEARTBEAT_S', 0.05)
    got = await client.get('/api/live/stream', headers=auth('ana'))
    assert got.status_code == 200 and got.headers['content-type'].startswith('text/event-stream')
    assert got.headers['x-accel-buffering'] == 'no' and '"k":"hello"' in got.text


async def test_without_postgres_nothing_listens_and_tabs_keep_polling(monkeypatch):
    monkeypatch.setattr(live.settings, 'database_url', 'sqlite+aiosqlite://')
    async with live.listening():
        assert not live.is_up()
    monkeypatch.setattr(live.settings, 'database_url', 'postgresql+asyncpg://u:p@db:5432/x')
    assert live._dsn() == 'postgresql://u:p@db:5432/x'


class FakeConnection:
    def __init__(self, triggers):
        self.triggers, self.listening, self.closed = triggers, [], False

    async def fetchval(self, sql, names):
        return self.triggers

    async def add_listener(self, topic, callback):
        self.listening.append((topic, callback))

    def is_closed(self):
        return self.closed

    async def execute(self, sql):
        self.closed = True                                  # the connection drops after one check

    async def close(self):
        self.closed = True


async def run_listener(monkeypatch, connection):
    import asyncio

    import asyncpg

    async def connect(dsn):
        return connection

    monkeypatch.setattr(asyncpg, 'connect', connect)
    monkeypatch.setattr(live, 'HEARTBEAT_S', 0.01)
    monkeypatch.setattr(live, 'RETRY_S', 10)
    seen = []
    monkeypatch.setattr(live, 'publish', lambda event: seen.append(event))
    task = asyncio.create_task(live._listen('postgresql://x'))
    states = []
    for _ in range(20):
        await asyncio.sleep(0.005)
        states.append(live.is_up())
    task.cancel()
    return states, seen


async def test_the_listener_goes_live_only_when_the_database_triggers_exist(monkeypatch):
    monkeypatch.setattr(live, '_state', {'up': False})
    states, seen = await run_listener(monkeypatch, FakeConnection(triggers=2))
    assert not any(states) and seen == []                   # migration incomplete: keep polling

    connection = FakeConnection(triggers=len(live.TRIGGER_NAMES))
    states, seen = await run_listener(monkeypatch, connection)
    assert connection.listening[0][0] == live.TOPIC
    assert True in states and states[-1] is False           # up, then down when the connection drops
    assert seen == [{'k': 'resync'}, {'k': 'down'}]
