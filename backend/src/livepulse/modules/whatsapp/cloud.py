"""WhatsApp Cloud API (the official Meta API): the webhook Meta calls.

Meta calls this URL for two things:
  * GET  — once, when you save the webhook in the Meta app: it sends `hub.verify_token` (the text
           you chose, WA_CLOUD_VERIFY_TOKEN) and `hub.challenge`, and expects the challenge back;
  * POST — every incoming message and every delivery status, signed with the app secret
           (header X-Hub-Signature-256 = sha256 HMAC of the exact body).

Nothing is trusted without the signature. Messages and statuses are translated into the same
events the WhatsApp mirror produces and go through the same ingestion (conversations, CRM,
funnels, rules), so the inbox does not care which of the two delivered them. Replays are harmless:
each event gets a deterministic id derived from the Meta message id.

Incoming photos keep a media reference for authenticated retrieval when opened."""
import hashlib
import hmac
import json
import logging
import re
from datetime import datetime, timezone
from uuid import NAMESPACE_URL, uuid5

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import PlainTextResponse
from sqlalchemy import select

from ...shared.config import settings
from ...shared.db import get_session
from ..chat import dm, dm_media
from ..chat.models import ChatConversation, ChatMessage
from . import cloud_api, service
from .models import WaTemplate

log = logging.getLogger(__name__)
router = APIRouter(prefix='/api/whatsapp-cloud', tags=['whatsapp-cloud'])
MAX_BODY = 1_000_000
MEDIA_LABEL = {'image': 'Imagen', 'video': 'Video', 'audio': 'Audio', 'voice': 'Audio',
               'document': 'Documento', 'sticker': 'Sticker'}


def signature_ok(secret: str, body: bytes, header: str | None) -> bool:
    if not secret or not header or not header.startswith('sha256='):
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header[len('sha256='):].strip().lower())


def stamp(value) -> str:
    try:
        return datetime.fromtimestamp(int(value), tz=timezone.utc).isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        return datetime.now(timezone.utc).isoformat()


def event_id(*parts) -> str:
    return str(uuid5(NAMESPACE_URL, 'wa-cloud:' + ':'.join(str(p) for p in parts)))


def image_ref(message: dict) -> str | None:
    image = message.get('image')
    if message.get('type') == 'image' and isinstance(image, dict):
        ref = image.get('id')
        if isinstance(ref, str) and re.fullmatch(r'[0-9]{1,64}', ref):
            return ref
    return None


def text_of(message: dict) -> str:
    """What the conversation shows for a message. Media waits for its download (next step)."""
    kind = message.get('type')
    if kind == 'text':
        return (message.get('text') or {}).get('body') or ''
    if kind == 'button':
        return (message.get('button') or {}).get('text') or ''
    if kind == 'interactive':
        reply = message.get('interactive') or {}
        chosen = reply.get('button_reply') or reply.get('list_reply') or {}
        return chosen.get('title') or ''
    if kind in MEDIA_LABEL:
        data = message.get(kind) or {}
        caption = (data.get('caption') or '').strip()
        if image_ref(message):
            return caption or '[Imagen]'
        holder = f'[{MEDIA_LABEL[kind]}: consultar en el teléfono]'
        return f'{holder}\n{caption}' if caption else holder
    return '[Mensaje no textual: consultar en el teléfono]'


def failures_of(payload: dict) -> list[tuple[str, int | None]]:
    """Messages Meta accepted but could not deliver (reported later, by status)."""
    out = []
    for entry in payload.get('entry') or []:
        for change in entry.get('changes') or []:
            value = change.get('value') or {}
            if (not settings.wa_cloud_phone_number_id
                    or (value.get('metadata') or {}).get('phone_number_id') != settings.wa_cloud_phone_number_id):
                continue
            for status in value.get('statuses') or []:
                if status.get('status') == 'failed' and status.get('id'):
                    code = ((status.get('errors') or [{}])[0]).get('code')
                    out.append((status['id'], code if isinstance(code, int) else None))
    return out


def census(payload: dict) -> dict[str, int]:
    """What a delivery carried, to tell "Meta sent nothing" from "we ignored it": messages and
    statuses for our number, and how many changes belonged to another number (counts only)."""
    wanted = settings.wa_cloud_phone_number_id
    out = {'messages': 0, 'statuses': 0, 'other_number': 0}
    for entry in payload.get('entry') or []:
        for change in entry.get('changes') or []:
            value = change.get('value') or {}
            if change.get('field') != 'messages':
                continue
            if not wanted or (value.get('metadata') or {}).get('phone_number_id') != wanted:
                out['other_number'] += len(value.get('messages') or []) + len(value.get('statuses') or [])
                continue
            out['messages'] += len(value.get('messages') or [])
            out['statuses'] += len(value.get('statuses') or [])
    return out


def template_updates_of(payload: dict) -> list[tuple[str, str]]:
    """(template id, new status) when Meta approves, rejects or pauses a template."""
    out = []
    for entry in payload.get('entry') or []:
        for change in entry.get('changes') or []:
            if change.get('field') != 'message_template_status_update':
                continue
            value = change.get('value') or {}
            if value.get('message_template_id') and value.get('event'):
                out.append((str(value['message_template_id']), str(value['event']).upper()[:20]))
    return out


def events_of(payload: dict) -> list[dict]:
    """Every message and delivery status in a webhook delivery, as mirror events."""
    wanted = settings.wa_cloud_phone_number_id
    out: list[dict] = []
    for entry in payload.get('entry') or []:
        for change in entry.get('changes') or []:
            value = change.get('value') or {}
            if change.get('field') != 'messages' or value.get('messaging_product') != 'whatsapp':
                continue
            if not wanted or (value.get('metadata') or {}).get('phone_number_id') != wanted:
                continue                                    # another number of the same account
            names = {c.get('wa_id'): (c.get('profile') or {}).get('name')
                     for c in value.get('contacts') or []}
            for message in value.get('messages') or []:
                sender, wamid = message.get('from'), message.get('id')
                if not sender and wamid and message.get('from_user_id'):
                    continue                    # a person with a WhatsApp username: see bsuid_events_of
                if not sender or not wamid:
                    # Without a phone there is no chat to put it in. Only the names of the fields are
                    # logged (never their values), to see what Meta sent instead of `from`.
                    log.warning('WhatsApp Cloud message without phone or id (type=%s fields=%s contact_fields=%s)',
                                str(message.get('type'))[:20], sorted(str(k)[:30] for k in message)[:15],
                                sorted({str(k)[:30] for c in value.get('contacts') or [] for k in c})[:10])
                    continue
                event = {'id': event_id('message', wamid), 'type': 'message', 'phone': f'+{sender}',
                         'external_id': wamid, 'from_me': False, 'at': stamp(message.get('timestamp')),
                         'body': text_of(message)}
                if ref := image_ref(message):
                    event['cloud_image'] = ref
                parent = (message.get('context') or {}).get('id')
                if isinstance(parent, str) and 0 < len(parent) <= 128:
                    event['reply_to_external_id'] = parent
                if names.get(sender):
                    event['name'] = names[sender][:128]
                out.append(event)
            for status in value.get('statuses') or []:
                wamid, recipient, state = status.get('id'), status.get('recipient_id'), status.get('status')
                if not wamid or not recipient:
                    continue
                if state == 'failed':
                    continue                                 # handled by failures_of
                if state not in ('sent', 'delivered', 'read'):
                    continue
                out.append({'id': event_id('status', wamid, state), 'type': 'receipt',
                            'phone': f'+{recipient}', 'external_id': wamid, 'status': state,
                            'at': stamp(status.get('timestamp')), 'clock': 'provider'})
    return out


BSUID = re.compile(r'^[A-Z]{2}(\.[A-Za-z0-9]{1,128})+$')


def bsuid_events_of(payload: dict) -> list[dict]:
    """Messages from people who write with a WhatsApp username and gave no phone: Meta sends only their
    business-scoped user id (`from_user_id`) and no `from`. They become conversations of the WhatsApp
    channel identified by that id, like Messenger people are identified by theirs."""
    wanted = settings.wa_cloud_phone_number_id
    out: list[dict] = []
    for entry in payload.get('entry') or []:
        for change in entry.get('changes') or []:
            value = change.get('value') or {}
            if change.get('field') != 'messages' or value.get('messaging_product') != 'whatsapp':
                continue
            if not wanted or (value.get('metadata') or {}).get('phone_number_id') != wanted:
                continue
            names = {c.get('user_id'): ((c.get('profile') or {}).get('name')
                                        or (c.get('profile') or {}).get('username'))
                     for c in value.get('contacts') or [] if isinstance(c, dict)}
            for message in value.get('messages') or []:
                ref, wamid = message.get('from_user_id'), message.get('id')
                if message.get('from') or not wamid or not isinstance(ref, str) or not BSUID.match(ref):
                    continue
                name = names.get(ref)
                image = image_ref(message)
                out.append({'attachments': [{'kind': 'image', 'url': image}] if image else [],
                            'ref': ref, 'message_id': str(wamid)[:128], 'text': text_of(message),
                            'at': datetime.fromisoformat(stamp(message.get('timestamp'))), 'from_me': False,
                            'name': name[:128] if isinstance(name, str) and name else None,
                            'sender_key': wanted})
    return out


DM_OBJECTS = {'page': 'messenger', 'instagram': 'instagram'}
ATTACHMENT_LABEL = {'image': 'Imagen', 'video': 'Video', 'audio': 'Audio', 'file': 'Documento',
                    'sticker': 'Sticker'}


def dm_text(message: dict) -> str:
    """What a direct message shows. Attachments wait for their download (a later step)."""
    text = (message.get('text') or '').strip()
    if text:
        return text
    labels = []
    for attachment in message.get('attachments') or []:
        label = ATTACHMENT_LABEL.get(attachment.get('type'))
        labels.append(f'[{label}: consultar en el teléfono]' if label
                      else '[Mensaje no textual: consultar en el teléfono]')
    return '\n'.join(labels) or '[Mensaje no textual: consultar en el teléfono]'


def dm_events_of(payload: dict) -> list[dict]:
    """Messages of a Messenger / Instagram delivery. Echoes are what the page itself sent."""
    out = []
    account_id = (settings.meta_messenger_page_id if payload.get('object') == 'page'
                  else settings.meta_instagram_account_id)
    for entry in payload.get('entry') or []:
        if account_id and account_id != 'me' and str(entry.get('id')) != account_id:
            continue
        for item in entry.get('messaging') or []:
            message = item.get('message')
            if not isinstance(message, dict) or not message.get('mid'):
                continue                                  # reads, deliveries, reactions: not needed yet
            echo = bool(message.get('is_echo'))
            person = (item.get('recipient') if echo else item.get('sender')) or {}
            try:
                at = datetime.fromtimestamp(int(item['timestamp']) / 1000, tz=timezone.utc)
            except (KeyError, TypeError, ValueError, OverflowError, OSError):
                at = datetime.now(timezone.utc)
            files = dm_media.attachments_of(message)
            text = dm_text(message)
            if files:
                text = (message.get('text') or '').strip()
                extra = len(message.get('attachments') or []) - 1
                if extra > 0:
                    text = (text + f'\n[+{extra} archivo(s) más: míralos en Meta Business Suite]').strip()
            out.append({'ref': person.get('id'), 'message_id': message['mid'], 'text': text,
                        'from_me': echo, 'at': at, 'attachments': files})
    return out


FILES_PER_DELIVERY = 4          # downloaded while Meta waits; the rest on first view


def dm_census(payload: dict) -> dict[str, int]:
    """Counts only, to tell "Meta sent nothing" from "we ignored it": entries for another page or
    account (a wrong META_*_ID), items in `messaging` and in `changes` (another payload format)."""
    account_id = (settings.meta_messenger_page_id if payload.get('object') == 'page'
                  else settings.meta_instagram_account_id)
    out = {'entries': 0, 'other_account': 0, 'messaging': 0, 'changes': 0}
    for entry in payload.get('entry') or []:
        out['entries'] += 1
        if account_id and account_id != 'me' and str(entry.get('id')) != account_id:
            out['other_account'] += 1
            continue
        out['messaging'] += len(entry.get('messaging') or [])
        out['changes'] += len(entry.get('changes') or [])
    return out


async def receive_dms(session, kind: str, payload: dict):
    done = 0
    pending: list = []
    for event in dm_events_of(payload):
        try:
            async with session.begin_nested():
                fresh = await dm.ingest_dm(session, kind, **event, pending=pending)
                if fresh and not event['from_me']:
                    await dm.learn_profile(session, await dm.conversation_for(session, kind, event['ref']))
                done += fresh
        except (dm.DmError, ValueError, OverflowError, OSError) as exc:
            log.warning('Direct message skipped (platform=%s reason=%s)', kind, getattr(exc, 'code', type(exc).__name__))
    await session.commit()
    seen = dm_census(payload)
    if seen['other_account'] or seen['changes'] or not done:
        log.warning('%s delivery not stored (entries=%s other_account=%s messaging=%s changes=%s stored=%s)',
                    kind, seen['entries'], seen['other_account'], seen['messaging'], seen['changes'], done)
    else:
        log.info('%s delivery (messaging=%s stored=%s)', kind, seen['messaging'], done)
    if pending:
        for attachment, file_kind in pending[:FILES_PER_DELIVERY]:
            await dm_media.fetch(session, attachment, file_kind)
        await session.commit()
    return {'received': done}


@router.get('/webhook')
async def verify(mode: str | None = Query(None, alias='hub.mode'),
                 token: str | None = Query(None, alias='hub.verify_token'),
                 challenge: str | None = Query(None, alias='hub.challenge')):
    """Meta's handshake when the webhook is saved."""
    expected = settings.wa_cloud_verify_token
    if not expected:
        raise HTTPException(503, 'El webhook de WhatsApp Cloud no está configurado.')
    if mode != 'subscribe' or token is None or challenge is None \
            or not hmac.compare_digest(token.encode(), expected.encode()):
        raise HTTPException(403, 'Verificación rechazada.')
    return PlainTextResponse(challenge)


@router.post('/webhook')
async def receive(request: Request, session=Depends(get_session)):
    if not settings.wa_cloud_app_secret:
        raise HTTPException(503, 'El webhook de WhatsApp Cloud no está configurado.')
    body = await request.body()
    if len(body) > MAX_BODY:
        raise HTTPException(413, 'Cuerpo demasiado grande.')
    if not signature_ok(settings.wa_cloud_app_secret, body, request.headers.get('x-hub-signature-256')):
        raise HTTPException(403, 'Firma no válida.')
    try:
        payload = json.loads(body)
    except ValueError:
        raise HTTPException(400, 'JSON no válido.') from None
    if isinstance(payload, dict) and payload.get('object') in DM_OBJECTS:
        return await receive_dms(session, DM_OBJECTS[payload['object']], payload)
    if not isinstance(payload, dict) or payload.get('object') != 'whatsapp_business_account':
        return Response(status_code=200)
    done = 0
    await service.ensure_channel(session)
    for template_id, state in template_updates_of(payload):
        row = await session.get(WaTemplate, template_id)
        if row is not None:
            row.status = state
    for wamid, code in failures_of(payload):
        message = await session.scalar(select(ChatMessage).join(ChatConversation).where(
            ChatConversation.channel_id == service.CHANNEL,
            ChatConversation.sender_key == settings.wa_cloud_phone_number_id,
            ChatMessage.external_id == wamid, ChatMessage.direction == 'out'))
        if message is not None:
            message.status = 'blocked'
            message.error = cloud_api.explain(400, {'error': {'code': code}}).message
        log.warning('WhatsApp Cloud message failed (code=%s)', code)
    for event in events_of(payload):
        try:
            async with session.begin_nested():
                await service.ingest(session, event, sender_key=settings.wa_cloud_phone_number_id,
                                     cloud_image=event.pop('cloud_image', None))
            done += 1
        except service.MirrorEventError as exc:
            # A bad item must not make Meta resend the whole delivery for days: it is skipped.
            log.warning('WhatsApp Cloud event skipped (reason=%s)', exc.code)
    for event in bsuid_events_of(payload):
        try:
            async with session.begin_nested():
                done += await dm.ingest_dm(session, service.CHANNEL, **event)
        except (dm.DmError, ValueError, OverflowError, OSError) as exc:
            log.warning('WhatsApp Cloud user-id message skipped (reason=%s)', getattr(exc, 'code', type(exc).__name__))
    await session.commit()
    seen = census(payload)
    if seen['other_number'] or (seen['messages'] and not done):
        # A message that does not show up in the CRM: either it was for another number or it was refused.
        log.warning('WhatsApp Cloud delivery not stored (messages=%s other_number=%s stored=%s)',
                    seen['messages'], seen['other_number'], done)
    else:
        log.info('WhatsApp Cloud delivery (messages=%s statuses=%s stored=%s)',
                 seen['messages'], seen['statuses'], done)
    return {'received': done}
