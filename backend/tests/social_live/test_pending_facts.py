from datetime import datetime, timezone

from sqlalchemy import select, text

from livepulse.entrypoints.worker import process_batch
from livepulse.modules.analytics.models import EventFact
from livepulse.modules.broadcasts.models import Broadcast, RawEvent


async def test_pending_queue_and_periodic_repair(env):
    _, factory = env
    now = datetime.now(timezone.utc)
    async with factory() as s, s.begin():
        conn = await s.connection()
        await conn.run_sync(EventFact.__table__.create)
        s.add(Broadcast(id=1, account_id='medical', tiktok_username='test', started_at=now))
        for key in ['a', 'b', 'missing', 'unlinked']:
            s.add(RawEvent(event_id=key, account_id='medical', type='like', occurred_at=now,
                           broadcast_id=None if key == 'unlinked' else 1,
                           processed_at=now if key == 'missing' else None))
        plan = await s.execute(text('EXPLAIN QUERY PLAN SELECT * FROM raw_events '
                                    'WHERE processed_at IS NULL AND broadcast_id IS NOT NULL '
                                    'ORDER BY occurred_at, event_id LIMIT 100'))
        assert any('ix_raw_events_pending' in row[-1] for row in plan)
    assert await process_batch(factory, limit=1) == 1
    async with factory() as s, s.begin():
        (await s.get(RawEvent, 'a')).processed_at = None
    assert await process_batch(factory) == 2
    assert await process_batch(factory) == 0
    async with factory() as s:
        assert (await s.get(RawEvent, 'a')).processed_at is not None
        assert await s.get(EventFact, 'missing') is None
    assert await process_batch(factory, reconcile=True) == 1
    assert await process_batch(factory, reconcile=True) == 0
    async with factory() as s:
        assert set(await s.scalars(select(EventFact.event_id))) == {'a', 'b', 'missing'}
