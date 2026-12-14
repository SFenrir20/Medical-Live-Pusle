"""Convert WhatsApp Cloud webhook content to chat text and a private attachment reference."""
import json
import re

MEDIA_LABEL = {'image': 'Imagen', 'video': 'Video', 'audio': 'Audio', 'voice': 'Audio',
               'document': 'Documento', 'sticker': 'Sticker'}


def attachment_of(message: dict) -> dict | None:
    kind = message.get('type')
    if kind not in MEDIA_LABEL:
        return None
    data = message.get(kind)
    if not isinstance(data, dict) or not re.fullmatch(r'[0-9]{1,64}', str(data.get('id'))):
        return None
    if kind == 'audio' and data.get('voice') is True:
        kind = 'voice'
    name = None
    if kind == 'document':
        name = re.sub(r'[\x00-\x1f/\\]', '_', str(data.get('filename') or 'documento'))[:200]
    return {'kind': kind, 'url': str(data['id']), 'name': name}


def rows(items):
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []


def lines(*fields):
    return '\n'.join(str(x).strip() for x in fields if x is not None and str(x).strip()).replace('\x00', '')


def contact_text(contact):
    name = contact.get('name') or {}
    parts = [name.get('formatted_name') or lines(name.get('first_name'), name.get('last_name'))] \
        if isinstance(name, dict) else []
    org = contact.get('org')
    if isinstance(org, dict):
        parts.append(org.get('company'))
    parts.extend(x.get('phone') or x.get('wa_id') for x in rows(contact.get('phones')))
    parts.extend(x.get('email') for x in rows(contact.get('emails')))
    parts.extend(x.get('url') for x in rows(contact.get('urls')))
    for address in rows(contact.get('addresses')):
        parts.append(', '.join(str(address[k]) for k in ('street', 'city', 'state', 'country') if address.get(k)))
    return lines(*parts)


def flow_text(reply):
    fields = reply.get('response_json')
    if isinstance(fields, str):
        try:
            fields = json.loads(fields)
        except (ValueError, RecursionError):
            fields = None
    answers = []
    if isinstance(fields, dict):
        for key, value in fields.items():
            if key.lower() in ('flow_token', 'token', 'access_token'):
                continue
            if isinstance(value, list):
                value = ', '.join(str(x) for x in value if isinstance(x, (str, int, float)))
            if isinstance(value, (str, int, float)):
                answers.append(f'{key}: {value}')
    return lines('Formulario recibido', reply.get('body'), *answers)[:16000]


def text_of(message: dict) -> str:
    kind = message.get('type')
    if not isinstance(kind, str) or not re.fullmatch(r'[a-zA-Z0-9_]{1,64}', kind):
        kind = 'unknown'
    data = message.get(kind)
    data = data if isinstance(data, dict) else {}
    if kind == 'text':
        return data.get('body') if isinstance(data.get('body'), str) and data['body'] else 'Texto vacío'
    if kind == 'button':
        return lines(data.get('text') or data.get('payload')) or 'Botón pulsado'
    if kind == 'interactive':
        reply = data.get('button_reply') or data.get('list_reply') or {}
        if isinstance(reply, dict) and reply:
            return lines(reply.get('title') or reply.get('id'), reply.get('description')) or 'Opción seleccionada'
        if isinstance(data.get('nfm_reply'), dict):
            return flow_text(data['nfm_reply'])
        return lines('Respuesta interactiva', data.get('type'))
    if kind in MEDIA_LABEL:
        caption = lines(data.get('caption'))
        if attachment_of(message):
            return caption or f'[{MEDIA_LABEL[kind]}]'
        return lines(f'{MEDIA_LABEL[kind]} sin archivo disponible. Solicita que lo reenvíen.', caption)
    if kind == 'location':
        lat, lon = data.get('latitude'), data.get('longitude')
        coords = ''
        if isinstance(lat, (float, int)) and isinstance(lon, (float, int)) and -90 <= lat <= 90 and -180 <= lon <= 180:
            coords = f'{lat}, {lon}'
        return lines('Ubicación compartida', data.get('name'), data.get('address'), coords)
    if kind == 'contacts':
        return lines('Contactos compartidos', *(contact_text(c) for c in rows(message.get(kind))))
    if kind == 'reaction':
        return f"Reaccionó con {data['emoji']}" if data.get('emoji') else 'Retiró su reacción'
    if kind == 'order':
        products = [f"{x.get('quantity', 1)} × {x.get('product_retailer_id', 'Producto')} "
                    f"{x.get('item_price', '')} {x.get('currency', '')}" for x in rows(data.get('product_items'))]
        return lines('Pedido recibido', data.get('text'), *products)
    if kind == 'system':
        return lines('Aviso de WhatsApp', data.get('body') or data.get('type'))
    if kind in ('unsupported', 'unknown'):
        errors = rows(message.get('errors'))
        code = errors[0].get('code') if errors else None
        return lines('WhatsApp no entregó el contenido. Pide que lo reenvíen como texto o archivo.',
                     f'Código de Meta: {code}' if isinstance(code, int) else None)
    return lines(f'Mensaje de WhatsApp ({kind})', data.get('body') or data.get('text') or data.get('caption')
                 or 'Contenido no disponible. Solicita que lo reenvíen como texto o archivo.')
