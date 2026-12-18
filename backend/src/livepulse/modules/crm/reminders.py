"""Appointment reminders: an approved WhatsApp template some time before the appointment (2 h).

The appointment is the one the confirmation message gave the chat (`appointment_at`, start of the
hour range, and `appointment_label`). The template is the one named in
APPOINTMENT_REMINDER_TEMPLATE, approved in Meta; its variables are {{1}} the branch and {{2}} the
hour range. A template is required because the patient usually wrote more than 24 hours earlier.

Each chat and appointment gets one row in crm_reminders BEFORE anything is sent, so a reminder is
never sent twice (two workers, a retry, a restart). A reminder that is late (less than 15 minutes
left), a person who asked for no messages, or a chat without branch or hour is skipped, not retried.

The answer to the template buttons ("Confirmo" / "No podré ir") tags the chat; the reply itself
already rings the bell of whoever has the chat. Logs carry counts only."""
import logging
from datetime import timedelta
from uuid import NAMESPACE_URL, uuid5

from fastapi import HTTPException
from sqlalchemy import exists, select
from sqlalchemy.exc import IntegrityError

from ...shared.config import settings
from ..chat import hooks
from ..chat.models import ChatConversation
from ..chat.sender import WHATSAPP
from ..chat.service import aware, plain, utcnow
from ..whatsapp import cloud_api, cloud_send
from ..whatsapp.models import WaTemplate
from .models import Reminder, Site

log = logging.getLogger(__name__)
SYSTEM = 'system:reminder'
LATE = timedelta(minutes=15)
ANSWER_WINDOW = timedelta(hours=12)
TAG_YES, TAG_NO = 'Confirmó asistencia', 'No podrá asistir'
YES = {'confirmo', 'si confirmo', 'confirmado', 'si asistire', 'si voy'}
NO = {'no podre ir', 'no podre asistir', 'no puedo ir', 'no voy a poder ir'}
SENT = ('sent', 'delivered', 'read')


def hour_of(label: str | None) -> str:
    """'1-8 · 3pm a 4pm' -> '3pm a 4pm'."""
    return (label or '').split(' · ')[-1].strip()


async def approved_template(session) -> WaTemplate | None:
    return await session.scalar(select(WaTemplate).where(
        WaTemplate.name == settings.appointment_reminder_template, WaTemplate.status == 'APPROVED')
        .order_by(WaTemplate.language).limit(1))


async def run(factory, now=None) -> int:
    """Send the reminders that are due. Returns how many went out."""
    if not settings.appointment_reminder_template or cloud_api.credentials() is None:
        return 0
    now = now or utcnow()
    lead = timedelta(minutes=settings.appointment_reminder_minutes)
    async with factory() as session:
        template = await approved_template(session)
        if template is None or template.variables > 2:
            log.warning('Appointment reminders paused: template missing, not approved or with more than 2 variables')
            return 0
        tpl = {'name': template.name, 'language': template.language, 'body': template.body,
               'count': template.variables, 'image_url': template.image_url, 'preview': template.preview()}
        due = (await session.execute(select(ChatConversation.id, ChatConversation.appointment_at).where(
            ChatConversation.appointment_at > now + LATE, ChatConversation.appointment_at <= now + lead,
            ChatConversation.channel_id == WHATSAPP, ChatConversation.archived.is_(False),
            ChatConversation.phone.is_not(None),
            ~exists().where(Reminder.conversation_id == ChatConversation.id,
                            Reminder.appointment_at == ChatConversation.appointment_at)))).all()
    sent = 0
    for conversation_id, at in due:
        sent += await remind(factory, conversation_id, at, tpl, now)
    if due:
        log.info('Appointment reminders: due=%d sent=%d', len(due), sent)
    return sent


async def remind(factory, conversation_id: int, at, tpl: dict, now) -> int:
    async with factory() as session:
        try:
            async with session.begin():                 # claimed before sending: never twice
                session.add(Reminder(conversation_id=conversation_id, appointment_at=at,
                                     status='sending', created_at=now))
        except IntegrityError:
            return 0
        status, message_id = 'skipped', None
        conversation = await session.get(ChatConversation, conversation_id)
        if conversation is not None and aware(conversation.appointment_at) == aware(at):
            site = await session.get(Site, conversation.site_id) if conversation.site_id else None
            values = [site.name if site else '', hour_of(conversation.appointment_label)][:tpl['count']]
            if all(values):
                bot_was = conversation.bot_active
                request_id = str(uuid5(NAMESPACE_URL, f'reminder:{conversation_id}:{aware(at).isoformat()}'))
                try:
                    message = await cloud_send.send(session, conversation, SYSTEM, request_id, template={
                        'name': tpl['name'], 'language': tpl['language'], 'variables': values,
                        'image_url': tpl['image_url'], 'preview': tpl['preview'],
                        'body': cloud_api.fill(tpl['body'], values)})
                    status = 'sent' if message.status in SENT else 'failed'
                    message_id = message.id
                except HTTPException:
                    status = 'skipped'                  # opted out, no official API, no phone
                conversation = await session.get(ChatConversation, conversation_id)
                conversation.bot_active = bot_was       # a reminder does not silence the bot
        row = await session.scalar(select(Reminder).where(
            Reminder.conversation_id == conversation_id, Reminder.appointment_at == at))
        row.status, row.message_id = status, message_id
        await session.commit()
        return 1 if status == 'sent' else 0


async def on_inbound(session, conversation, message) -> None:
    """A tap on "Confirmo" / "No podré ir" shortly after a reminder tags the chat (a CRM rule, not a bot)."""
    if message.direction != 'in':
        return
    answer = plain(message.body or '')
    if answer not in YES and answer not in NO:
        return
    if not await session.scalar(select(Reminder.id).where(
            Reminder.conversation_id == conversation.id, Reminder.status == 'sent',
            Reminder.created_at >= utcnow() - ANSWER_WINDOW).limit(1)):
        return
    tags = set(conversation.tags or []) - {TAG_YES, TAG_NO}
    tags.add(TAG_YES if answer in YES else TAG_NO)
    conversation.tags = sorted(tags)


hooks.register_rule(on_inbound)
