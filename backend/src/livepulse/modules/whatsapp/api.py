import base64
import io
import logging
import re
import warnings
from time import perf_counter
from typing import Annotated, Literal
from urllib.parse import quote
from uuid import UUID, uuid4

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel, Field
from sqlalchemy import and_, case, func, or_, select, update
from sqlalchemy.orm import aliased

from ...shared.db import get_session
from ..analytics.models import MonitorState, UserRole
from ..chat import dm, dm_media, meta_graph
from ..chat.models import DM_CHANNELS, ChatConversation, ChatMessage
from ..chat.sender import sender_for, visible_sender
from ..chat.service import aware
from ..crm.sites import site_ids_of, visible_to
from ..identity.roles import permissions_of
from ..social_live.contacts import claim
from ..social_live.models import CapturedPhone, Live, PhoneRegistry
from ..social_live.security import require_scope
from . import cloud_api, cloud_send, gateway, outgoing_media, service
from .models import WaTemplate

INBOX_CHANNELS = (service.CHANNEL, *DM_CHANNELS)
WHATSAPP_ONLY = 'Esto solo está disponible en conversaciones de WhatsApp.'


router = APIRouter(prefix='/api/whatsapp', tags=['WhatsApp mirror'])
reader = require_scope('wa:read')
sender = require_scope('wa:send')
manager = require_scope('wa:manage')


def can(who, permission):
    return permission in permissions_of(who.get('role'))


def item(conversation, registry=None):
    return {'id': conversation.id, 'phone': conversation.phone, 'name': conversation.contact_name,
            'registry_id': registry.id if registry else None,
            'advisor_id': registry.advisor_id if registry else conversation.advisor_id,
            'contact_status': registry.status if registry else None,
            'unread': conversation.unread, 'last_message_at': aware(conversation.last_message_at)}


def media_of(message):
    """The attachment of a message as the screen needs it, or None."""
    if not message.media_id:
        return None
    return {'kind': message.media_kind or 'image', 'seconds': message.media_seconds,
            'name': message.media_name, 'size': message.media_size}


def message_item(message, *, cloud=False):
    body = message.body
    if cloud and message.direction == 'in' and not message.media_id:
        body = re.sub(r'^\[([^\]\n]{1,60}): consultar en el teléfono\]',
                      r'\1 sin contenido guardado. Solicita que lo reenvíen.', body)
    return {'id': message.id, 'direction': message.direction, 'author_kind': message.author_kind,
            'author_id': message.author_id, 'body': body, 'status': message.status,
            'error': message.error, 'at': aware(message.created_at),
            'template_preview': message.template_preview, 'is_broadcast': message.broadcast_id is not None,
            'has_image': bool(message.media_id) and (message.media_kind or 'image') == 'image',
            'media': media_of(message), 'media_unavailable': message.media_kind == service.NO_MEDIA,
            'sent_at': aware(message.sent_at), 'delivered_at': aware(message.delivered_at),
            'read_at': aware(message.read_at), 'observed_at': aware(message.observed_at)}


async def access(session, conversation_id, who, *, own=False):
    conversation = await session.get(ChatConversation, conversation_id, with_for_update=own)
    if (not conversation or conversation.channel_id not in INBOX_CHANNELS
            or conversation.sender_key != sender_for(conversation.channel_id)):
        raise HTTPException(404, 'Conversación no encontrada.')
    registry = await service.registry_for(session, conversation, lock=own)
    owner = registry.advisor_id if registry else conversation.advisor_id
    if own and owner != who['user_id']:
        raise HTTPException(409, 'Toma el contacto antes de responder. Si tiene otra asesora, debe reasignarlo un supervisor.')
    if not own and not can(who, 'wa:read_all'):
        in_my_site = conversation.site_id is not None and conversation.site_id in await site_ids_of(
            session, who['user_id'])
        free = owner is None and conversation.site_id is None
        if owner != who['user_id'] and not free and not in_my_site:
            raise HTTPException(403, 'Esta conversación pertenece a otra asesora u otra sede.')
    return conversation, registry


@router.get('/status')
async def status(response: Response, who=Depends(reader), session=Depends(get_session), chat_only: bool = False):
    response.headers['Cache-Control'] = 'no-store'
    if chat_only and cloud_api.sending_via_cloud():
        return {'state': 'unavailable', 'dm': meta_graph.configured(), 'cloud': cloud_api.ready()}
    try:
        result = await gateway.call('/status')
    except gateway.GatewayUnavailable as exc:
        return {'state': 'unavailable', 'detail': str(exc), 'dm': meta_graph.configured(),
                'cloud': cloud_api.ready()}
    if not can(who, 'wa:manage'):
        result.pop('qr', None)
    heartbeat = await session.get(MonitorState, 'whatsapp-worker')
    result['dm'] = meta_graph.configured()
    result['cloud'] = cloud_api.ready()
    result['sync_at'] = aware(heartbeat.observed_at) if heartbeat else None
    result['sync_ok'] = bool(heartbeat and (service.now() - aware(heartbeat.observed_at)).total_seconds() < 90)
    return result


@router.get('/cloud/sender')
async def cloud_sender(who=Depends(reader)):
    try:
        return {'phone': await cloud_api.sender_phone()}
    except cloud_api.CloudError as exc:
        raise HTTPException(503, exc.message) from None


@router.post('/connect')
async def connect(response: Response, who=Depends(manager)):
    response.headers['Cache-Control'] = 'no-store'
    try:
        return await gateway.call('/connect', {})
    except gateway.GatewayUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc


@router.get('/conversations')
async def conversations(q: str = Query('', max_length=100), offset: int = Query(0, ge=0),
                        who=Depends(reader), session=Depends(get_session)):
    query = select(ChatConversation, PhoneRegistry).outerjoin(
        PhoneRegistry, PhoneRegistry.phone == ChatConversation.phone).where(
        visible_sender(), ChatConversation.channel_id.in_(INBOX_CHANNELS))
    owner = case((PhoneRegistry.id.is_not(None), PhoneRegistry.advisor_id), else_=ChatConversation.advisor_id)
    if not can(who, 'wa:read_all'):
        query = query.where(visible_to(who['user_id'], owner))
    if q.strip():
        query = query.where(or_(ChatConversation.phone.contains(q.strip(), autoescape=True),
                               ChatConversation.contact_name.ilike('%' + q.replace('%', '').replace('_', '') + '%')))
    rows = (await session.execute(query.order_by(ChatConversation.last_message_at.desc().nullslast(),
                                                 ChatConversation.id.desc()).offset(offset).limit(51))).all()
    return {'items': [item(c, r) for c, r in rows[:50]], 'has_more': len(rows) > 50}


class OpenConversation(BaseModel):
    phone: str = Field(pattern=r'^\+[1-9]\d{7,14}$')


@router.post('/conversations')
async def open_conversation(body: OpenConversation, who=Depends(reader), session=Depends(get_session)):
    # Phone is explicit; never silently assume a country for international numbers.
    conversation = await service.conversation_for(session, body.phone)
    conversation, registry = await access(session, conversation.id, who)
    await session.commit()
    return item(conversation, registry)


@router.post('/conversations/{conversation_id}/claim')
async def take(conversation_id: int, who=Depends(sender), session=Depends(get_session)):
    conversation, registry = await access(session, conversation_id, who)
    if registry:
        await claim(session, registry.id, who['user_id'])
    else:
        result = await session.execute(update(ChatConversation).where(
            ChatConversation.id == conversation_id,
            or_(ChatConversation.advisor_id.is_(None), ChatConversation.advisor_id == who['user_id']))
            .values(advisor_id=who['user_id']))
        if result.rowcount != 1:
            raise HTTPException(409, 'Otra asesora tomó esta conversación.')
        await session.refresh(conversation)
    await session.commit()
    return item(conversation, registry)


class HistoryRequest(BaseModel):
    restart: bool = False


@router.post('/conversations/{conversation_id}/history', status_code=202)
async def recover_history(conversation_id: int, body: HistoryRequest,
                          who=Depends(reader), session=Depends(get_session)):
    conversation, _ = await access(session, conversation_id, who)
    if not (can(who, 'wa:manage') or can(who, 'wa:send')):
        raise HTTPException(403, 'No tienes permiso para solicitar historial.')
    anchor = await session.scalar(select(ChatMessage).where(
        ChatMessage.conversation_id == conversation.id, ChatMessage.external_id.is_not(None))
        .order_by(ChatMessage.created_at.desc(), ChatMessage.id.desc()).limit(1))
    if conversation.channel_id != service.CHANNEL:
        raise HTTPException(409, 'Pedir mensajes anteriores solo existe en WhatsApp.')
    if conversation.sender_key:
        raise HTTPException(409, 'El historial del dispositivo solo existe en el canal vinculado por QR.')
    if not anchor:
        raise HTTPException(409, 'Se necesita al menos un mensaje de WhatsApp en este chat para pedir anteriores.')
    try:
        result = await gateway.call('/history', {'phone': conversation.phone, 'external_id': anchor.external_id,
            'from_me': anchor.direction == 'out', 'at': int(aware(anchor.created_at).timestamp()),
            'restart': body.restart})
    except gateway.GatewayUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    if result.get('state') == 'offline':
        raise HTTPException(409, 'WhatsApp debe estar conectado para solicitar historial.')
    return result


@router.get('/conversations/{conversation_id}')
async def detail(conversation_id: int, before: int | None = Query(None, gt=0),
                 who=Depends(reader), session=Depends(get_session)):
    conversation, registry = await access(session, conversation_id, who)
    query = select(ChatMessage).where(ChatMessage.conversation_id == conversation.id)
    if before:
        cursor = await session.get(ChatMessage, before)
        if not cursor or cursor.conversation_id != conversation.id:
            raise HTTPException(400, 'El cursor no pertenece a esta conversación.')
        query = query.where(or_(ChatMessage.created_at < cursor.created_at,
                               and_(ChatMessage.created_at == cursor.created_at, ChatMessage.id < before)))
    messages = list((await session.scalars(query.order_by(
        ChatMessage.created_at.desc(), ChatMessage.id.desc()).limit(101))).all())
    names = dict((await session.execute(select(UserRole.user_id, UserRole.display_name).where(
        UserRole.user_id.in_([m.author_id for m in messages if m.author_id])))).all())
    first_id = select(ChatMessage.id).where(
        ChatMessage.conversation_id == conversation.id, ChatMessage.direction == 'out',
        ChatMessage.sent_at >= CapturedPhone.captured_at).order_by(ChatMessage.sent_at, ChatMessage.id)
    first_id = first_id.limit(1).correlate(CapturedPhone).scalar_subquery()
    first_message = aliased(ChatMessage)
    next_reply = select(func.min(ChatMessage.created_at)).where(
        ChatMessage.conversation_id == conversation.id, ChatMessage.direction == 'in',
        ChatMessage.created_at > first_message.sent_at).correlate(first_message).scalar_subquery()
    # One query for the timeline, not two extra database round trips per LIVE on every poll.
    appearances = (await session.execute(select(CapturedPhone, Live, first_message, next_reply)
        .join(Live, Live.id == CapturedPhone.live_id).outerjoin(first_message, first_message.id == first_id)
        .where(CapturedPhone.phone == conversation.phone).order_by(CapturedPhone.captured_at.desc()).limit(100))).all()
    lives = []
    for appearance, live, first, reply in appearances:
        # First outgoing AFTER this appearance, never a message from an older LIVE.
        lives.append({'live_id': live.id, 'title': live.title, 'account_id': live.account_id,
            'tiktoker_id': live.tiktoker_id, 'captured_at': aware(appearance.captured_at),
            'sent_at': aware(first.sent_at) if first else None,
            'delivered_at': aware(first.delivered_at) if first else None,
            'read_at': aware(first.read_at) if first else None, 'next_inbound_at': aware(reply),
            'seconds_to_send': (aware(first.sent_at) - aware(appearance.captured_at)).total_seconds() if first else None,
            'author_id': first.author_id if first else None,
            'source': ('social_pulse' if first.author_kind == 'agent' else 'phone') if first else None})
    parent_ids = {m.reply_to_external_id for m in messages[:100] if m.reply_to_external_id}
    quotes = dict((await session.execute(select(ChatMessage.external_id, ChatMessage.body).where(
        ChatMessage.conversation_id == conversation.id, ChatMessage.external_id.in_(parent_ids)
    ))).all()) if parent_ids else {}
    result = {**item(conversation, registry), 'cloud': cloud_api.ready(), 'messages': [
        {**message_item(m, cloud=bool(conversation.sender_key)), 'author_name': names.get(m.author_id), 'quoted_body': quotes.get(m.reply_to_external_id)} for m in reversed(messages[:100])],
              'has_more': len(messages) > 100, 'lives': lives}
    # Viewing in Social Pulse does not send a WhatsApp read receipt.
    return result


@router.post('/conversations/{conversation_id}/seen')
async def seen(conversation_id: int, who=Depends(sender), session=Depends(get_session)):
    conversation, _ = await access(session, conversation_id, who, own=True)
    conversation.unread = 0
    await session.commit()
    return {'ok': True}


class Outgoing(BaseModel):
    request_id: UUID
    text: str = Field(min_length=1, max_length=4000)


async def perf_counter_start():
    return perf_counter()


@router.post('/conversations/{conversation_id}/messages', status_code=202)
async def send(conversation_id: int, body: Outgoing, background: BackgroundTasks,
               started: Annotated[float, Depends(perf_counter_start)], who=Depends(sender),
               session=Depends(get_session)):
    authorized = perf_counter()
    conversation, _ = await access(session, conversation_id, who, own=True)
    accessed = perf_counter()
    if not body.text.strip():
        raise HTTPException(422, 'Escribe un mensaje.')
    if conversation.channel_id != service.CHANNEL:
        message = await dm.send_dm(session, conversation, who['user_id'], str(body.request_id), body.text.strip())
        return message_item(message)
    if cloud_api.sending_via_cloud():
        message = await cloud_send.send(session, conversation, who['user_id'], str(body.request_id),
                                        text=body.text.strip(), background=background)
        saved = perf_counter()
        if saved - started >= 0.5:
            logging.getLogger(__name__).info(
                'Slow WhatsApp enqueue auth_ms=%.0f access_ms=%.0f save_ms=%.0f',
                (authorized - started) * 1000, (accessed - authorized) * 1000, (saved - accessed) * 1000)
        return message_item(message)
    message = await service.queue_message(session, conversation, who['user_id'], str(body.request_id), body.text.strip())
    await session.commit()
    return message_item(message)


MAX_IMAGE = 8 * 1024 * 1024


@router.get('/messages/{message_id}/image')
async def image(message_id: int, who=Depends(reader), session=Depends(get_session)):
    message = await session.get(ChatMessage, message_id)
    if message is None or not message.media_id:
        raise HTTPException(404, 'Imagen no encontrada.')
    conversation, _ = await access(session, message.conversation_id, who)
    await session.commit()                          # no database connection held while downloading
    if conversation.channel_id == service.CHANNEL and conversation.sender_key:
        content, mime = await cloud_file(session, message, 'image')
        return Response(content, media_type=mime, headers={'Cache-Control': 'private, no-store',
                                                           'X-Content-Type-Options': 'nosniff'})
    try:
        data = await gateway.call('/images/' + message.media_id)
        if data.get('phone') != conversation.phone:
            raise HTTPException(502, 'La imagen no corresponde a esta conversación.')
        if data.get('mime') not in ('image/jpeg', 'image/png', 'image/webp'):
            raise HTTPException(502, 'Formato de imagen no compatible.')
        content = base64.b64decode(data['data'], validate=True)
        if len(content) > MAX_IMAGE:
            raise HTTPException(413, 'La imagen supera los 8 MB.')
    except gateway.GatewayUnavailable as exc:
        raise HTTPException(503, 'No se pudo recuperar la imagen. Reintenta; puede haber vencido en WhatsApp.') from exc
    return Response(content, media_type=data['mime'], headers={
        'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff',
        'Content-Disposition': 'inline'})


AUDIO = {'audio/aac', 'audio/ogg', 'audio/mpeg', 'audio/mp4', 'audio/webm', 'audio/wav', 'audio/amr'}
DOCUMENT = re.compile(r'^(application/(pdf|octet-stream|msword|rtf|zip|vnd\.ms-(excel|powerpoint)|'
                      r'vnd\.openxmlformats-officedocument\.[a-z.]+)|text/(plain|csv))$')
MB = 1024 * 1024
# kind -> (connector path, allowed types, size limit, shown in the page or downloaded)
MEDIA_RULES = {
    'image': ('/images/', {'image/jpeg', 'image/png', 'image/webp'}, 8 * MB, True),
    'sticker': ('/media/', {'image/webp'}, 1 * MB, True),
    'voice': ('/media/', AUDIO, 16 * MB, True),
    'audio': ('/media/', AUDIO, 16 * MB, True),
    'video': ('/media/', {'video/mp4', 'video/webm', 'video/3gpp'}, 24 * MB, True),
    'document': ('/media/', DOCUMENT, 24 * MB, False),
}


def byte_range(header, size):
    """A single `bytes=a-b` range (what audio and video players ask for), or None."""
    found = re.fullmatch(r'bytes=(\d*)-(\d*)', (header or '').strip())
    if not found or not (found.group(1) or found.group(2)):
        return None
    if found.group(1):
        start, end = int(found.group(1)), int(found.group(2)) if found.group(2) else size - 1
    else:
        start, end = max(0, size - int(found.group(2))), size - 1
    end = min(end, size - 1)
    if start > end or start >= size:
        raise HTTPException(416, 'Rango no válido.', headers={'Content-Range': f'bytes */{size}'})
    return start, end


@router.get('/messages/{message_id}/media')
async def media(message_id: int, request: Request, who=Depends(reader), session=Depends(get_session)):
    """The file of a message (image, voice note, audio, video, document, sticker), with the same
    access rule as the conversation. The type is checked here again, documents are only ever
    downloaded, and nothing is rendered from a type the browser could execute."""
    message = await session.get(ChatMessage, message_id)
    kind = (message.media_kind or 'image') if message is not None and message.media_id else None
    if kind not in MEDIA_RULES:
        raise HTTPException(404, 'Archivo no encontrado.')
    conversation, _ = await access(session, message.conversation_id, who)
    if conversation.channel_id != service.CHANNEL:
        return await social_media(session, message, kind, request)
    path, allowed, limit, inline = MEDIA_RULES[kind]
    if conversation.sender_key:
        content, mime = await cloud_file(session, message, kind)
        return file_response(content, mime, inline, message.media_name, request)
    await session.commit()                          # no database connection held while downloading
    try:
        data = await gateway.call(path + message.media_id)
    except gateway.GatewayUnavailable as exc:
        raise HTTPException(503, 'No se pudo recuperar el archivo. Reintenta; puede haber vencido en WhatsApp.') from exc
    mime = data.get('mime')
    if data.get('phone') != conversation.phone:
        raise HTTPException(502, 'El archivo no corresponde a esta conversación.')
    if not isinstance(mime, str) or (mime not in allowed if isinstance(allowed, set) else not allowed.match(mime)):
        raise HTTPException(502, 'Formato de archivo no compatible.')
    try:
        content = base64.b64decode(data['data'], validate=True)
    except (KeyError, ValueError, TypeError):
        raise HTTPException(502, 'Archivo dañado.') from None
    if len(content) > limit:
        raise HTTPException(413, f'El archivo supera los {limit // MB} MB.')
    return file_response(content, mime, inline, message.media_name, request)


async def cloud_file(session, message, kind):
    _, allowed, limit, _ = MEDIA_RULES[kind]
    attachment = await dm_media.of_message(session, message.id)
    if attachment is None or message.media_kind != kind:
        raise HTTPException(404, 'Archivo no encontrado.')
    if attachment.data is None:
        # End the read before going to Meta: a slow download must not hold a database connection
        # (with a few photos open at once the pool ran out and sending messages stalled).
        await session.commit()
        found = await cloud_api.download_media(attachment.url, limit, allowed)
        if not found:
            raise HTTPException(503, 'No se pudo descargar el archivo de WhatsApp.')
        attachment.mime, attachment.data = found
        attachment.size, attachment.fetched_at, attachment.url = len(found[1]), service.now(), None
        await session.commit()
        return found[1], found[0]
    if len(attachment.data) > limit or not cloud_api.accepts_media(allowed, attachment.mime or ''):
        raise HTTPException(502, 'Archivo no compatible.')
    return attachment.data, attachment.mime


async def social_media(session, message, kind: str, request: Request):
    """A Messenger / Instagram file, from the copy kept in the database (copied now if it is missing)."""
    attachment = await dm_media.of_message(session, message.id)
    if attachment is None or kind not in dm_media.RULES:
        raise HTTPException(404, 'Archivo no encontrado.')
    if not await dm_media.fetch(session, attachment, kind):
        await session.commit()
        raise HTTPException(503, 'No se pudo recuperar el archivo de Meta: puede haber vencido. Míralo en Meta Business Suite.')
    await session.commit()
    if not attachment.mime or not dm_media.allowed(kind, attachment.mime):
        raise HTTPException(502, 'Formato de archivo no compatible.')
    return file_response(attachment.data, attachment.mime, kind != 'document', message.media_name, request)


def file_response(content: bytes, mime: str, inline: bool, filename: str | None, request: Request):
    name = re.sub(r'[\x00-\x1f/\\\\"]', '_', filename or 'documento')[:120]
    headers = {'Cache-Control': 'private, max-age=86400', 'X-Content-Type-Options': 'nosniff',
               'Cross-Origin-Resource-Policy': 'same-origin', 'Accept-Ranges': 'bytes',
               'Content-Disposition': 'inline' if inline else f"attachment; filename*=UTF-8''{quote(name)}"}
    window = byte_range(request.headers.get('range'), len(content)) if inline else None
    if window:
        start, end = window
        headers['Content-Range'] = f'bytes {start}-{end}/{len(content)}'
        return Response(content[start:end + 1], 206, media_type=mime, headers=headers)
    return Response(content, media_type=mime, headers=headers)


@router.post('/conversations/{conversation_id}/media', status_code=202)
@router.post('/conversations/{conversation_id}/images', status_code=202)
async def send_media(conversation_id: int, background: BackgroundTasks, request_id: Annotated[UUID, Form()],
                     file: Annotated[UploadFile, File()],
                     text: Annotated[str, Form(max_length=4000)] = '',
                     who=Depends(sender), session=Depends(get_session)):
    # Validate the upload before locking the contact.
    attachment = await outgoing_media.read(file, text.strip()) if cloud_api.sending_via_cloud() else None
    conversation, _ = await access(session, conversation_id, who, own=True)
    if conversation.channel_id != service.CHANNEL:
        raise HTTPException(409, WHATSAPP_ONLY)
    if attachment:
        message = await cloud_send.send(session, conversation, who['user_id'], str(request_id),
                                        text=text.strip(), attachment=attachment, background=background)
        return message_item(message)
    content = await file.read(MAX_IMAGE + 1)
    if len(content) > MAX_IMAGE:
        raise HTTPException(413, 'La imagen supera los 8 MB.')
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error', Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(content)) as img:
                if img.format not in ('JPEG', 'PNG', 'WEBP') or img.width * img.height > 40_000_000:
                    raise ValueError
                img.verify()
    except (UnidentifiedImageError, ValueError, OSError, Image.DecompressionBombError,
            Image.DecompressionBombWarning):
        raise HTTPException(422, 'Selecciona una imagen JPG, PNG o WebP válida (hasta 40 megapíxeles).') from None
    try:
        stored = await gateway.call('/images', {'phone': conversation.phone,
                                               'data': base64.b64encode(content).decode('ascii')})
    except gateway.GatewayUnavailable as exc:
        raise HTTPException(503, 'No se pudo guardar la imagen; vuelve a intentar.') from exc
    message = await service.queue_message(session, conversation, who['user_id'], str(request_id),
                                           text.strip(), media_id=stored['media_id'])
    await session.commit()
    return message_item(message)


# ---- templates of the official API -----------------------------------------------------------------------------

def template_item(t: WaTemplate) -> dict:
    return {'id': t.id, 'name': t.name, 'language': t.language, 'category': t.category,
            'status': t.status, 'body': t.body, 'variables': t.variables, 'slot_fields': t.slot_fields or []}


@router.get('/templates')
async def templates(who=Depends(reader), session=Depends(get_session)):
    rows = (await session.scalars(select(WaTemplate).where(WaTemplate.status != 'DELETED')
                                  .order_by(WaTemplate.name, WaTemplate.language))).all()
    return {'items': [template_item(t) for t in rows], 'cloud': cloud_api.ready()}


MAX_TEMPLATE_IMAGE = 5_000_000


class TemplateDraft(BaseModel):
    slot_fields: list[Literal['codigo_cotizacion', 'asesor', 'sede', 'monto_cotizacion', 'nombre', '']] = Field(
        default_factory=list, max_length=20)
    quick_replies: list[str] = Field(default_factory=list, max_length=10)
    image_base64: str | None = Field(default=None, max_length=4 * ((MAX_TEMPLATE_IMAGE + 2) // 3))
    name: str = Field(min_length=1, max_length=512, pattern=r'^[a-z0-9_]+$')
    language: Literal['es', 'en_US']
    category: Literal['MARKETING', 'UTILITY']
    body: str = Field(min_length=1, max_length=1024)
    examples: list[Annotated[str, Field(min_length=1, max_length=200)]] = Field(default_factory=list)


template_manager = require_scope('wa:templates_manage')


def template_image_mime(content: bytes) -> str:
    try:
        if len(content) > MAX_TEMPLATE_IMAGE:
            raise ValueError
        with warnings.catch_warnings():
            warnings.simplefilter('error', Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(content)) as image:
                if image.format not in ('JPEG', 'PNG') or image.width * image.height > 40_000_000:
                    raise ValueError
                mime = Image.MIME[image.format]
                image.verify()
        return mime
    except (ValueError, OSError, SyntaxError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise HTTPException(422, 'Selecciona una imagen JPG o PNG válida de hasta 5 MB.') from None


def store_template_image(row, request, content, mime):
    row.image_url = str(request.url_for('template_image', template_id=row.id,
                                        image_key=str(uuid4())).replace(scheme='https'))
    row.image_data, row.image_mime = content, mime


@router.put('/templates/{template_id}/header-image')
async def attach_header_image(template_id: str, request: Request, file: UploadFile,
                              who=Depends(template_manager), session=Depends(get_session)):
    row = await session.get(WaTemplate, template_id, with_for_update=True)
    if row is None or not row.needs_image:
        raise HTTPException(409, 'La plantilla no requiere adjuntar una imagen.')
    content = await file.read(MAX_TEMPLATE_IMAGE + 1)
    store_template_image(row, request, content, template_image_mime(content))
    await session.commit()
    return {'attached': True}


@router.post('/templates', status_code=201)
async def create_template(draft: TemplateDraft, request: Request, who=Depends(template_manager),
                          session=Depends(get_session)):
    buttons = [label.strip() for label in draft.quick_replies]
    if any(not label or len(label) > 25 or not label.isprintable() for label in buttons):
        raise HTTPException(422, 'Cada botón necesita un texto de 1 a 25 caracteres en una línea.')
    if len({label.casefold() for label in buttons}) != len(buttons):
        raise HTTPException(422, 'Cada botón debe tener un texto distinto.')
    text = draft.body.strip()
    examples = [example.strip() for example in draft.examples]
    marker = re.compile(r'\{\{([1-9][0-9]*)\}\}')
    slots = list(dict.fromkeys(marker.findall(text)))
    remainder = marker.sub('', text)
    if (not text or '{' in remainder or '}' in remainder
            or slots != [str(i + 1) for i in range(len(examples))] or not all(examples)):
        raise HTTPException(422, 'Usa variables consecutivas desde {{1}} y un ejemplo por variable.')
    if draft.slot_fields and len(draft.slot_fields) != len(slots):
        raise HTTPException(422, 'Las variables no coinciden con el texto.')
    component = {'type': 'BODY', 'text': text}
    if examples:
        component['example'] = {'body_text': [examples]}
    content = None
    if draft.image_base64 is not None:
        try:
            content = base64.b64decode(draft.image_base64, validate=True)
            mime = template_image_mime(content)
        except (ValueError, OSError, SyntaxError, Image.DecompressionBombError, Image.DecompressionBombWarning):
            raise HTTPException(422, 'Selecciona una imagen JPG o PNG válida de hasta 5 MB.') from None
    try:
        handle = await cloud_api.upload_template_sample(content, mime) if content else None
        result = await cloud_api.submit_template(draft.name, draft.language, draft.category, component, handle, buttons)
    except cloud_api.CloudError as exc:
        raise HTTPException(409 if exc.definitive else 502, exc.message) from None

    if content or draft.slot_fields:
        key = result['id']
        row = await session.get(WaTemplate, key)
        if row is None:
            row = WaTemplate(id=key, name=draft.name, language=draft.language, category=draft.category,
                             status=result['status'], body=text, variables=len(slots))
            session.add(row)
        row.components = [component, {'type': 'BUTTONS', 'buttons': [
            {'type': 'QUICK_REPLY', 'text': label} for label in buttons]}]
        if content:
            row.components = [{'type': 'HEADER', 'format': 'IMAGE'}, *row.components]
        row.slot_fields = draft.slot_fields
        if content:
            store_template_image(row, request, content, mime)
        await session.commit()
    return result


@router.get('/template-images/{template_id}/{image_key}')
async def template_image(template_id: str, image_key: UUID, session=Depends(get_session)):
    row = await session.get(WaTemplate, template_id)
    if not row or not row.image_url or not row.image_url.endswith('/' + str(image_key)):
        raise HTTPException(404)
    await session.refresh(row, ['image_data'])
    return Response(row.image_data, media_type=row.image_mime, headers={'X-Content-Type-Options': 'nosniff'})


@router.post('/templates/sync')
async def sync_templates(who=Depends(template_manager), session=Depends(get_session)):
    """Read the templates (and their approval status) from Meta. Supervisors and admin."""
    try:
        return await cloud_send.sync_templates(session)
    except cloud_api.CloudError as exc:
        raise HTTPException(502 if not exc.definitive else 409, exc.message) from None


class TemplateOut(BaseModel):
    request_id: UUID
    template_id: str = Field(min_length=1, max_length=64)
    variables: list[Annotated[str, Field(max_length=200)]] = Field(default_factory=list, max_length=20)


@router.post('/conversations/{conversation_id}/template', status_code=202)
async def send_template(conversation_id: int, body: TemplateOut, who=Depends(sender),
                        session=Depends(get_session)):
    """Start (or restart, after 24 hours) a conversation with an approved template."""
    conversation, _ = await access(session, conversation_id, who, own=True)
    if conversation.channel_id != service.CHANNEL or not cloud_api.sending_via_cloud():
        raise HTTPException(409, 'Las plantillas solo existen cuando se envía por la API oficial de WhatsApp.')
    template = await session.get(WaTemplate, body.template_id)
    if template is None or template.status != 'APPROVED':
        raise HTTPException(409, 'Esa plantilla no está aprobada por Meta.')
    if template.needs_image:
        raise HTTPException(409, 'Adjunta la imagen de esta plantilla en Campañas antes del envío.')
    variables = [v.strip() for v in body.variables]
    if len(variables) != template.variables or any(not v for v in variables):
        raise HTTPException(422, f'La plantilla necesita {template.variables} variable(s), todas con texto.')
    message = await cloud_send.send(session, conversation, who['user_id'], str(body.request_id), template={
        'name': template.name, 'language': template.language, 'variables': variables,
        'image_url': template.image_url, 'preview': template.preview(),
        'body': cloud_api.fill(template.body, variables)})
    return message_item(message)
