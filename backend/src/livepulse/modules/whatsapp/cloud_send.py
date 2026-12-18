"""Agents answering through the WhatsApp Cloud API: free text inside Meta's 24-hour window, approved
templates outside it, and keeping the templates of the account in step with Meta.

A message is saved first and only then sent, so a retry with the same request id never sends twice.
Free text and media are QUEUED: the agent gets the message back at once and `deliver` talks to Meta right after
the answer (a background task), so nobody waits for Meta on screen. If the server stops in between, the
worker (`recover`) sends what is still queued, and marks as "sin confirmar" what was half sent (never
resent: Meta has no idempotency key, a second try could arrive twice). Templates are still sent inline.
Delivery and read arrive later by webhook (see cloud.py)."""
import logging
from datetime import timedelta
from time import perf_counter

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from ..chat.dm_media import of_message
from ..chat.models import ChatAttachment, ChatConversation, ChatMessage, OptOut
from ..chat.sender import active_sender
from ..chat.service import aware
from . import cloud_api, service
from .models import WaTemplate
from .outgoing_media import Attachment

log = logging.getLogger(__name__)
WINDOW = timedelta(hours=24)
QUEUED_GRACE = timedelta(seconds=15)      # the background task normally sends long before this
SENDING_LIMIT = timedelta(minutes=2)      # past this, a half-done send is reported, never repeated
UNCONFIRMED = 'No se confirmó el envío. Revisa WhatsApp antes de volver a enviarlo.'


def window_open(conversation) -> bool:
    last = conversation.last_inbound_at
    return last is not None and service.now() - aware(last) <= WINDOW


def check_can_send(conversation, *, template: bool) -> None:
    if cloud_api.credentials() is None:
        raise HTTPException(409, 'La API oficial de WhatsApp no está configurada en el servidor.')
    if not template and not window_open(conversation):
        raise HTTPException(409, 'Pasaron más de 24 horas desde el último mensaje de la persona: solo se '
                                 'puede enviar una plantilla aprobada.')


def factory_of(session):
    """A session maker on the same database as the request, for work done after the answer."""
    return async_sessionmaker(session.bind, expire_on_commit=False)


async def send(session, conversation, actor: str, request_id: str, *, text: str | None = None,
               template: dict | None = None, background=None, attachment: Attachment | None = None) -> ChatMessage:
    """`template` = {'name', 'language', 'variables': [...], 'body': rendered text}. With `background`
    (FastAPI's BackgroundTasks) free text and attachments are queued and sent right after the answer."""
    started = perf_counter()
    shown = (template['body'] if template else text) or ''
    if attachment and (template or background is None):
        raise ValueError('Media requires a queued message without a template')
    previous = await session.scalar(select(ChatMessage).where(ChatMessage.wa_request_id == request_id))
    if previous:
        if (previous.conversation_id != conversation.id or previous.author_id != actor or previous.body != shown
                or previous.media_id != (attachment.digest if attachment else None)
                or (attachment and previous.media_name != attachment.name)):
            raise HTTPException(409, 'El identificador de envío ya corresponde a otro mensaje.')
        return previous
    by_user_id = conversation.phone is None and bool(conversation.contact_ref)
    if by_user_id and template is not None:
        raise HTTPException(409, 'Esta persona escribe con un nombre de usuario de WhatsApp y no compartió su '
                                 'número: solo puedes responderle con texto dentro de las 24 horas.')
    check_can_send(conversation, template=template is not None)
    if conversation.phone and await session.get(OptOut, conversation.phone) is not None:
        raise HTTPException(409, 'La persona pidió no recibir mensajes.')
    phone, conversation_id = conversation.phone, conversation.id
    user_id = conversation.contact_ref if by_user_id else None
    queued = background is not None and template is None
    message = ChatMessage(conversation_id=conversation_id, direction='out', author_kind='agent',
                          author_id=actor, body=shown, status='queued' if queued else 'sending',
                          wa_request_id=request_id,
                          template_preview=template.get('preview') if template else None,
                          created_at=service.now())
    session.add(message)
    if attachment:
        message.media_id, message.media_kind = attachment.digest, attachment.kind
        message.media_name, message.media_size = attachment.name, len(attachment.data)
        await session.flush()
        session.add(ChatAttachment(message_id=message.id, data=attachment.data, mime=attachment.mime,
                                   size=len(attachment.data), fetched_at=service.now()))
    conversation.bot_active = False
    conversation.last_message_at = service.now()
    await session.commit()                          # visible (and idempotent) before the network call
    message_id = message.id
    if queued:
        background.add_task(deliver, factory_of(session), message_id)
        return message
    posted = perf_counter()
    try:
        if template:
            wamid = await cloud_api.send_template(phone, template['name'], template['language'],
                                                  template['variables'], template.get('image_url'))
        else:
            wamid = await cloud_api.send_text(phone, shown, user_id=user_id)
        failure = None
    except cloud_api.CloudError as exc:
        wamid, failure = None, exc
    answered = perf_counter()
    message = await session.get(ChatMessage, message_id, with_for_update=True)
    await settle(session, message, wamid, failure)
    await session.commit()
    elapsed = perf_counter() - started
    if elapsed >= 1:
        log.info('Slow WhatsApp send status=%s prepare_ms=%.0f meta_ms=%.0f finalize_ms=%.0f',
                 message.status, (posted - started) * 1000, (answered - posted) * 1000,
                 (started + elapsed - answered) * 1000)
    return message


async def settle(session, message, wamid, failure) -> None:
    """Write Meta's answer on the message."""
    if message.status in ('sent', 'delivered', 'read'):
        return                                              # a receipt already said so
    if failure is not None:
        message.status = 'blocked' if failure.definitive else 'unknown'
        message.error = failure.message
        return
    message.external_id, message.status, message.error = wamid, 'sent', None
    message.sent_at = service.now()
    await service.apply_receipt(session, message)           # a receipt may have arrived first
    await service.after_send(session, message)


async def deliver(factory, message_id: int) -> str | None:
    """Send one queued text or attachment. Only the call that moves it from "queued" to "sending" sends it, so the
    background task and the worker can never both send the same message."""
    async with factory() as session, session.begin():
        message = await session.get(ChatMessage, message_id, with_for_update=True)
        if message is None or message.status != 'queued':
            return None
        conversation = await session.get(ChatConversation, message.conversation_id)
        by_user_id = conversation.phone is None and bool(conversation.contact_ref)
        media = None
        if message.media_id:
            registry = await service.registry_for(session, conversation)
            owner = registry.advisor_id if registry else conversation.advisor_id
            if (owner != message.author_id or conversation.sender_key != active_sender()
                    or not window_open(conversation)
                    or (conversation.phone and await session.get(OptOut, conversation.phone) is not None)):
                message.status, message.error = 'blocked', 'Ya no se puede enviar el archivo a este contacto.'
                return message.status
            file = await of_message(session, message.id)
            if not file or not file.data:
                message.status, message.error = 'blocked', 'No se encontró el archivo adjunto.'
                return message.status
            media = (message.media_kind, message.media_name, file.mime, file.data)
        phone, text = conversation.phone, message.body
        user_id = conversation.contact_ref if by_user_id else None
        message.status = 'sending'
        created = aware(message.created_at)
    queue_ms = max(0, (service.now() - created).total_seconds() * 1000)
    started = perf_counter()
    try:
        if media:
            wamid = await cloud_api.send_media(phone, *media, text, user_id=user_id)
        else:
            wamid = await cloud_api.send_text(phone, text, user_id=user_id)
        failure = None
    except cloud_api.CloudError as exc:
        wamid, failure = None, exc
    except Exception:                                       # unexpected: report, never resend
        log.exception('Queued WhatsApp send failed unexpectedly')
        wamid, failure = None, cloud_api.CloudError(UNCONFIRMED, definitive=False)
    meta_ms = (perf_counter() - started) * 1000
    async with factory() as session, session.begin():
        message = await session.get(ChatMessage, message_id, with_for_update=True)
        await settle(session, message, wamid, failure)
        status = message.status
    total_ms = (perf_counter() - started) * 1000
    if total_ms + queue_ms >= 500:
        log.info('Slow queued WhatsApp send status=%s queue_ms=%.0f meta_ms=%.0f finalize_ms=%.0f',
                 status, queue_ms, meta_ms, total_ms - meta_ms)
    return status


async def recover(factory, now=None) -> int:
    """Worker: send what stayed queued (the API restarted before its background task ran) and report
    sends that never got Meta's answer."""
    if not cloud_api.sending_via_cloud():
        return 0
    now = now or service.now()
    mine = (ChatMessage.direction == 'out', ChatMessage.author_kind == 'agent',
            ChatMessage.wa_request_id.is_not(None),
            ChatConversation.channel_id == service.CHANNEL, ChatConversation.sender_key == active_sender())
    async with factory() as session, session.begin():
        stuck = (await session.scalars(select(ChatMessage).join(
            ChatConversation, ChatConversation.id == ChatMessage.conversation_id).where(
            *mine, ChatMessage.status == 'sending', ChatMessage.created_at < now - SENDING_LIMIT)
            .limit(50).with_for_update(skip_locked=True))).all()
        for message in stuck:
            message.status, message.error = 'unknown', UNCONFIRMED
        waiting = list((await session.scalars(select(ChatMessage.id).join(
            ChatConversation, ChatConversation.id == ChatMessage.conversation_id).where(
            *mine, ChatMessage.status == 'queued', ChatMessage.created_at < now - QUEUED_GRACE)
            .order_by(ChatMessage.id).limit(20))).all())
    sent = 0
    for message_id in waiting:
        if await deliver(factory, message_id):
            sent += 1
    return sent + len(stuck)


async def sync_templates(session) -> dict:
    """Read the templates of the account from Meta. Ones that disappeared are marked DELETED."""
    found = await cloud_api.list_templates()
    now = service.now()
    seen = set()
    for item in found:
        key = str(item.get('id') or '')
        if not key:
            continue
        seen.add(key)
        body = cloud_api.body_of(item.get('components'))
        row = await session.get(WaTemplate, key)
        if row is None:
            row = WaTemplate(id=key)
            session.add(row)
        row.name, row.language = str(item.get('name'))[:200], str(item.get('language'))[:16]
        row.category, row.status = str(item.get('category') or '')[:20], str(item.get('status') or '')[:20]
        row.body, row.variables = body, cloud_api.variable_count(body)
        row.components, row.synced_at = item.get('components') or [], now
    gone = 0
    for row in (await session.scalars(select(WaTemplate))).all():
        if row.id not in seen and row.status != 'DELETED':
            row.status, gone = 'DELETED', gone + 1
    await session.commit()
    return {'synced': len(seen), 'deleted': gone}
