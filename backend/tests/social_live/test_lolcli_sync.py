"""Branch funnels follow LOLCLI: an attended patient moves to "Asistió" by itself, once, safely."""
from datetime import datetime, timedelta

from sqlalchemy import select
from test_auto_pipeline import CRM, auth, book, people, world  # noqa: F401

from livepulse.modules.crm import lolcli_sync
from livepulse.modules.crm import models as cm
from livepulse.modules.crm.autopipeline import LIMA

PHONE = '+51900000001'
TODAY = datetime.now(LIMA).replace(tzinfo=None, microsecond=0)


def visit(patient='0000001', phone='900000001', at=None, attended=True):
    return {'patient': patient, 'phone': phone, 'at': at or TODAY - timedelta(hours=1), 'attended': attended}


async def stage_name(factory, conversation):
    async with factory() as s:
        card = await s.scalar(select(cm.PipelineCard).join(cm.Pipeline).where(
            cm.Pipeline.site_id.is_not(None), cm.PipelineCard.conversation_id == conversation))
        return (await s.get(cm.PipelineStage, card.stage_id)).name


def test_mobiles_are_read_from_messy_phone_fields():
    assert lolcli_sync.mobiles('993307302 / 01-4567890') == {'993307302'}
    assert lolcli_sync.mobiles('+51 987654321') == {'987654321'}
    assert lolcli_sync.mobiles('51987654321') == {'987654321'}
    assert lolcli_sync.mobiles('+51987654321') == {'987654321'}
    assert lolcli_sync.mobiles('') == set() and lolcli_sync.mobiles(None) == set()


async def test_an_attended_patient_moves_once_and_a_supervisor_can_undo_it(world):  # noqa: F811
    client, factory = world
    conversation = await book(client, factory, PHONE)
    assert await stage_name(factory, conversation) == 'Cita agendada'

    assert await lolcli_sync.sync(factory, [visit(attended=False)]) == 0
    assert await lolcli_sync.sync(factory, [visit()]) == 1
    assert await stage_name(factory, conversation) == 'Asistió'
    assert await lolcli_sync.sync(factory, [visit()]) == 0          # nothing left to do

    log = (await client.get(f'{CRM}/automation/log', headers=auth('sup'),
                            params={'conversation_id': conversation})).json()['items'][0]
    assert 'LOLCLI' in log['summary'] and 'Asistió' in log['summary']
    done = await client.post(f'{CRM}/automation/{log["id"]}/undo', headers=auth('sup'))
    assert done.status_code == 200, done.text
    assert await stage_name(factory, conversation) == 'Cita agendada'
    assert await lolcli_sync.sync(factory, [visit()]) == 0          # a person decided: it stays
    assert await stage_name(factory, conversation) == 'Cita agendada'


async def test_a_shared_phone_an_old_visit_or_a_later_stage_move_nobody(world):  # noqa: F811
    client, factory = world
    conversation = await book(client, factory, PHONE)
    family = [visit(), visit(patient='0000002', attended=False)]
    assert await lolcli_sync.sync(factory, family) == 0
    old = TODAY - timedelta(days=30)
    assert await lolcli_sync.sync(factory, [visit(at=old)]) == 0
    assert await stage_name(factory, conversation) == 'Cita agendada'

    async with factory() as s, s.begin():
        card = await s.scalar(select(cm.PipelineCard).join(cm.Pipeline).where(
            cm.Pipeline.site_id.is_not(None), cm.PipelineCard.conversation_id == conversation))
        quoted = await s.scalar(select(cm.PipelineStage).where(
            cm.PipelineStage.pipeline_id == card.pipeline_id, cm.PipelineStage.name == 'Cotizado'))
        card.stage_id = quoted.id
    assert await lolcli_sync.sync(factory, [visit()]) == 0          # never moves backwards
    assert await stage_name(factory, conversation) == 'Cotizado'
