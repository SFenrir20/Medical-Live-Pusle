"""Files sent on Messenger / Instagram (by the person, or by the page from outside the CRM).

Meta's webhook only carries a link to its own servers, and that link expires. The file is copied into
the database when the message arrives; if that fails it is tried again the first time someone opens it.
Only Meta's servers are ever contacted (every redirect is checked too), with a size limit per kind and
an allowlist of file types, so a webhook can never make the server fetch anything else."""
import logging
import re
import secrets
from urllib.parse import unquote, urlsplit

import httpx
from sqlalchemy import select

from .meta_graph import PHOTO_HOSTS
from .models import ChatAttachment
from .service import utcnow

log = logging.getLogger(__name__)

MB = 1024 * 1024
# Meta's attachment type -> what the chat shows
KINDS = {'image': 'image', 'video': 'video', 'audio': 'audio', 'file': 'document'}
AUDIO = {'audio/mpeg', 'audio/mp4', 'audio/aac', 'audio/ogg', 'audio/wav', 'audio/x-wav', 'audio/webm',
         'video/mp4'}                 # Messenger voice notes often come as an mp4 container
DOCUMENT = re.compile(r'^(application/(pdf|msword|rtf|zip|vnd\.ms-(excel|powerpoint)|'
                      r'vnd\.openxmlformats-officedocument\.[a-z.]+)|text/(plain|csv))$')
RULES = {
    'image': ({'image/jpeg', 'image/png', 'image/webp', 'image/gif'}, 8 * MB),
    'video': ({'video/mp4', 'video/webm', 'video/quicktime'}, 25 * MB),
    'audio': (AUDIO, 16 * MB),
    'document': (DOCUMENT, 25 * MB),
}
TIMEOUT = httpx.Timeout(10.0, connect=5.0)
MAX_ATTEMPTS = 5


def meta_link(url) -> bool:
    if not isinstance(url, str) or len(url) > 4096:
        return False
    parts = urlsplit(url)
    return parts.scheme == 'https' and (parts.hostname or '').lower().endswith(PHOTO_HOSTS)


def allowed(kind: str, mime: str) -> bool:
    types, _ = RULES[kind]
    return mime in types if isinstance(types, set) else bool(types.match(mime))


def attachments_of(message: dict) -> list[dict]:
    """The files of a webhook message that can be shown: [{'kind', 'url', 'name'}]."""
    out = []
    for item in message.get('attachments') or []:
        if not isinstance(item, dict):
            continue
        kind = KINDS.get(item.get('type'))
        url = (item.get('payload') or {}).get('url')
        if kind and meta_link(url):
            name = unquote(urlsplit(url).path.rsplit('/', 1)[-1])[:200] or None
            out.append({'kind': kind, 'url': url, 'name': name if kind == 'document' else None})
    return out


def new_media_id() -> str:
    return secrets.token_hex(32)          # same shape as the WhatsApp ones (64 hex), never guessable


async def download(url: str, kind: str) -> tuple[str, bytes] | None:
    """(type, bytes) from Meta's servers, or None. Redirects are followed by hand, each one checked."""
    _, limit = RULES[kind]
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False) as client:
            for _ in range(4):
                if not meta_link(url):
                    return None
                async with client.stream('GET', url) as response:
                    if response.status_code in (301, 302, 303, 307, 308):
                        url = response.headers.get('location', '')
                        continue
                    if response.status_code != 200:
                        return None
                    mime = response.headers.get('content-type', '').split(';')[0].strip().lower()
                    if not allowed(kind, mime):
                        return None
                    if int(response.headers.get('content-length') or 0) > limit:
                        return None
                    data = bytearray()
                    async for chunk in response.aiter_bytes():
                        data.extend(chunk)
                        if len(data) > limit:
                            return None
                    return mime, bytes(data)
    except (httpx.HTTPError, ValueError):
        return None
    return None


async def fetch(session, attachment: ChatAttachment, kind: str) -> bool:
    """Copy the file now if it is not here yet. True when it is stored."""
    if attachment.data is not None:
        return True
    if not attachment.url or attachment.attempts >= MAX_ATTEMPTS:
        return False
    attachment.attempts += 1
    await session.commit()          # save the attempt and free the database connection while Meta answers
    found = await download(attachment.url, kind)
    if found is None:
        log.warning('Messenger/Instagram file not downloaded (kind=%s attempt=%s)', kind, attachment.attempts)
        return False
    attachment.mime, attachment.data = found
    attachment.size, attachment.fetched_at, attachment.url = len(found[1]), utcnow(), None
    return True


async def of_message(session, message_id: int) -> ChatAttachment | None:
    return await session.scalar(select(ChatAttachment).where(ChatAttachment.message_id == message_id))
