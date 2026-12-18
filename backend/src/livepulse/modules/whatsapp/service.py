"""Real mirror transport, independent of simulator/bots. All sends pass through an outbox."""
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError

from ...shared.config import settings
from ..analytics.models import MonitorState
from ..chat import dm_media, hooks
from ..chat.models import ChatAttachment, ChatChannel, ChatConversation, ChatMessage
from ..chat.sender import WHATSAPP, active_sender
from ..chat.service import aware, get_conversation
from ..social_live.contacts import set_status
from ..social_live.models import ContactAudit, PhoneRegistry
from . import gateway
from .models import MirrorEvent, MirrorReceipt

CHANNEL = WHATSAPP
logger = logging.getLogger(__name__)


class MirrorEventError(ValueError):
    """A permanent event problem, identified without logging contact data or message text."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


def now():
    return datetime.now(timezone.utc)


def parse_time(value):
    try:
        if not isinstance(value, str) or len(value) > 64:
            raise ValueError
        result = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if result.tzinfo is None:
            raise MirrorEventError('timestamp_without_timezone')
        return result.astimezone(timezone.utc)
    except MirrorEventError:
        raise
    except (ValueError, TypeError, OverflowError):
        raise MirrorEventError('invalid_timestamp') from None


MEDIA_KINDS = ('image', 'voice', 'audio', 'video', 'document', 'sticker')
NO_MEDIA = 'none'  # an old placeholder that cannot be recovered


def _whole(value, high):
    return value is None or (isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= high)


def validate_media(event):
    kind = event.get('media_kind')
    if kind is not None and kind not in MEDIA_KINDS:
        raise MirrorEventError('invalid_media_kind')
    if not _whole(event.get('media_seconds'), 86400) or not _whole(event.get('media_size'), 2**31 - 1):
        raise MirrorEventError('invalid_media_details')
    name = event.get('media_name')
    if name is not None and (not isinstance(name, str) or len(name) > 200 or re.search(r'[\x00-\x1f]', name)):
        raise MirrorEventError('invalid_media_name')


def validate_event(event):
    if not isinstance(event, dict):
        raise MirrorEventError('invalid_event')
    try:
        if not isinstance(event.get('id'), str) or len(event['id']) != 36:
            raise ValueError
        UUID(event['id'])
    except ValueError:
        raise MirrorEventError('invalid_event_id') from None
    phone = event.get('phone')
    if not isinstance(phone, str) or not re.fullmatch(r'\+[1-9]\d{7,14}', phone):
        raise MirrorEventError('invalid_phone')
    external_id = event.get('external_id')
    if not isinstance(external_id, str) or not 1 <= len(external_id) <= 128 or '\x00' in external_id:
        raise MirrorEventError('invalid_message_id')
    if event.get('type') == 'receipt':
        if event.get('status') not in ('sent', 'delivered', 'read'):
            raise MirrorEventError('invalid_receipt_status')
        if event.get('clock', 'observed') not in ('provider', 'observed'):
            raise MirrorEventError('invalid_receipt_clock')
    elif event.get('type') == 'message':
        if not isinstance(event.get('historical', False), bool):
            raise MirrorEventError('invalid_history_flag')
        if not isinstance(event.get('from_me'), bool):
            raise MirrorEventError('invalid_message_direction')
        body = event.get('body')
        if not isinstance(body, str) or '\x00' in body:
            raise MirrorEventError('invalid_message_text')
        media_id = event.get('media_id')
        if media_id is not None and (not isinstance(media_id, str) or not re.fullmatch(r'[a-f0-9]{64}', media_id)):
            raise MirrorEventError('invalid_media_id')
        validate_media(event)
        name = event.get('name')
        if name is not None and (not isinstance(name, str) or '\x00' in name):
            raise MirrorEventError('invalid_contact_name')
        request_id = event.get('request_id')
        if request_id is not None:
            try:
                if not isinstance(request_id, str) or len(request_id) != 36:
                    raise ValueError
                UUID(request_id)
            except ValueError:
                raise MirrorEventError('invalid_request_id') from None
    else:
        raise MirrorEventError('unknown_event_type')
    return parse_time(event.get('at'))


def wanted_kind() -> str:
    return 'whatsapp_cloud' if settings.wa_send_via == 'cloud' else 'whatsapp_mirror'


async def ensure_channel(session):
    channel = await session.get(ChatChannel, CHANNEL)
    if channel is not None and channel.kind != wanted_kind():
        channel.kind = wanted_kind()      # the policy (24 h window, templates, caps) follows the sender
    if channel is None:
        try:
            async with session.begin_nested():
                session.add(ChatChannel(id=CHANNEL, kind=wanted_kind(), name='WhatsApp principal',
                                        status='active', policy={}))
                await session.flush()
        except IntegrityError:
            pass


async def registry_for(session, conversation, *, lock=False):
    if not conversation.phone:
        return None                      # Messenger / Instagram: no phone, no LIVE contact
    query = select(PhoneRegistry).where(PhoneRegistry.phone == conversation.phone)
    if lock:
        query = query.with_for_update()
    registry = await session.scalar(query)
    # Match even if WhatsApp arrived before the LIVE captured the phone.
    if registry:
        conversation.registry_id = registry.id
    return registry


async def conversation_for(session, phone, name=None, *, sender_key=None):
    await ensure_channel(session)
    conversation = await get_conversation(session, CHANNEL, phone, name=name, sender_key=sender_key)
    conversation.bot_active = False
    await registry_for(session, conversation)
    return conversation


async def apply_receipt(session, message):
    if not message.external_id or message.direction != 'out':
        return
    receipt = await session.get(MirrorReceipt, message.external_id)
    if not receipt:
        return
    conversation = await session.get(ChatConversation, message.conversation_id)
    if receipt.phone != conversation.phone:
        return
    for field in ('sent_at', 'delivered_at', 'read_at'):
        value = getattr(receipt, field)
        if value and (field != 'sent_at' or not getattr(message, field) or aware(value) < aware(getattr(message, field))):
            setattr(message, field, value)
    if message.read_at:
        message.status = 'read'
    elif message.delivered_at:
        message.status = 'delivered'
    elif message.sent_at:
        message.status = 'sent'
    if message.status in ('sent', 'delivered', 'read'):
        message.error = None


async def after_send(session, message):
    """A message was confirmed (or seen) as sent: count the contact, then let the rules listen."""
    if message.historical:
        return
    await record_contact(session, message)
    if message.direction == 'out' and message.status in ('sent', 'delivered', 'read'):
        conversation = await session.get(ChatConversation, message.conversation_id)
        await hooks.run_outbound(session, conversation, message)


async def record_contact(session, message):
    """An actual agent send is evidence; queue insertion and device messages are not attribution."""
    if message.author_kind != 'agent' or not message.sent_at:
        return
    conversation = await session.get(ChatConversation, message.conversation_id)
    registry = await registry_for(session, conversation, lock=True)
    if (not registry or registry.status != 'new' or registry.advisor_id != message.author_id
            or aware(message.sent_at) < aware(registry.first_captured_at)):
        return
    await set_status(session, registry.id, message.author_id, 'contacted', contacted_at=message.sent_at)
    session.add(ContactAudit(registry_id=registry.id, actor=message.author_id, action='whatsapp_sent',
                             value=str(message.id), created_at=now()))


async def ingest(session, event, *, sender_key=None, cloud_media=None):
    if sender_key is None:
        sender_key = active_sender()
    at = validate_event(event)
    # Reserve the event in the same transaction as its effects. A concurrent
    # replay waits for commit, or takes over if the first attempt rolls back.
    claimed = await session.scalar(insert(MirrorEvent).values(id=event['id'])
                                   .on_conflict_do_nothing(index_elements=[MirrorEvent.id])
                                   .returning(MirrorEvent.id))
    if claimed is None:
        return
    phone = event['phone']
    external_id = event['external_id']
    if event['type'] == 'receipt':
        # Different statuses have distinct event IDs but share a receipt. Serialize
        # the clock merge so a late observation cannot overwrite a provider time.
        await session.execute(insert(MirrorReceipt).values(external_id=external_id, phone=phone)
                              .on_conflict_do_nothing(index_elements=[MirrorReceipt.external_id]))
        receipt = await session.get(MirrorReceipt, external_id, with_for_update=True, populate_existing=True)
        if receipt.phone != phone:
            raise MirrorEventError('receipt_phone_mismatch')
        field = {'sent': 'sent_at', 'delivered': 'delivered_at', 'read': 'read_at'}[event['status']]
        clock_field = {'delivered_at': 'delivered_clock', 'read_at': 'read_clock'}.get(field)
        old = getattr(receipt, field)
        clock = event.get('clock', 'observed')
        old_clock = getattr(receipt, clock_field) if clock_field else clock
        if (old is None or (old_clock != 'provider' and clock == 'provider')
                or (old_clock == clock and at < aware(old))):
            setattr(receipt, field, at)
            if clock_field:
                setattr(receipt, clock_field, clock)
        await session.flush()
        message = await session.scalar(select(ChatMessage).join(ChatConversation).where(
            ChatConversation.channel_id == CHANNEL, ChatConversation.sender_key == sender_key,
            ChatConversation.phone == phone,
            ChatMessage.external_id == external_id))
        if message is None and sender_key and external_id.startswith('wamid.'):
            # A signed status for this line identifies the exact legacy outbound message.
            message = await session.scalar(select(ChatMessage).join(ChatConversation).where(
                ChatConversation.channel_id == CHANNEL, ChatConversation.sender_key == '',
                ChatConversation.phone == phone, ChatMessage.direction == 'out',
                ChatMessage.external_id == external_id).with_for_update())
            if message:
                business_chat = await conversation_for(session, phone, sender_key=sender_key)
                message.conversation_id = business_chat.id
                if (business_chat.last_message_at is None
                        or aware(message.created_at) > aware(business_chat.last_message_at)):
                    business_chat.last_message_at = message.created_at
        if message:
            await apply_receipt(session, message)
            await after_send(session, message)
    elif event['type'] == 'message':
        conversation = await conversation_for(session, phone, event.get('name'), sender_key=sender_key)
        message = await session.scalar(select(ChatMessage).where(
            ChatMessage.conversation_id == conversation.id, ChatMessage.external_id == external_id))
        request_id = event.get('request_id')
        if message is None and request_id and event['from_me']:
            message = await session.scalar(select(ChatMessage).where(ChatMessage.wa_request_id == request_id))
            if message and message.conversation_id != conversation.id:
                raise MirrorEventError('outgoing_conversation_mismatch')
        created = message is None
        if message is None:
            message = ChatMessage(conversation_id=conversation.id,
                direction='out' if event['from_me'] else 'in',
                author_kind='system' if event['from_me'] else 'contact',
                body=event['body'], status='sent' if event['from_me'] else 'received',
                created_at=at, observed_at=now(), external_id=external_id,
                reply_to_external_id=event.get('reply_to_external_id') if sender_key else None,
                historical=event.get('historical', False))
            session.add(message)
            if not event['from_me']:
                if not event.get('historical', False):
                    conversation.unread += 1
                if not conversation.last_inbound_at or at > aware(conversation.last_inbound_at):
                    conversation.last_inbound_at = at
        message.external_id = external_id
        if event.get('media_id'):
            message.media_id = event['media_id']
            # Events from before this field existed only ever carried images.
            message.media_kind = event.get('media_kind') or 'image'
            message.media_seconds = event.get('media_seconds')
            message.media_name = event.get('media_name')
            message.media_size = event.get('media_size')
        if event['from_me']:
            message.sent_at = message.sent_at or at
            if message.status not in ('delivered', 'read'):
                message.status = 'sent'
            message.error = None
        if not conversation.last_message_at or at > aware(conversation.last_message_at):
            conversation.last_message_at = at
        await session.flush()
        if cloud_media and sender_key and not message.media_id and message.direction == 'in':
            message.media_id, message.media_kind = dm_media.new_media_id(), cloud_media['kind']
            message.media_name = cloud_media.get('name')
            session.add(ChatAttachment(message_id=message.id, url=cloud_media['url'], attempts=0))
        await apply_receipt(session, message)
        if not event.get('historical', False):
            await after_send(session, message)
            if created and message.direction == 'in':
                await hooks.run_rules(session, conversation, message)
    else:
        raise MirrorEventError('unknown_event_type')


async def queue_message(session, conversation, actor, request_id, text, media_id=None):
    previous = await session.scalar(select(ChatMessage).where(ChatMessage.wa_request_id == request_id))
    if previous:
        if previous.conversation_id != conversation.id or previous.author_id != actor or previous.body != text or previous.media_id != media_id:
            raise HTTPException(409, 'El identificador de envío ya corresponde a otro mensaje.')
        return previous
    message = ChatMessage(conversation_id=conversation.id, direction='out', author_kind='agent',
        author_id=actor, body=text, media_id=media_id, media_kind='image' if media_id else None,
        status='queued', wa_request_id=request_id, created_at=now())
    try:
        async with session.begin_nested():
            session.add(message)
            await session.flush()
    except IntegrityError:
        previous = await session.scalar(select(ChatMessage).where(ChatMessage.wa_request_id == request_id))
        if (previous and previous.conversation_id == conversation.id
                and previous.author_id == actor and previous.body == text and previous.media_id == media_id):
            return previous
        raise HTTPException(409, 'El identificador de envío ya corresponde a otro mensaje.') from None
    conversation.bot_active = False
    conversation.last_message_at = now()
    await session.flush()
    return message


PLACEHOLDERS = ('Imagen', 'Video', 'Audio', 'Documento', 'Sticker')
ADOPT_BATCH = 10
ADOPT_DAYS = 45


async def adopt_old_media(factory) -> int:
    """Messages saved before attachments were supported say "[Audio: consultar en el teléfono]".
    The connector still holds the original message, so ask it to attach the file again while
    WhatsApp still serves it. What cannot be recovered is marked so it is not asked again."""
    since = now() - timedelta(days=ADOPT_DAYS)
    async with factory() as session:
        rows = (await session.execute(select(ChatMessage.id, ChatMessage.external_id, ChatConversation.phone)
            .join(ChatConversation, ChatConversation.id == ChatMessage.conversation_id).where(
            ChatConversation.channel_id == CHANNEL, ChatConversation.sender_key == '', ChatMessage.media_id.is_(None),
            ChatMessage.media_kind.is_(None),
            ChatMessage.external_id.is_not(None), ChatMessage.created_at >= since,
            or_(*[ChatMessage.body.like(f'[{label}: consultar en el teléfono]%') for label in PLACEHOLDERS]))
            .order_by(ChatMessage.id.desc()).limit(ADOPT_BATCH))).all()
    done = 0
    for message_id, external_id, phone in rows:
        result = await gateway.call('/media/adopt', {'phone': phone, 'external_id': external_id})
        async with factory() as session, session.begin():
            message = await session.get(ChatMessage, message_id, with_for_update=True)
            if message.media_kind is not None or message.media_id is not None:
                continue
            if result.get('adopted') and re.fullmatch(r'[a-f0-9]{64}', str(result.get('media_id'))) \
                    and result.get('media_kind') in MEDIA_KINDS:
                message.media_id, message.media_kind = result['media_id'], result['media_kind']
                seconds, size = result.get('media_seconds'), result.get('media_size')
                message.media_seconds = seconds if _whole(seconds, 86400) else None
                message.media_size = size if _whole(size, 2**31 - 1) else None
                name = result.get('media_name')
                message.media_name = name[:200] if isinstance(name, str) and not re.search(r'[\x00-\x1f]', name) else None
                # keep only the caption the sender wrote, not the placeholder text
                message.body = message.body.split(']', 1)[1].lstrip('\n') if ']' in message.body else ''
                done += 1
            else:
                message.media_kind = NO_MEDIA
    return done


async def cloud_outbox(payload: dict) -> dict:
    """A queued message (a scheduled one, say) leaving through the official API: the same answer shape
    as the connector's, plus "blocked" for what Meta refuses for good."""
    from . import cloud_api
    if payload.get('media_id'):
        return {'state': 'blocked', 'error': 'Los archivos se envían desde el chat de WhatsApp Cloud.'}
    try:
        return {'state': 'sent', 'external_id': await cloud_api.send_text(payload['phone'], payload['text']),
                'at': datetime.now(timezone.utc).isoformat()}
    except cloud_api.CloudError as exc:
        if exc.definitive:
            return {'state': 'blocked', 'error': exc.message}
        return {'state': 'unknown'}


async def tick(factory):
    # Exactly one worker per gateway. Database event commit precedes gateway acknowledgment.
    # With the official API as the sender the linked device is retired: nothing to read from it.
    events = [] if settings.wa_send_via == 'cloud' else await gateway.call('/events')
    for event in events:
        try:
            async with factory() as session, session.begin():
                await ingest(session, event)
        except MirrorEventError as exc:
            # The failed transaction has rolled back. Move, never discard, the ORIGINAL encrypted
            # event in the gateway so that later events and outbound messages can make progress.
            # If preservation fails (or the gateway is an older version), stop without ACK.
            await gateway.call('/events/quarantine', {'sequence': event['seq'], 'reason': exc.code})
            logger.warning('WhatsApp event preserved for review (sequence=%d reason=%s)', event['seq'], exc.code)
            continue
        await gateway.call('/events/ack', {'sequences': [event['seq']]})
    async with factory() as session:
        ids = list((await session.scalars(select(ChatMessage.id).join(ChatConversation).where(
            ChatConversation.channel_id == CHANNEL, ChatConversation.sender_key == active_sender(),
            # Cloud media belongs exclusively to cloud_send.deliver and its recovery worker.
            ChatMessage.media_id.is_(None) if settings.wa_send_via == 'cloud' else True,
            ChatMessage.wa_request_id.is_not(None), ChatMessage.status.in_(['queued', 'sending']))
            .order_by(ChatMessage.id).limit(25))).all())
    # Return to inbound import regularly even when the outbox is full. One send
    # may consume its 45s transport budget; do not then start 24 more slow sends.
    send_deadline = time.monotonic() + 15
    for message_id in ids:
        if time.monotonic() >= send_deadline:
            break
        async with factory() as session, session.begin():
            message = await session.get(ChatMessage, message_id, with_for_update=True)
            if message.status not in ('queued', 'sending'):
                continue
            conversation = await session.get(ChatConversation, message.conversation_id)
            registry = await registry_for(session, conversation)
            owner = registry.advisor_id if registry else conversation.advisor_id
            # Reassignment before transmission cancels a not-yet-attempted queued send.
            if message.status == 'queued' and owner != message.author_id:
                message.status = 'blocked'
                message.error = 'El contacto cambió de asesor antes de enviarse.'
                continue
            message.status = 'sending'
            payload = {'request_id': message.wa_request_id, 'phone': conversation.phone, 'text': message.body}
            if message.media_id:
                payload['media_id'] = message.media_id
        # Timeout: retain "sending" and query the SAME request id next tick, never a new send.
        result = await (cloud_outbox(payload) if settings.wa_send_via == 'cloud' else gateway.call('/send', payload))
        async with factory() as session, session.begin():
            message = await session.get(ChatMessage, message_id, with_for_update=True)
            if message.status in ('sent', 'delivered', 'read'):
                continue
            if result['state'] == 'offline':
                message.status = 'queued'
                break
            if result['state'] == 'blocked':
                message.status, message.error = 'blocked', result['error']
                continue
            message.external_id = result.get('external_id')
            message.status = result['state'] if result['state'] in ('sent', 'unknown') else 'unknown'
            if message.status == 'sent':
                message.sent_at = parse_time(result['at'])
                message.error = None
            else:
                message.error = 'Envío sin confirmar. Comprueba WhatsApp antes de enviar otro mensaje.'
            await apply_receipt(session, message)
            await after_send(session, message)
    async with factory() as session, session.begin():
        heartbeat = await session.get(MonitorState, 'whatsapp-worker')
        if heartbeat is None:
            heartbeat = MonitorState(account_id='whatsapp-worker')
            session.add(heartbeat)
        heartbeat.status = 'running'
        heartbeat.observed_at = now()
