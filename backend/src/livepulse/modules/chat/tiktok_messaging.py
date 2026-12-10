"""Accept private messages delivered by TikTok Business Messaging."""
import hashlib
import hmac
import json
import time
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request

from ...shared.config import settings
from ...shared.db import get_session
from .dm import DmError, ingest_dm

router = APIRouter(prefix='/api/integrations/tiktok', tags=['TikTok messaging'])


@router.post('/messages/webhook')
async def receive(request: Request, session=Depends(get_session)):
    secret = settings.tiktok_messaging_app_secret
    business = settings.tiktok_messaging_business_id
    if not secret or not business:
        raise HTTPException(503, 'Falta configurar TikTok Business Messaging.')
    raw = await request.body()
    if len(raw) > 1_000_000:
        raise HTTPException(413)
    parts = dict(piece.strip().split('=', 1) for piece in
                 request.headers.get('tiktok-signature', '').split(',') if '=' in piece)
    stamp = parts.get('t', '')
    if not (stamp.isascii() and stamp.isdigit() and len(stamp) <= 11
            and abs(time.time() - int(stamp)) <= 300):
        raise HTTPException(403)
    expected = hmac.new(secret.encode(), stamp.encode() + b'.' + raw, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected.encode(), parts.get('s', '').encode()):
        raise HTTPException(403)
    try:
        event = json.loads(raw)
        if not isinstance(event, dict):
            raise ValueError
        if event.get('event') not in ('im_receive_msg', 'im_receive_msg_eu') or event.get('user_openid') != business:
            return {'received': 0}
        content = json.loads(event['content'])
        if not isinstance(content, dict):
            raise ValueError
        conversation = content['conversation_id']
        mid = content['message_id']
        if not isinstance(conversation, str) or not conversation or not isinstance(mid, str):
            raise ValueError
        ref = hashlib.sha256((business + ':' + conversation).encode()).hexdigest()
        kind = content.get('type')
        body = content.get('text')
        if isinstance(body, dict):
            body = body.get('body') or body.get('text')
        if kind != 'text':
            body = '[Adjunto de TikTok]'
        if not isinstance(body, str) or not body.strip():
            raise ValueError
        name = content.get('from')
        fresh = await ingest_dm(session, 'tiktok', ref=ref, message_id=mid, text=body,
                                at=datetime.fromtimestamp(int(content['timestamp']) / 1000, tz=timezone.utc),
                                from_me=False, name=name if isinstance(name, str) else None)
    except (KeyError, ValueError, TypeError, OverflowError, OSError, DmError) as exc:
        raise HTTPException(422, 'Evento de mensaje inválido.') from exc
    await session.commit()
    return {'received': int(fresh)}
