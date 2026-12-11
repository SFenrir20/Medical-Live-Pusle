"""Meta's Graph API for Messenger and Instagram direct messages: sending a reply and reading the
person's name. The tokens live only in server variables and never appear in logs, errors or answers.

Meta only lets a page answer inside 24 hours of the person's last message (standard messaging). That
rule is enforced here before calling Meta, so an agent gets a clear reason instead of a rejected send."""
import logging
from dataclasses import dataclass
from datetime import timedelta
from urllib.parse import urlsplit

import httpx

from ...shared.config import settings

log = logging.getLogger(__name__)
WINDOW = timedelta(hours=24)
LIMITS = {'messenger': 2000, 'instagram': 1000}      # characters Meta accepts in one text message
SEND_TIMEOUT = httpx.Timeout(20, connect=5)
PROFILE_TIMEOUT = httpx.Timeout(3, connect=2)


class GraphError(Exception):
    """`definitive` = Meta answered and refused (retrying the same send will not help)."""

    def __init__(self, message: str, *, definitive: bool, code: int | None = None):
        super().__init__(message)
        self.message, self.definitive, self.code = message, definitive, code


@dataclass(frozen=True)
class Account:
    base: str
    sender: str                # the id in the URL: the page, or the Instagram account
    token: str


def account(kind: str) -> Account | None:
    """The credentials of a platform, or None when it is not configured."""
    base = 'https://graph.facebook.com'
    if kind == 'messenger':
        page, token = settings.meta_messenger_page_id, settings.meta_messenger_token
        return Account(base, page, token) if page and token else None
    if kind == 'instagram':
        token = settings.meta_instagram_token
        if not token:
            return None
        return Account(settings.meta_instagram_api.rstrip('/') or base,
                       settings.meta_instagram_account_id or 'me', token)
    return None


def configured() -> dict[str, bool]:
    return {kind: account(kind) is not None for kind in ('messenger', 'instagram')}


def url(acc: Account, path: str) -> str:
    return f'{acc.base}/{settings.meta_graph_version}/{path}'


def explain(status: int, body: dict | None) -> GraphError:
    """What Meta refused, in words an agent can act on (never the token, never raw payloads)."""
    if status >= 500:
        return GraphError('No se pudo confirmar el envío con Meta. Comprueba la conversación antes de '
                          'reenviar.', definitive=False)
    error = (body or {}).get('error') or {}
    code, sub = error.get('code'), error.get('error_subcode')
    if code == 190:
        text = 'El token de acceso venció o no es válido. Un administrador debe generar uno nuevo.'
    elif code in (10, 200, 230) or sub in (2018278, 2534022, 2534066):
        text = ('Meta no permite responder: pasó la ventana de 24 horas desde el último mensaje de la '
                'persona o falta el permiso de la app.')
    elif code == 551:
        text = 'La persona no está disponible para recibir mensajes.'
    elif code == 4 or code == 613 or status == 429:
        text = 'Meta está limitando los envíos. Espera un momento y reintenta.'
    else:
        text = 'Meta rechazó el mensaje.'
    return GraphError(text, definitive=status < 500 and status != 429, code=code)


async def send_text(kind: str, recipient: str, text: str) -> str:
    """Send one text reply; returns Meta's message id. Raises GraphError."""
    acc = account(kind)
    if acc is None:
        raise GraphError('Este canal no está configurado en el servidor.', definitive=True)
    payload = {'recipient': {'id': recipient}, 'messaging_type': 'RESPONSE', 'message': {'text': text}}
    try:
        async with httpx.AsyncClient(timeout=SEND_TIMEOUT) as client:
            response = await client.post(url(acc, f'{acc.sender}/messages'), json=payload,
                                         headers={'Authorization': f'Bearer {acc.token}'})
    except httpx.HTTPError:
        raise GraphError('No se pudo confirmar el envío con Meta. Comprueba la conversación antes de '
                         'reenviar.', definitive=False) from None
    try:
        body = response.json()
    except ValueError:
        body = None
    if response.status_code >= 400:
        log.warning('Meta refused a %s message (status=%s code=%s)', kind, response.status_code,
                    ((body or {}).get('error') or {}).get('code'))
        raise explain(response.status_code, body)
    message_id = (body or {}).get('message_id')
    if not isinstance(message_id, str) or not message_id:
        raise GraphError('Meta no devolvió el identificador del mensaje.', definitive=False)
    return message_id


PHOTO_HOSTS = ('.fbcdn.net', '.cdninstagram.com', '.fbsbx.com', '.facebook.com', '.instagram.com')


@dataclass(frozen=True)
class Profile:
    name: str | None = None
    picture: str | None = None


def safe_picture(link) -> str | None:
    """Only an https link to Meta's own image servers is ever kept (the browser will load it)."""
    if not isinstance(link, str) or len(link) > 1024:
        return None
    parts = urlsplit(link)
    host = (parts.hostname or '').lower()
    if parts.scheme != 'https' or not host.endswith(PHOTO_HOSTS):
        return None
    return link


async def log_token_owner(acc: Account) -> None:
    """When a lookup is refused, say which page the token belongs to next to the configured one (page
    ids are not secrets): a token of another page is the most common reason."""
    try:
        async with httpx.AsyncClient(timeout=PROFILE_TIMEOUT) as client:
            response = await client.get(url(acc, 'me'), params={'fields': 'id'},
                                        headers={'Authorization': f'Bearer {acc.token}'})
        body = response.json()
        owner = body.get('id') if response.status_code < 400 else None
        error = body.get('error') or {} if response.status_code >= 400 else {}
        why = f'status={response.status_code} code={error.get("code")} subcode={error.get("error_subcode")}'
    except (httpx.HTTPError, ValueError, AttributeError) as exc:
        owner, why = None, f'no answer ({type(exc).__name__})'
    log.warning('The token belongs to id=%s and the configured account is %s (%s)', owner, acc.sender, why)


async def messenger_participant_profile(acc: Account, ref: str, known: Profile) -> Profile:
    """Fill missing fields using the page conversation and the participant's picture edge."""
    async with httpx.AsyncClient(timeout=PROFILE_TIMEOUT,
                                 headers={'Authorization': f'Bearer {acc.token}'}) as client:
        async def read(path, params):
            try:
                response = await client.get(url(acc, path), params=params)
                if response.is_success:
                    body = response.json()
                    if isinstance(body, dict):
                        return body
            except (httpx.HTTPError, ValueError):
                pass
            return {}

        name, picture = known.name, known.picture
        if not name:
            body = await read(f'{acc.sender}/conversations', {
                'platform': 'messenger', 'user_id': ref, 'fields': 'participants', 'limit': 1,
            })
            for thread in body.get('data') or []:
                for person in (thread.get('participants') or {}).get('data') or []:
                    if person.get('id') == ref and isinstance(person.get('name'), str):
                        name = person['name'].strip()[:128] or None
        if not picture:
            body = await read(f'{ref}/picture', {'redirect': 'false', 'type': 'large'})
            image = body.get('data') or {}
            if not image.get('is_silhouette'):
                picture = safe_picture(image.get('url'))
        return Profile(name, picture)


async def profile(kind: str, ref: str) -> Profile:
    """The person's name and photo, if Meta shares them. Best effort: any failure is just "nothing"."""
    acc = account(kind)
    if acc is None:
        return Profile()
    fields = 'name,username,profile_pic' if kind == 'instagram' else 'first_name,last_name,profile_pic'
    try:
        async with httpx.AsyncClient(timeout=PROFILE_TIMEOUT) as client:
            response = await client.get(url(acc, ref), params={'fields': fields},
                                        headers={'Authorization': f'Bearer {acc.token}'})
        if response.status_code >= 400:
            try:
                error = (response.json() or {}).get('error') or {}
            except ValueError:
                error = {}
            # Codes only: Meta's text can echo the token, so it never reaches the log.
            log.warning('Meta did not share the %s profile (status=%s code=%s subcode=%s)', kind,
                        response.status_code, error.get('code'), error.get('error_subcode'))
            if error.get('code') == 100:
                await log_token_owner(acc)
                if kind == 'messenger':
                    return await messenger_participant_profile(acc, ref, Profile())
            return Profile()
        data = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        log.warning('Could not read the %s profile (%s)', kind, type(exc).__name__)
        return Profile()
    if not isinstance(data, dict):
        return Profile()
    if kind == 'instagram':
        name = data.get('name') or (f"@{data['username']}" if data.get('username') else None)
    else:
        name = ' '.join(p for p in (data.get('first_name'), data.get('last_name')) if p) or None
    name = name[:128] if isinstance(name, str) and name.strip() else None
    found = Profile(name, safe_picture(data.get('profile_pic')))
    if kind == 'messenger' and not (found.name and found.picture):
        return await messenger_participant_profile(acc, ref, found)
    return found
