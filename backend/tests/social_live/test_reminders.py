"""Appointment reminders: an approved template 2 h before the appointment, once, never to who opted out;
the answer to its buttons tags the chat."""
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select
from test_auto_pipeline import NOW, book, people, world  # noqa: F401

from livepulse.modules.chat.models import ChatConversation, ChatMessage, OptOut
from livepulse.modules.crm import reminders
from livepulse.modules.crm.models import Reminder
from livepulse.modules.whatsapp import cloud_api
from livepulse.modules.whatsapp import service as wa
from livepulse.modules.whatsapp.models import WaTemplate
from livepulse.shared.config import settings

PHONE = '+51900000001'
BODY = 'Hola, te recordamos tu cita de hoy en Medical Cirugías {{1}}, entre {{2}}. ¿Nos confirmas tu asistencia?'


@pytest.fixture
def sent(monkeypatch):
    monkeypatch.setattr(settings, 'wa_cloud_token', 'EAAB-secret')
    monkeypatch.setattr(settings, 'wa_cloud_phone_number_id', '15167466')
    monkeypatch.setattr(settings, 'appointment_reminder_template', 'recordatorio_cita')
    calls = []

    async def send_template(phone, name, language, variables, image_url=None):
        calls.append((phone, name, variables))
        return f'wamid.R{len(calls)}'

    monkeypatch.setattr(cloud_api, 'send_template', send_template)
    return calls


async def booked_in(world, minutes, approved=True):  # noqa: F811
    client, factory = world
    conversation = await book(client, factory, PHONE)
    async with factory() as s, s.begin():
        s.add(WaTemplate(id='t1', name='recordatorio_cita', language='es', category='UTILITY',
                         status='APPROVED' if approved else 'PENDING', body=BODY, variables=2, components=[]))
        chat = await s.get(ChatConversation, conversation)
        chat.appointment_at = NOW + timedelta(minutes=minutes)
        chat.bot_active = True
    return factory, conversation


async def test_sent_once_two_hours_before_with_branch_and_hour(world, sent):  # noqa: F811
    factory, conversation = await booked_in(world, 100)
    assert await reminders.run(factory, NOW) == 1
    assert sent == [(PHONE, 'recordatorio_cita', ['SJM', '3pm a 4pm'])]
    assert await reminders.run(factory, NOW + timedelta(minutes=1)) == 0     # never twice
    async with factory() as s:
        chat = await s.get(ChatConversation, conversation)
        assert chat.bot_active is True                                      # does not silence the bot
        text = await s.scalar(select(ChatMessage.body).where(
            ChatMessage.conversation_id == conversation, ChatMessage.author_id == reminders.SYSTEM))
        assert 'SJM' in text and '3pm a 4pm' in text
        assert (await s.scalar(select(Reminder.status))) == 'sent'


async def test_too_early_too_late_unapproved_or_opted_out_sends_nothing(world, sent):  # noqa: F811
    factory, conversation = await booked_in(world, 180, approved=False)
    assert await reminders.run(factory, NOW) == 0                           # template not approved
    async with factory() as s, s.begin():
        (await s.scalar(select(WaTemplate))).status = 'APPROVED'
    assert await reminders.run(factory, NOW) == 0                           # 3 h ahead: not yet
    assert await reminders.run(factory, NOW + timedelta(minutes=170)) == 0  # 10 min left: too late
    async with factory() as s, s.begin():
        s.add(OptOut(phone=PHONE, reason='BAJA'))
    assert await reminders.run(factory, NOW + timedelta(minutes=70)) == 0
    assert sent == []
    async with factory() as s:
        assert (await s.scalar(select(Reminder.status))) == 'skipped'


async def test_the_buttons_tag_the_chat(world, sent):  # noqa: F811
    factory, conversation = await booked_in(world, 100)
    await reminders.run(factory, NOW)

    async def answer(text):
        async with factory() as s, s.begin():
            await wa.ingest(s, {'id': str(uuid4()), 'type': 'message', 'phone': PHONE,
                                'external_id': str(uuid4()), 'from_me': False,
                                'at': NOW.isoformat(), 'body': text})
        async with factory() as s:
            return (await s.get(ChatConversation, conversation)).tags

    assert reminders.TAG_YES in await answer('Confirmo')
    tags = await answer('No podré ir')
    assert reminders.TAG_NO in tags and reminders.TAG_YES not in tags
