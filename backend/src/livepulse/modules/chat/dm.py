"""Direct messages of Messenger and Instagram: conversations identified by the person's id on the
platform, not by a phone. They share the inbox, CRM and funnels with WhatsApp; what depends on a phone
(WhatsApp consent, branch hand-over by appointment) simply does not apply to them.

Reading and replying (text, inside Meta's 24-hour window) are here; attachments come later."""
import re
from datetime import datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from . import dm_media, meta_graph
from .models import ChatAttachment, ChatChannel, ChatConversation, ChatMessage
from .service import aware, utcnow

PLATFORMS = {'messenger': 'Messenger', 'instagram': 'Instagram', 'tiktok': 'TikTok'}
REF = re.compile(r'^[A-Za-z0-9_.:-]{3,140}$')


class DmError(ValueError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


async def ensure_channel(session, kind: str) -> None:
    if kind not in PLATFORMS:
        raise DmError('unknown_platform')
    if await session.get(ChatChannel, kind) is None:
        try:
            async with session.begin_nested():
                session.add(ChatChannel(id=kind, kind=kind, name=PLATFORMS[kind], status='active',
                                        policy={}))
                await session.flush()
        except IntegrityError:
            pass


async def conversation_for(session, kind: str, ref: str, name: str | None = None, *,
                           sender_key: str = '') -> ChatConversation:
    row = await session.scalar(select(ChatConversation).where(
        ChatConversation.channel_id == kind, ChatConversation.contact_ref == ref))
    if row is not None:
        if name and not row.contact_name:
            row.contact_name = name[:128]
        return row
    row = ChatConversation(channel_id=kind, contact_ref=ref, phone=None, tags=[], sender_key=sender_key,
                           contact_name=name[:128] if name else None, bot_active=False,
                           created_at=utcnow())
    try:
        async with session.begin_nested():
            session.add(row)
            await session.flush()
    except IntegrityError:        # created at the same moment by another delivery
        row = await session.scalar(select(ChatConversation).where(
            ChatConversation.channel_id == kind, ChatConversation.contact_ref == ref))
    return row


async def ingest_dm(session, kind: str, *, ref: str, message_id: str, text: str, at: datetime,
                    from_me: bool, name: str | None = None, sender_key: str = '',
                    attachments: list[dict] | None = None, pending: list | None = None) -> bool:
    """Store one direct message. Returns False if it was already stored (a replay)."""
    if not REF.match(ref or '') or not message_id or len(message_id) > 128 or '\x00' in text:
        raise DmError('invalid_dm')
    if kind in PLATFORMS:               # WhatsApp people without a phone use the WhatsApp channel, already there
        await ensure_channel(session, kind)
    conversation = await conversation_for(session, kind, ref, name, sender_key=sender_key)
    if await session.scalar(select(ChatMessage.id).where(
            ChatMessage.conversation_id == conversation.id, ChatMessage.external_id == message_id)):
        return False
    at = aware(at)
    message = ChatMessage(
        conversation_id=conversation.id, direction='out' if from_me else 'in',
        author_kind='system' if from_me else 'contact', body=text,
        status='sent' if from_me else 'received', created_at=at, observed_at=utcnow(),
        external_id=message_id, sent_at=at if from_me else None)
    session.add(message)
    if attachments:
        # The first file becomes the message's media; it is downloaded right after (see receive_dms).
        first = attachments[0]
        message.media_id, message.media_kind = dm_media.new_media_id(), first['kind']
        message.media_name = first.get('name')
        await session.flush()
        attachment = ChatAttachment(message_id=message.id, url=first['url'], attempts=0)
        session.add(attachment)
        if pending is not None:
            pending.append((attachment, first['kind']))
    if not from_me:
        conversation.unread = (conversation.unread or 0) + 1
        if not conversation.last_inbound_at or at > aware(conversation.last_inbound_at):
            conversation.last_inbound_at = at
    if not conversation.last_message_at or at > aware(conversation.last_message_at):
        conversation.last_message_at = at
    await session.flush()
    return True


def check_can_reply(conversation, text: str) -> None:
    """Meta's rules, checked before calling Meta so the agent gets the reason."""
    kind = conversation.channel_id
    if meta_graph.account(kind) is None:
        raise HTTPException(409, f'Responder por {PLATFORMS[kind]} no está configurado en el servidor.')
    if len(text) > meta_graph.LIMITS[kind]:
        raise HTTPException(422, f'{PLATFORMS[kind]} admite hasta {meta_graph.LIMITS[kind]} caracteres por mensaje.')
    last = conversation.last_inbound_at
    if last is None or utcnow() - aware(last) > meta_graph.WINDOW:
        raise HTTPException(409, f'Pasaron más de 24 horas desde el último mensaje de la persona: '
                                 f'{PLATFORMS[kind]} ya no permite responderle desde aquí.')


async def send_dm(session, conversation, actor: str, request_id: str, text: str) -> ChatMessage:
    """Reply on Messenger / Instagram. The message is saved first ("sending") so a retry with the same
    request id never sends twice; Meta's answer then confirms it, or says why it was refused."""
    previous = await session.scalar(select(ChatMessage).where(ChatMessage.wa_request_id == request_id))
    if previous:
        if previous.conversation_id != conversation.id or previous.author_id != actor or previous.body != text:
            raise HTTPException(409, 'El identificador de envío ya corresponde a otro mensaje.')
        return previous
    check_can_reply(conversation, text)
    kind, ref, conversation_id = conversation.channel_id, conversation.contact_ref, conversation.id
    message = ChatMessage(conversation_id=conversation_id, direction='out', author_kind='agent',
                          author_id=actor, body=text, status='sending', wa_request_id=request_id,
                          created_at=utcnow())
    session.add(message)
    conversation.last_message_at = utcnow()
    await session.commit()                      # visible (and idempotent) before the network call
    message_id = message.id
    try:
        mid = await meta_graph.send_text(kind, ref, text)
        failure = None
    except meta_graph.GraphError as exc:
        mid, failure = None, exc
    message = await session.get(ChatMessage, message_id, with_for_update=True)
    if failure is not None:
        message.status = 'blocked' if failure.definitive else 'unknown'
        message.error = failure.message
    else:
        echoed = await session.scalar(select(ChatMessage).where(
            ChatMessage.conversation_id == message.conversation_id, ChatMessage.external_id == mid))
        if echoed is not None and echoed.id != message.id:
            # Meta's echo of this very message got here first: it becomes the agent's message.
            await session.execute(delete(ChatMessage).where(ChatMessage.id == message.id))
            await session.flush()
            echoed.author_kind, echoed.author_id, echoed.wa_request_id = 'agent', actor, request_id
            message = echoed
        else:
            message.external_id = mid
        message.status, message.error, message.sent_at = 'sent', None, utcnow()
    await session.commit()
    await session.refresh(message)
    return message


PHOTO_REFRESH = timedelta(days=2)       # Meta's photo links expire, so they are read again now and then


async def learn_profile(session, conversation, *, on_open=False) -> None:
    """Ask Meta for the person's name and photo when either is missing, and refresh the photo every
    couple of days (best effort, a few seconds at most). Nothing is asked once both are known."""
    if conversation.channel_id not in meta_graph.LIMITS or not conversation.contact_ref:
        return
    read = conversation.avatar_at
    if read is not None:
        age = utcnow() - aware(read)
        if conversation.contact_name and conversation.avatar_url and age < PHOTO_REFRESH:
            return
        if on_open and age < timedelta(minutes=15):
            return
    found = await meta_graph.profile(conversation.channel_id, conversation.contact_ref)
    if found.name and not conversation.contact_name:
        conversation.contact_name = found.name
    if on_open or found.name or found.picture:
        conversation.avatar_at = utcnow()
        if found.picture:
            conversation.avatar_url = found.picture
