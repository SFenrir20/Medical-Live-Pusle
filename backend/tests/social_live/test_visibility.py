"""Who sees which chat with the official API, written down before the query was made cheaper:
the rules must not change, only how fast they are checked."""
import pytest

from livepulse.modules.automation.models import AutomationAudit
from livepulse.modules.chat.models import ChatConversation, ChatMessage
from livepulse.modules.crm.api import visible_conversations
from livepulse.modules.whatsapp import service
from livepulse.shared.config import settings


@pytest.fixture
def cloud(monkeypatch):
    monkeypatch.setattr(settings, 'wa_send_via', 'cloud')
    monkeypatch.setattr(settings, 'wa_cloud_phone_number_id', '15167466')


def out(conversation, author_kind, author_id, status='sent', broadcast_id=None):
    return ChatMessage(conversation_id=conversation, direction='out', author_kind=author_kind,
                       author_id=author_id, body='x', status=status, broadcast_id=broadcast_id)


async def chats(factory):
    async with factory() as s, s.begin():
        made = {}
        for name in ('mine', 'failed', 'my_broadcast', 'my_launch', 'other_launch', 'wrote_in', 'other_agent',
                     'empty'):
            row = await service.conversation_for(s, '+5190000' + str(len(made)).zfill(4))
            made[name] = row.id
        s.add_all([
            out(made['mine'], 'agent', 'ana'),
            out(made['failed'], 'agent', 'ana', status='blocked'),            # never left: not "mine"
            out(made['my_broadcast'], 'system', 'ana', broadcast_id=5),       # sent by ana's broadcast
            out(made['my_launch'], 'system', 'broadcast:7', broadcast_id=7),  # broadcast ana started
            out(made['other_launch'], 'system', 'broadcast:8', broadcast_id=8),
            out(made['other_agent'], 'agent', 'luis'),
            ChatMessage(conversation_id=made['wrote_in'], direction='in', author_kind='contact',
                        body='hola', status='received'),
            AutomationAudit(actor='ana', action='start', entity='broadcast', entity_id='7'),
            AutomationAudit(actor='luis', action='start', entity='broadcast', entity_id='8'),
        ])
        await s.flush()
        (await s.get(ChatConversation, made['wrote_in'])).last_inbound_at = service.now()
    return made


async def seen(factory, who, **kw):
    async with factory() as s:
        rows = (await s.execute(visible_conversations(who, **kw))).all()
    return {c.id for c, _ in rows}


async def test_with_the_official_api_each_person_sees_the_chats_they_wrote_to(env, cloud):
    _, factory = env
    made = await chats(factory)
    names = {v: k for k, v in made.items()}
    ana = {'user_id': 'ana', 'role': 'supervisor'}
    assert {names[i] for i in await seen(factory, ana)} == {'mine', 'my_broadcast', 'my_launch'}
    # The funnels also list whoever wrote to the business.
    assert {names[i] for i in await seen(factory, ana, include_incoming=True)} == {
        'mine', 'my_broadcast', 'my_launch', 'wrote_in'}
    luis = {'user_id': 'luis', 'role': 'supervisor'}
    assert {names[i] for i in await seen(factory, luis)} == {'other_launch', 'other_agent'}



async def test_slow_queries_are_logged_by_shape_without_their_values(monkeypatch, caplog):
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.pool import StaticPool

    from livepulse.shared import db

    engine = create_async_engine('sqlite+aiosqlite://', poolclass=StaticPool)
    db.watch_slow_queries(engine.sync_engine)
    monkeypatch.setattr(db, 'SLOW_SQL_S', 0)
    with caplog.at_level('WARNING', logger='livepulse.sql'):
        async with engine.connect() as connection:
            await connection.execute(text('SELECT :phone   AS  x'), {'phone': '+51999888777'})
    await engine.dispose()
    (line,) = [r.getMessage() for r in caplog.records]
    assert line.startswith('Slow SQL ') and line.endswith('SELECT ? AS x')
    assert '999888777' not in line
