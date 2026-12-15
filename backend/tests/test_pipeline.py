"""PostgreSQL acceptance tests for lifecycle, processing and staff access."""
import asyncio
import os
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi import Header
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from livepulse.entrypoints.api import app
from livepulse.entrypoints.worker import process_batch
from livepulse.modules.analytics.models import EventFact, Lead, LeadAlias, LeadPhone
from livepulse.modules.analytics.processor import handle_event
from livepulse.modules.analytics.reporting import lives
from livepulse.modules.broadcasts.lifecycle import BroadcastStore
from livepulse.modules.broadcasts.models import Broadcast, RawEvent
from livepulse.shared.auth import get_current_user
from livepulse.shared.config import settings
from livepulse.shared.db import Base, get_session

pytestmark = pytest.mark.skipif(not os.environ.get('DATABASE_URL'), reason='PostgreSQL required')
T = datetime(2026, 10, 7, 19, tzinfo=timezone.utc)


@pytest.fixture
async def database(monkeypatch):
    schema = 'pipeline_' + uuid4().hex
    url = os.environ['DATABASE_URL']
    admin = create_async_engine(url)
    async with admin.begin() as connection:
        await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_async_engine(url, connect_args={'server_settings': {'search_path': schema}})
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    monkeypatch.setattr(settings, 'admin_user_ids', ['boss'])
    monkeypatch.setattr(settings, 'medical360_token', 'server-secret')
    async def session():
        async with factory() as value:
            yield value
    def user(x_test_user: str = Header(default='ana'), x_test_role: str = Header(default='')):
        # The role Clerk would carry in the session token.
        return {'id': x_test_user, 'role': x_test_role or None}
    app.dependency_overrides[get_session] = session
    app.dependency_overrides[get_current_user] = user
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
            yield factory, client
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()
        async with admin.begin() as connection:
            await connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await admin.dispose()


async def test_lifecycle_survives_restart_room_change_and_offline_grace(database):
    factory, _ = database
    store = BroadcastStore(factory)
    first = await store.connected('medical', 'room1', T)
    assert await BroadcastStore(factory).connected('medical', 'room1', T + timedelta(seconds=5)) == first
    async with store.lease('medical') as owned:
        assert owned
        async with store.lease('medical') as second:
            assert not second
    new = await store.connected('medical', 'room2', T + timedelta(hours=1))
    assert new != first
    await store.observed('medical', 'offline', T + timedelta(hours=2))
    await store.touch('medical', T + timedelta(hours=2, seconds=50))
    async with factory() as s:
        assert (await s.get(Broadcast, new)).ended_at is None
    await store.observed('medical', 'error', T + timedelta(hours=2, seconds=70), 'Timeout')
    await store.observed('medical', 'offline', T + timedelta(hours=2, seconds=130))
    async with factory() as s:
        assert (await s.get(Broadcast, new)).ended_at is None
    await store.observed('medical', 'offline', T + timedelta(hours=2, seconds=260))
    async with factory() as s:
        assert (await s.get(Broadcast, first)).end_confirmed is False
        assert (await s.get(Broadcast, new)).end_confirmed is True


async def test_pipeline_retries_contacts_and_metrics(database):
    factory, _ = database
    broadcast_id = await BroadcastStore(factory).connected('medical', 'room1', T)
    async with factory() as s, s.begin():
        broadcast = await s.get(Broadcast, broadcast_id)
        broadcast.ended_at = T + timedelta(hours=3, minutes=20)
        for i, minute in enumerate([15, 60, 190]):
            s.add(RawEvent(event_id=f'e{i}', account_id='medical', broadcast_id=broadcast_id,
                          type='comment', occurred_at=T + timedelta(minutes=minute),
                          payload={'user': 'viewer1', 'username': 'lucia'},
                          raw_text='Me interesa, mi número es +51 987 654 321'))
        s.add(RawEvent(event_id='audience', account_id='medical', broadcast_id=broadcast_id,
                      type='audience', occurred_at=T, payload={'viewers': 50}))
        s.add(RawEvent(event_id='legacy', account_id='medical', type='comment',
                      occurred_at=T, payload={}, raw_text='old unlinked'))
    assert await process_batch(factory) == 4
    assert await process_batch(factory) == 0
    async with factory() as s:
        assert await s.scalar(select(func.count()).select_from(Lead)) == 1
        assert await s.scalar(select(func.count()).select_from(LeadPhone)) == 1
        assert (await s.get(RawEvent, 'legacy')).processed_at is None
        report = (await lives(s))['items'][0]
        assert report['metrics']['comments'] == 3
        assert report['metrics']['interested_users'] == 1
        assert report['metrics']['peak_viewers'] == 50
        assert report['total_unique_viewers'] is None



async def test_failed_batch_rolls_back_and_retry_has_one_fact(database):
    factory, _ = database
    bid = await BroadcastStore(factory).connected('medical', 'room1', T)
    async with factory() as s, s.begin():
        s.add(RawEvent(event_id='e', account_id='medical', broadcast_id=bid,
                      type='comment', occurred_at=T, payload={'user': 'u'}, raw_text='precio'))
    with pytest.raises(RuntimeError):
        async with factory() as s, s.begin():
            await handle_event(s, 'e')
            raise RuntimeError('simulate crash before commit')
    async with factory() as s:
        assert await s.get(EventFact, 'e') is None
        assert (await s.get(RawEvent, 'e')).processed_at is None
    await asyncio.gather(process_batch(factory), process_batch(factory))
    async with factory() as s:
        assert await s.scalar(select(func.count()).select_from(EventFact)) == 1


async def test_roles_and_leadsales_export_are_separated(database):
    """Legacy /v1 routes follow the role assigned in Clerk; there is no role table to edit."""
    factory, client = database
    assert (await client.get('/v1/capabilities')).json()['role'] is None
    assert (await client.get('/v1/contacts')).status_code == 403
    assert (await client.get('/v1/analytics/lives')).status_code == 403
    assert (await client.get('/v1/integrations/medical360/lives')).status_code == 401
    assert (await client.get('/v1/integrations/medical360/lives',
                            headers={'X-Medical360-Token': 'server-secret'})).status_code == 200
    # Roles are no longer assignable through this API.
    assert (await client.put('/v1/staff/users/ana/role', json={'role': 'care'},
                             headers={'X-Test-User': 'boss'})).status_code in (404, 405)
    care = {'X-Test-Role': 'agente_ventas'}      # Clerk: agente_ventas -> contacts section
    assert (await client.get('/v1/analytics/lives', headers=care)).status_code == 403
    marketing = {'X-Test-Role': 'jefe_marketing'}
    assert (await client.get('/v1/analytics/lives', headers=marketing)).status_code == 200
    assert (await client.get('/v1/contacts', headers=marketing)).status_code == 403
    contact = (await client.post('/v1/contacts/manual', headers=care, json={
        'text': '+51 987654321', 'username': '=FORMULA()'})).json()
    ready = await client.patch('/v1/contacts/' + contact['id'], headers=care,
                               json={'status': 'ready', 'expected_status': 'new'})
    assert ready.status_code == 200
    exported = (await client.post('/v1/contacts/export/leadsales', headers=care)).json()['csv']
    assert exported.startswith('Area code,Phone,Name,Value,Email,Tags,Company,Assignee')
    assert '51,987654321' in exported and "'=FORMULA()" in exported
    assert len(exported.splitlines()) == 2
    assert (await client.post('/v1/contacts/manual', headers=care, json={
        'text': '987654321', 'username': 'another'})).json()['id'] == contact['id']
    deduplicated = (await client.post('/v1/contacts/export/leadsales', headers=care)).json()['csv']
    assert '51,987654321' in deduplicated
    assert len(deduplicated.splitlines()) == 2
    assert (await client.patch('/v1/contacts/' + contact['id'], headers=care,
        json={'status': 'closed', 'expected_status': 'new'})).status_code == 409
    async with factory() as s:
        assert await s.scalar(select(func.count()).select_from(Lead)) == 1
        assert await s.scalar(select(func.count()).select_from(LeadAlias)) == 2


async def test_medical360_bridge_exposes_comment_phone_state_and_monitor(database):
    """The old bridge is now an adapter over the unified read model."""
    from livepulse.modules.social_live.models import PhoneRegistry
    from livepulse.modules.social_live.publisher import publish_batch

    factory, client = database
    now = datetime.now(timezone.utc)
    bid = await BroadcastStore(factory).connected('medical', 'room9', now - timedelta(hours=2))
    async with factory() as s, s.begin():
        s.add(RawEvent(event_id='c1', account_id='medical', broadcast_id=bid, type='comment',
                       occurred_at=now - timedelta(minutes=20),
                       payload={'user': '77', 'username': 'mariita', 'nickname': 'Mariita'},
                       raw_text='Quiero informes, mi número es +51 987 654 321'))
        s.add(RawEvent(event_id='c2', account_id='medical', broadcast_id=bid, type='comment',
                       occurred_at=now - timedelta(minutes=10),
                       payload={'user': '88', 'username': 'luis'}, raw_text='Qué bonito'))
        s.add(RawEvent(event_id='a1', account_id='medical', broadcast_id=bid, type='audience',
                       occurred_at=now - timedelta(minutes=5), payload={'viewers': 40}))
    await publish_batch(factory)
    headers = {'X-Medical360-Token': 'server-secret'}
    assert (await client.get('/v1/integrations/medical360/inbox')).status_code == 401
    assert (await client.get('/v1/integrations/medical360/monitor')).status_code == 401

    box = (await client.get('/v1/integrations/medical360/inbox', headers=headers)).json()
    first = next(i for i in box['items'] if i['comment'].startswith('Quiero informes'))
    assert first['phones'] == ['+51987654321']
    assert first['tiktok_username'] == '@mariita' and first['tiktoker'] == 'Sin asignar'
    assert first['kind'] == 'Cliente potencial' and first['state'] == 'Por contactar'
    assert first['origin'] == 'live' and first['contacted_at']['utc'] is None
    assert first['received_at']['lima'].endswith('-05:00')
    only = (await client.get('/v1/integrations/medical360/inbox?only_with_phone=true',
                             headers=headers)).json()['items']
    assert [i['comment'][:6] for i in only] == ['Quiero']

    # Attention is recorded on the single contact record; the bridge shows it.
    async with factory() as s, s.begin():
        contact = await s.scalar(select(PhoneRegistry))
        contact.status = 'contacted'
        contact.contacted_at = contact.first_captured_at + timedelta(minutes=5)
    box = (await client.get('/v1/integrations/medical360/inbox', headers=headers)).json()
    first = next(i for i in box['items'] if i['comment'].startswith('Quiero informes'))
    assert first['state'] == 'Contactado' and first['contacted_at']['utc'] is not None

    table = (await client.get('/v1/integrations/medical360/monitor', headers=headers)).json()
    row = next(a for a in table['accounts'] if a['account_id'] == 'medical')
    assert row['on_air'] and row['tiktoker'] is None and row['account'] == '@medical.cirugias'
    assert row['comments'] == 2 and row['peak_viewers'] == 40
    assert row['contacts'] == 1 and row['contacts_pending'] == 0
    assert row['started_at']['lima'].endswith('-05:00') and row['ended_at']['utc'] is None


async def test_concurrent_whatsapp_status_webhooks(database, monkeypatch):
    import hashlib
    import hmac
    import json

    from livepulse.modules.whatsapp import service
    from livepulse.modules.whatsapp.models import MirrorEvent, MirrorReceipt

    factory, client = database
    monkeypatch.setattr(settings, 'wa_send_via', 'cloud')
    monkeypatch.setattr(settings, 'wa_cloud_app_secret', 'test-secret')
    monkeypatch.setattr(settings, 'wa_cloud_phone_number_id', '12345')
    async with factory.begin() as session:
        await service.ensure_channel(session)

    async def post(state, offset):
        status = {'id': 'wamid.race', 'recipient_id': '51900000001', 'status': state,
                  'timestamp': str(int(T.timestamp()) + offset)}
        value = {'messaging_product': 'whatsapp', 'metadata': {'phone_number_id': '12345'},
                 'statuses': [status]}
        payload = {'object': 'whatsapp_business_account',
                   'entry': [{'changes': [{'field': 'messages', 'value': value}]}]}
        body = json.dumps(payload).encode()
        signature = hmac.new(b'test-secret', body, hashlib.sha256).hexdigest()
        response = await client.post('/api/whatsapp-cloud/webhook', content=body,
                                     headers={'X-Hub-Signature-256': 'sha256=' + signature})
        assert response.status_code == 200

    await asyncio.gather(*(post(state, offset) for state, offset in
                           [('read', 2), ('sent', 0), ('delivered', 1), ('read', 2), ('sent', 0)]))
    async with factory() as session:
        receipt = await session.get(MirrorReceipt, 'wamid.race')
        assert receipt.sent_at == T
        assert receipt.delivered_at == T + timedelta(seconds=1)
        assert receipt.read_at == T + timedelta(seconds=2)
        assert await session.scalar(select(func.count()).select_from(MirrorEvent)) == 3
