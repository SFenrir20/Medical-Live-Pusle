"""Process events transactionally; failures leave events available for retry."""
import asyncio
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import exists, select
from sqlalchemy.dialects.postgresql import insert

from ..modules.analytics.models import EventFact, MonitorState
from ..modules.analytics.processor import handle_event  # noqa: F401
from ..modules.automation import broadcasts as broadcast_sender
from ..modules.automation import engine as flow_engine
from ..modules.broadcasts.models import RawEvent
from ..modules.crm import autopipeline, lolcli_sync, reminders
from ..modules.social_live import distribution
from ..modules.social_live.publisher import publish_batch
from ..modules.social_live.retention import purge_expired
from ..modules.whatsapp import cloud_send
from ..shared.config import settings
from ..shared.db import SessionLocal

log = logging.getLogger(__name__)


async def process_batch(factory=SessionLocal, limit=100, *, reconcile=False):
    # The processor writes the fact and processed_at in the same transaction.
    # Only the periodic repair needs to compare historical rows against event_facts.
    pending = RawEvent.processed_at.is_(None)
    if reconcile:
        pending = ~exists(select(EventFact.event_id).where(EventFact.event_id == RawEvent.event_id))
    async with factory() as session, session.begin():
        rows = (await session.scalars(select(RawEvent.event_id).where(
            RawEvent.broadcast_id.is_not(None), pending)
            .order_by(RawEvent.occurred_at, RawEvent.event_id).limit(limit)
            .with_for_update(skip_locked=True))).all()
        for event_id in rows:
            await handle_event(session, event_id)
    return len(rows)


async def run_forever(poll_s=2):
    last_purge = None
    next_repair = datetime.now(timezone.utc) + timedelta(minutes=5)
    appointment_cursor = 0
    next_lolcli = next_reminders = datetime.now(timezone.utc)
    while True:
        if appointment_cursor is not None:
            try:
                appointment_cursor, moved = await autopipeline.backfill_batch(SessionLocal, appointment_cursor)
                log.info('Appointment history: moved=%d complete=%s', moved, appointment_cursor is None)
            except Exception:
                log.exception('Appointment history failed; will retry next tick')
        try:
            processed = await process_batch()
            now = datetime.now(timezone.utc)
            if not processed and now >= next_repair:
                next_repair = now + timedelta(minutes=15)  # also throttle failed repairs
                repaired = await process_batch(reconcile=True)
                if repaired < 100:
                    next_repair = now + timedelta(days=1)
        except Exception:
            log.exception('Event processing failed; transaction rolled back')
        try:
            # Separate step: a bad legacy event must not stop the Social Live reports.
            await publish_batch(SessionLocal)
            try:
                await distribution.run(SessionLocal)  # reparto automático entre conectados
            except Exception:
                log.exception('Automatic distribution failed; will retry on the next tick')
            try:
                await flow_engine.tick(SessionLocal)        # flows whose wait is over
                await broadcast_sender.tick(SessionLocal)    # next batch of each broadcast
            except Exception:
                log.exception('Automation tick failed; will retry on the next tick')
            try:
                await cloud_send.recover(SessionLocal)       # chat messages the API could not send
            except Exception:
                log.exception('WhatsApp send recovery failed; will retry on the next tick')
            now = datetime.now(timezone.utc)
            if settings.lolcli_sync and now >= next_lolcli:
                next_lolcli = now + lolcli_sync.EVERY
                try:
                    await lolcli_sync.run(SessionLocal)      # Asistió from LOLCLI (read-only)
                except Exception:
                    log.exception('LOLCLI funnel sync failed; will retry on the next pass')
            if now >= next_reminders:
                next_reminders = now + timedelta(minutes=1)
                try:
                    await reminders.run(SessionLocal)        # appointment reminders (template)
                except Exception:
                    log.exception('Appointment reminders failed; will retry on the next pass')
            if last_purge is None or now - last_purge >= timedelta(days=1):
                # Daily: drop comment detail past COMMENTS_RETENTION_DAYS; metrics stay.
                await purge_expired(SessionLocal)
                last_purge = now
            async with SessionLocal() as session, session.begin():
                now = datetime.now(timezone.utc)
                await session.execute(insert(MonitorState).values(
                    account_id='worker', status='running', observed_at=now).on_conflict_do_update(
                    index_elements=['account_id'], set_={'status': 'running', 'observed_at': now}))
        except Exception:
            log.exception('Social Live publishing failed; transaction rolled back')
        await asyncio.sleep(poll_s)


if __name__ == '__main__':
    asyncio.run(run_forever())
