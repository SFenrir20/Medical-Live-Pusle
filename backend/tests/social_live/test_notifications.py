"""The bell: a first message is a lead, later ones are messages, and each role sees only its own."""
import pytest
from fastapi import HTTPException

from livepulse.modules.chat.models import ChatMessage
from livepulse.modules.whatsapp import service
from livepulse.shared import auth as clerk

CRM = '/api/crm'


@pytest.fixture
def people(monkeypatch):
    monkeypatch.setattr(clerk, 'clerk_configured', lambda: True)
    roles = {'ana': 'asesor', 'sup': 'supervisor', 'gerente': 'gerente'}

    def verify(token):
        if token not in roles:
            raise HTTPException(401)
        return {'id': token, 'role': roles[token]}

    monkeypatch.setattr(clerk, 'verify_token', verify)


def auth(user):
    return {'Authorization': f'Bearer {user}'}


async def inbound(factory, phone, text, advisor=None):
    async with factory() as s, s.begin():
        row = await service.conversation_for(s, phone)
        row.advisor_id = advisor
        s.add(ChatMessage(conversation_id=row.id, direction='in',
                          author_kind='contact', body=text, status='received'))


async def poll(client, user, after=None):
    params = {} if after is None else {'after': after}
    return (await client.get(f'{CRM}/notifications', headers=auth(user), params=params)).json()


async def test_a_first_message_rings_as_a_lead_and_the_next_one_as_a_message(env, people):
    client, factory = env
    base = await poll(client, 'ana')
    assert base['items'] == [] and base['last_id'] == 0

    await inbound(factory, '+51900000001', 'Hola, quiero una cita')
    got = await poll(client, 'ana', base['last_id'])
    assert [(i['kind'], i['phone']) for i in got['items']] == [('lead', '+51900000001')]
    assert got['items'][0]['last']['body'] == 'Hola, quiero una cita'

    # Once it is hers, what the person writes next is a message; nothing new = nothing back.
    await inbound(factory, '+51900000001', 'Gracias', advisor='ana')
    again = await poll(client, 'ana', got['last_id'])
    assert [i['kind'] for i in again['items']] == ['message']
    assert (await poll(client, 'ana', again['last_id']))['items'] == []


async def test_nobody_hears_about_the_chats_of_someone_else(env, people):
    client, factory = env
    await inbound(factory, '+51900000002', 'Hola', advisor='otra')
    first = await poll(client, 'ana')
    await inbound(factory, '+51900000002', 'Sigo aquí', advisor='otra')
    assert (await poll(client, 'ana', first['last_id']))['items'] == []


async def test_a_manager_hears_about_leads_only(env, people):
    client, factory = env
    base = await poll(client, 'gerente')
    await inbound(factory, '+51900000003', 'Hola')
    await inbound(factory, '+51900000003', 'Otra cosa', advisor='ana')
    got = await poll(client, 'gerente', base['last_id'])
    assert got['view'] == 'team' and [i['kind'] for i in got['items']] == ['lead']


async def test_a_reply_in_a_chat_nobody_has_taken_rings_for_everyone(env, people):
    client, factory = env
    async with factory() as s, s.begin():          # the chat starts with our message (a broadcast)
        row = await service.conversation_for(s, '+51900000009')
        s.add(ChatMessage(conversation_id=row.id, direction='out', author_kind='agent', body='Promo',
                          status='sent'))
    bases = {u: (await poll(client, u))['last_id'] for u in ('ana', 'gerente')}
    await inbound(factory, '+51900000009', 'Quiero reagendar')
    for user, after in bases.items():
        got = (await poll(client, user, after))['items']
        assert [(i['kind'], i['free']) for i in got] == [('message', True)], user
