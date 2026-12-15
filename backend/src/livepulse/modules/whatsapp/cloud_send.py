"""Agents answering through the WhatsApp Cloud API: free text inside Meta's 24-hour window, approved
templates outside it, and keeping the templates of the account in step with Meta.

A message is saved first ("sending") and only then sent, so a retry with the same request id never sends
twice. Meta's answer confirms it; delivery and read arrive later by webhook (see cloud.py)."""
from datetime import timedelta

from fastapi import HTTPException
from sqlalchemy import select

from ..chat.models import ChatMessage, OptOut
from ..chat.service import aware
from . import cloud_api, service
from .models import WaTemplate

WINDOW = timedelta(hours=24)


def window_open(conversation) -> bool:
    last = conversation.last_inbound_at
    return last is not None and service.now() - aware(last) <= WINDOW


def check_can_send(conversation, *, template: bool) -> None:
    if cloud_api.credentials() is None:
        raise HTTPException(409, 'La API oficial de WhatsApp no está configurada en el servidor.')
    if not template and not window_open(conversation):
        raise HTTPException(409, 'Pasaron más de 24 horas desde el último mensaje de la persona: solo se '
                                 'puede enviar una plantilla aprobada.')


async def send(session, conversation, actor: str, request_id: str, *, text: str | None = None,
               template: dict | None = None) -> ChatMessage:
    """`template` = {'name', 'language', 'variables': [...], 'body': rendered text}."""
    shown = (template['body'] if template else text) or ''
    previous = await session.scalar(select(ChatMessage).where(ChatMessage.wa_request_id == request_id))
    if previous:
        if previous.conversation_id != conversation.id or previous.author_id != actor or previous.body != shown:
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
    message = ChatMessage(conversation_id=conversation_id, direction='out', author_kind='agent',
                          author_id=actor, body=shown, status='sending', wa_request_id=request_id,
                          template_preview=template.get('preview') if template else None,
                          created_at=service.now())
    session.add(message)
    conversation.bot_active = False
    conversation.last_message_at = service.now()
    await session.commit()                          # visible (and idempotent) before the network call
    message_id = message.id
    try:
        if template:
            wamid = await cloud_api.send_template(phone, template['name'], template['language'],
                                                  template['variables'], template.get('image_url'))
        else:
            wamid = await cloud_api.send_text(phone, shown, user_id=user_id)
        failure = None
    except cloud_api.CloudError as exc:
        wamid, failure = None, exc
    message = await session.get(ChatMessage, message_id, with_for_update=True)
    if failure is not None:
        message.status = 'blocked' if failure.definitive else 'unknown'
        message.error = failure.message
    else:
        message.external_id, message.status, message.error = wamid, 'sent', None
        message.sent_at = service.now()
        await service.apply_receipt(session, message)       # a receipt may have arrived first
        await service.after_send(session, message)
    await session.commit()
    await session.refresh(message)
    return message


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
