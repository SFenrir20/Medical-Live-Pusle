"""WhatsApp Cloud API (official, Meta): sending text, media and approved templates, and reading the templates
of the account. The token lives only in a server variable and never appears in logs, errors or answers.

Two rules of Meta shape everything here:
  * free text only inside 24 hours of the person's last message ("customer service window");
  * outside it (and for every mass message) only an approved template can be sent, and it is billed.
Meta reviews templates submitted by Social Pulse or WhatsApp Manager."""
import logging
import re
from contextlib import asynccontextmanager, nullcontext
from dataclasses import dataclass

import httpx

from ...shared.config import settings

log = logging.getLogger(__name__)
SEND_TIMEOUT = httpx.Timeout(20, connect=5)
READ_TIMEOUT = httpx.Timeout(20, connect=5)
VARIABLE = re.compile(r'\{\{\s*(\d+)\s*\}\}')


class CloudError(Exception):
    """`definitive` = Meta answered and refused; False = unknown whether it was delivered."""

    def __init__(self, message: str, *, definitive: bool, code: int | None = None):
        super().__init__(message)
        self.message, self.definitive, self.code = message, definitive, code


@dataclass(frozen=True)
class Credentials:
    token: str
    number_id: str
    waba_id: str


def credentials() -> Credentials | None:
    if not (settings.wa_cloud_token and settings.wa_cloud_phone_number_id):
        return None
    return Credentials(settings.wa_cloud_token, settings.wa_cloud_phone_number_id, settings.wa_cloud_waba_id)


def sending_via_cloud() -> bool:
    return settings.wa_send_via == 'cloud'


def ready() -> dict:
    """What the screen needs to know: is the official API the sender, and can it send / list templates."""
    creds = credentials()
    return {'send_via': settings.wa_send_via, 'configured': creds is not None,
            'templates': bool(creds and creds.waba_id)}


def url(path: str) -> str:
    return f'https://graph.facebook.com/{settings.meta_graph_version}/{path}'


def explain(status: int, body: dict | None) -> CloudError:
    """What Meta refused, in words an agent can act on (never the token, never raw payloads)."""
    if status >= 500:
        return CloudError('No se pudo confirmar el envío con Meta. Comprueba la conversación antes de '
                          'reenviar.', definitive=False)
    error = (body or {}).get('error') or {}
    code = error.get('code')
    if code == 190:
        text = 'El token de acceso venció o no es válido. Un administrador debe generar uno nuevo.'
    elif code == 131047:
        text = ('Pasaron más de 24 horas desde el último mensaje de la persona: solo se puede enviar una '
                'plantilla aprobada.')
    elif code in (131026,):
        text = 'La persona no tiene WhatsApp o no puede recibir este mensaje.'
    elif code in (131048, 131056, 130429, 80007) or status == 429:
        text = 'Meta está limitando los envíos de este número. Espera un momento.'
    elif code in (132000, 132001, 132005, 132007, 132012, 132015, 132016):
        text = f'Meta rechazó la plantilla (código {code}). Comprueba el idioma, el encabezado y las variables.'
    elif code in (131042, 131045):
        text = 'Hay un problema con el método de pago o el registro del número en Meta.'
    elif code == 131049:
        text = 'Meta no entregó el mensaje para cuidar la experiencia de la persona (muchos mensajes de marketing).'
    else:
        text = 'Meta rechazó el mensaje.'
    return CloudError(text, definitive=True, code=code)


_sender: httpx.AsyncClient | None = None


@asynccontextmanager
async def sender_pool():
    """One pool per API process. Workers without this lifespan use a temporary client."""
    global _sender
    limits = httpx.Limits(max_connections=60, max_keepalive_connections=12, keepalive_expiry=60)
    async with httpx.AsyncClient(timeout=SEND_TIMEOUT, limits=limits) as client:
        _sender = client
        try:
            yield
        finally:
            _sender = None


async def _post(path: str, payload: dict) -> dict:
    creds = credentials()
    if creds is None:
        raise CloudError('La API oficial de WhatsApp no está configurada en el servidor.', definitive=True)
    try:
        pool = nullcontext(_sender) if _sender is not None else httpx.AsyncClient(timeout=SEND_TIMEOUT)
        async with pool as client:
            response = await client.post(url(path), json=payload,
                                         headers={'Authorization': f'Bearer {creds.token}'})
    except httpx.HTTPError:
        raise CloudError('No se pudo confirmar el envío con Meta. Comprueba la conversación antes de '
                         'reenviar.', definitive=False) from None
    try:
        body = response.json()
    except ValueError:
        body = None
    if response.status_code >= 400:
        log.warning('Meta refused a WhatsApp message (status=%s code=%s)', response.status_code,
                    ((body or {}).get('error') or {}).get('code'))
        raise explain(response.status_code, body)
    return body or {}


def wamid(body: dict) -> str:
    found = ((body.get('messages') or [{}])[0]).get('id')
    if not isinstance(found, str) or not found:
        raise CloudError('Meta no devolvió el identificador del mensaje.', definitive=False)
    return found


def to_number(phone: str) -> str:
    return phone.lstrip('+')


async def sender_phone() -> str:
    creds = credentials()
    if not creds:
        raise CloudError('Falta configurar el número remitente de WhatsApp Cloud.', definitive=True)
    try:
        async with httpx.AsyncClient(timeout=READ_TIMEOUT) as client:
            response = await client.get(url(creds.number_id), params={'fields': 'display_phone_number'},
                                        headers={'Authorization': f'Bearer {creds.token}'})
            response.raise_for_status()
            phone = response.json().get('display_phone_number')
    except (httpx.HTTPError, ValueError, AttributeError):
        phone = None
    if not isinstance(phone, str) or not phone.strip():
        raise CloudError('No se pudo verificar el número remitente con Meta.', definitive=False)
    return phone.strip()


async def send_media(phone: str | None, kind: str, name: str, mime: str, data: bytes,
                     caption: str, *, user_id: str | None = None) -> str:
    creds = credentials()
    if not creds:
        raise CloudError('WhatsApp Cloud no está configurado.', definitive=True)
    # Upload privately. Only the second POST can actually deliver a message.
    try:
        pool = nullcontext(_sender) if _sender is not None else httpx.AsyncClient(timeout=SEND_TIMEOUT)
        async with pool as client:
            response = await client.post(url(f'{creds.number_id}/media'),
                                         headers={'Authorization': f'Bearer {creds.token}'},
                                         data={'messaging_product': 'whatsapp', 'type': mime},
                                         files={'file': (name, data, mime)}, timeout=60)
        response.raise_for_status()
        ref = response.json().get('id')
    except (httpx.HTTPError, ValueError, AttributeError):
        ref = None
    if not isinstance(ref, str) or not ref:
        raise CloudError('WhatsApp no recibió el archivo. Revisa su formato y vuelve a intentarlo.',
                         definitive=True)
    media = {'id': ref}
    if caption and kind != 'audio':
        media['caption'] = caption
    if kind == 'document':
        media['filename'] = name
    who = {'recipient': user_id} if phone is None and user_id else {'to': to_number(phone or '')}
    return wamid(await _post(f'{creds.number_id}/messages', {
        'messaging_product': 'whatsapp', 'recipient_type': 'individual', **who, 'type': kind, kind: media}))


async def send_text(phone: str | None, text: str, *, user_id: str | None = None) -> str:
    """Free text to a phone number, or to a business-scoped user id (BSUID) when the person writes with a
    WhatsApp username and Meta gave no phone: that goes in `recipient`, never in `to`."""
    creds = credentials()
    number = creds.number_id if creds else ''
    who = {'recipient': user_id} if phone is None and user_id else {'to': to_number(phone or '')}
    body = await _post(f'{number}/messages', {
        'messaging_product': 'whatsapp', 'recipient_type': 'individual', **who,
        'type': 'text', 'text': {'preview_url': False, 'body': text}})
    return wamid(body)


async def send_template(phone: str, name: str, language: str, variables: list[str],
                        image_url: str | None = None) -> str:
    creds = credentials()
    number = creds.number_id if creds else ''
    template: dict = {'name': name, 'language': {'code': language}}
    if variables:
        template['components'] = [{'type': 'body', 'parameters': [{'type': 'text', 'text': v}
                                                                    for v in variables]}]
    if image_url:
        template.setdefault('components', []).insert(0, {
            'type': 'header', 'parameters': [{'type': 'image', 'image': {'link': image_url}}]})
    body = await _post(f'{number}/messages', {
        'messaging_product': 'whatsapp', 'to': to_number(phone), 'type': 'template', 'template': template})
    return wamid(body)


async def upload_template_sample(content: bytes, mime: str) -> str:
    creds = credentials()
    if not creds or not creds.waba_id:
        raise CloudError('Configura WhatsApp Cloud antes de subir la imagen.', definitive=True)
    auth = {'Authorization': f'OAuth {creds.token}'}
    try:
        async with httpx.AsyncClient(timeout=SEND_TIMEOUT) as client:
            start = await client.post(url('app/uploads'), headers=auth,
                                      params={'file_length': len(content), 'file_type': mime})
            start.raise_for_status()
            session_id = start.json()['id']
            if not isinstance(session_id, str) or not session_id.startswith('upload:'):
                raise ValueError
            uploaded = await client.post(url(session_id), content=content,
                                         headers={**auth, 'file_offset': '0', 'Content-Type': mime})
            uploaded.raise_for_status()
            handle = uploaded.json()['h']
            if not isinstance(handle, str) or not handle:
                raise ValueError
            return handle
    except (httpx.HTTPError, KeyError, ValueError, TypeError):
        raise CloudError('Meta no pudo recibir la imagen de muestra. Revisa la conexión y los permisos.',
                         definitive=True) from None


async def submit_template(name: str, language: str, category: str, component: dict,
                          image_handle: str | None = None, quick_replies: list[str] | None = None) -> dict:
    creds = credentials()
    if not creds or not creds.waba_id:
        raise CloudError('Configura la cuenta de WhatsApp Business en el servidor.', definitive=True)
    components = [component]
    if image_handle:
        components.insert(0, {'type': 'HEADER', 'format': 'IMAGE', 'example': {'header_handle': [image_handle]}})
    if quick_replies:
        components.append({'type': 'BUTTONS', 'buttons': [
            {'type': 'QUICK_REPLY', 'text': label} for label in quick_replies]})
    try:
        result = await _post(f'{creds.waba_id}/message_templates', {
            'name': name, 'language': language, 'category': category, 'components': components})
    except CloudError as exc:
        if exc.definitive:
            raise CloudError(f'Meta rechazó la plantilla (código {exc.code}). Revisa el nombre, '
                             'el contenido y los permisos del token.', definitive=True) from None
        result = {}
    if not result.get('id') or not result.get('status'):
        raise CloudError('Consulta la plantilla en Meta antes de reintentar. '
                         'No se pudo confirmar el resultado.', definitive=False)
    return {'id': str(result['id']), 'status': result['status']}


async def list_templates() -> list[dict]:
    """The templates of the account, with their approval status. Raises CloudError."""
    creds = credentials()
    if creds is None or not creds.waba_id:
        raise CloudError('Falta el identificador de la cuenta de WhatsApp Business en el servidor.',
                         definitive=True)
    out: list[dict] = []
    next_url: str | None = url(f'{creds.waba_id}/message_templates')
    params: dict | None = {'limit': 100, 'fields': 'id,name,language,category,status,components'}
    try:
        async with httpx.AsyncClient(timeout=READ_TIMEOUT) as client:
            for _ in range(20):                                   # bounded paging
                response = await client.get(next_url, params=params,
                                            headers={'Authorization': f'Bearer {creds.token}'})
                if response.status_code >= 400:
                    raise explain(response.status_code, response.json() if response.content else None)
                data = response.json()
                out.extend(data.get('data') or [])
                next_url = ((data.get('paging') or {}).get('next'))
                params = None
                if not next_url:
                    break
    except httpx.HTTPError:
        raise CloudError('No se pudo consultar las plantillas en Meta.', definitive=False) from None
    return out


def body_of(components: list | None) -> str:
    for component in components or []:
        if component.get('type') == 'BODY':
            return component.get('text') or ''
    return ''


def variable_count(text: str) -> int:
    found = {int(n) for n in VARIABLE.findall(text)}
    return max(found) if found else 0


def fill(text: str, variables: list[str]) -> str:
    """The template body as the person receives it (for showing it in the conversation)."""
    return VARIABLE.sub(lambda m: variables[int(m.group(1)) - 1] if 0 < int(m.group(1)) <= len(variables)
                        else m.group(0), text)


def accepts_media(allowed, mime: str) -> bool:
    return mime in allowed if isinstance(allowed, set) else bool(allowed.fullmatch(mime))


async def download_media(ref: str | None, limit: int, allowed: set[str] | re.Pattern) -> tuple[str, bytes] | None:
    """Resolve a fresh signed link per attempt. Never forward the token to a redirect."""
    creds = credentials()
    if not creds or not ref or not re.fullmatch(r'[0-9]{1,64}', ref):
        return None
    headers = {'Authorization': f'Bearer {creds.token}'}
    try:
        async with httpx.AsyncClient(timeout=READ_TIMEOUT, follow_redirects=False) as client:
            info = await client.get(url(ref), params={'phone_number_id': creds.number_id}, headers=headers)
            if info.status_code != 200:
                return None
            meta = info.json()
            if not isinstance(meta, dict) or not isinstance(meta.get('url'), str):
                return None
            link = httpx.URL(meta['url'])
            if (link.scheme != 'https' or link.host != 'lookaside.fbsbx.com' or link.userinfo
                    or link.port not in (None, 443) or int(meta.get('file_size') or 0) > limit):
                return None
            async with client.stream('GET', link, headers=headers) as response:
                if response.status_code != 200 or int(response.headers.get('content-length') or 0) > limit:
                    return None
                mime = response.headers.get('content-type', '').split(';')[0].strip().lower()
                if not accepts_media(allowed, mime):
                    return None
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(data) + len(chunk) > limit:
                        return None
                    data.extend(chunk)
                if not data or (meta.get('file_size') and len(data) != int(meta['file_size'])):
                    return None
                return mime, bytes(data)
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, TypeError, OverflowError):
        return None
