"""The home summary: what a person has, how warm it is and who stopped answering."""
from datetime import timedelta

import pytest
from fastapi import HTTPException

from livepulse.modules.chat.service import utcnow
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


async def chat(factory, phone, *, inbound_days=None, created_days=30, advisor=None, stage='new'):
    now = utcnow()
    async with factory() as s, s.begin():
        row = await service.conversation_for(s, phone)
        row.created_at = now - timedelta(days=created_days)
        row.last_inbound_at = now - timedelta(days=inbound_days) if inbound_days is not None else None
        row.last_message_at = row.last_inbound_at or row.created_at
        row.advisor_id, row.stage = advisor, stage


async def test_an_advisor_sees_her_own_numbers_and_who_went_cold(env, people):
    client, factory = env
    await chat(factory, '+51900000001', inbound_days=1, advisor='ana')            # caliente
    await chat(factory, '+51900000002', inbound_days=8, advisor='ana')            # tibio
    await chat(factory, '+51900000003', inbound_days=20, advisor='ana')           # frío
    await chat(factory, '+51900000004', inbound_days=None, advisor='ana')         # nunca respondió, 30 días
    await chat(factory, '+51900000005', inbound_days=30, advisor='ana', stage='discarded')   # descartado: no cuenta
    await chat(factory, '+51900000006', inbound_days=20, advisor='otra')          # de otra asesora
    await chat(factory, '+51900000007', inbound_days=2)                           # libre

    data = (await client.get(f'{CRM}/home', headers=auth('ana'))).json()
    assert data['view'] == 'personal'
    assert data['temperature'] == {'hot': 1, 'warm': 1, 'cold': 2}
    assert data['totals']['conversations'] == 5 and data['totals']['unassigned'] == 1
    assert data['follow_up']['total'] == 2 and data['people'] == []
    phones = {item['phone']: item for item in data['follow_up']['items']}
    assert set(phones) == {'+51900000003', '+51900000004'}
    assert phones['+51900000003']['silent_days'] == 20 and phones['+51900000003']['never_answered'] is False
    assert phones['+51900000004']['never_answered'] is True
    assert data['channels'] == {'whatsapp': 5}
    assert data['can_assign'] is False and data['can_broadcast'] is False


async def test_the_team_view_counts_everyone_and_shows_the_load_per_advisor(env, people):
    client, factory = env
    await chat(factory, '+51900000001', inbound_days=1, advisor='ana')
    await chat(factory, '+51900000003', inbound_days=20, advisor='ana')
    await chat(factory, '+51900000006', inbound_days=20, advisor='otra')
    await chat(factory, '+51900000007', inbound_days=2)

    for user in ('sup', 'gerente'):
        data = (await client.get(f'{CRM}/home', headers=auth(user))).json()
        assert data['view'] == 'team'
        assert data['totals']['conversations'] == 4 and data['temperature']['cold'] == 2
        loads = {p['advisor_id']: (p['conversations'], p['cold']) for p in data['people']}
        assert loads == {'ana': (2, 1), 'otra': (1, 1)}
    assert (await client.get(f'{CRM}/home', headers=auth('sup'))).json()['can_assign'] is True


async def test_the_home_needs_a_signed_in_user(env, people):
    client, _ = env
    assert (await client.get(f'{CRM}/home')).status_code in (401, 403)
