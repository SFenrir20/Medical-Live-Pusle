"""Mass messages ("difusiones").

Built to be shown, not to be used often: on the WhatsApp mirror they are OFF by default and, even
when an admin turns them on, only reach the channel's test numbers inside a daily cap (see
chat/policy.py). On the official channel they are the normal tool. The same rules apply to every
recipient: opt-outs are skipped, a daily cap and a pause between messages are respected, and a
policy block pauses the whole broadcast instead of retrying forever.

Life of a broadcast: draft (audience preview, test message) -> start (the admin confirms the exact
number of recipients) -> sending in small batches by the worker -> done. It can be paused,
resumed or cancelled at any time."""
import re
from datetime import datetime, timedelta

from sqlalchemy import func, or_, select, update

from ..chat.models import ChatChannel, OptOut
from ..chat.policy import PolicyViolation
from ..chat.service import aware, get_conversation, send_message, utcnow
from ..whatsapp import cloud_api
from ..whatsapp.models import WaTemplate
from .models import Broadcast, BroadcastRecipient

BATCH = 5
MAX_AUDIENCE = 5000
HARD_STOP = {'broadcasts_disabled', 'test_only', 'daily_cap', 'channel_disabled',
             'channel_unavailable', 'template_unavailable'}
PER_PERSON = {'send_failed', 'send_unknown'}      # that person only: mark it and go on
FILTERS = {'statuses', 'live_ids', 'sources', 'captured_from', 'captured_to',
           'exclude_contacted_days', 'phones', 'require_consent', 'direct_phones', 'consent_confirmed',
           'skip_already_sent'}


QUOTE_FIELDS = {'codigo_cotizacion', 'asesor', 'sede', 'monto_cotizacion'}
TOKEN = re.compile(r'\{\{\s*(\w+)\s*(?:\|([^}]*))?\}\}')


def render(body: str, name: str | None, fields: dict | None = None) -> str:
    def fill(match):
        key = match.group(1)
        value = name if key == 'nombre' else (fields or {}).get(key)
        if key in QUOTE_FIELDS and not value:
            raise ValueError(f'Falta {key} para este destinatario.')
        return (value or match.group(2) or '').strip()

    return TOKEN.sub(fill, body).strip()


def clean_audience(raw: dict) -> dict:
    unknown = set(raw) - FILTERS
    if unknown:
        raise ValueError(f'Filtro desconocido: {", ".join(sorted(unknown))}')
    audience = dict(raw)
    audience['statuses'] = [s for s in audience.get('statuses', ['new'])
                            if s in ('new', 'contacted', 'qualified')] or ['new']
    audience['exclude_contacted_days'] = max(0, min(int(audience.get('exclude_contacted_days', 0)), 365))
    # By default only people who agreed to receive WhatsApp messages (see the CRM panel).
    audience['require_consent'] = bool(audience.get('require_consent', True))
    return audience


async def _audience_query(session, audience: dict, now: datetime):
    from ..social_live.models import PhoneRegistry
    query = select(PhoneRegistry.phone, PhoneRegistry.first_username).where(
        PhoneRegistry.status.in_(audience['statuses']),
        ~PhoneRegistry.phone.in_(select(OptOut.phone)))
    if audience.get('require_consent', True):
        from ..crm.models import ChatConsent
        query = query.where(PhoneRegistry.phone.in_(select(ChatConsent.phone).where(
            ChatConsent.status == 'granted')))
    if audience.get('live_ids'):
        query = query.where(PhoneRegistry.first_live_id.in_(audience['live_ids']))
    if audience.get('sources'):
        query = query.where(PhoneRegistry.first_source.in_(audience['sources']))
    if audience.get('captured_from'):
        query = query.where(PhoneRegistry.first_captured_at >= audience['captured_from'])
    if audience.get('captured_to'):
        query = query.where(PhoneRegistry.first_captured_at <= audience['captured_to'])
    if audience.get('phones'):
        from ..chat.service import normalize
        audience['phones'] = [normalize(p) for p in audience['phones']]
        query = query.where(PhoneRegistry.phone.in_(audience['phones']))
    days = audience.get('exclude_contacted_days', 0)
    if days:
        query = query.where(or_(PhoneRegistry.contacted_at.is_(None),
                                PhoneRegistry.contacted_at < now - timedelta(days=days)))
    return query.order_by(PhoneRegistry.first_captured_at, PhoneRegistry.id)


async def already_received(session, phones, template: tuple[str, str] | None) -> set[str]:
    """Of these numbers, the ones that already got this very template in another broadcast."""
    if not template or not phones:
        return set()
    name, language = template
    return set(await session.scalars(
        select(BroadcastRecipient.phone).join(Broadcast, Broadcast.id == BroadcastRecipient.broadcast_id).where(
            Broadcast.template_name == name, Broadcast.template_language == language,
            BroadcastRecipient.status == 'sent', BroadcastRecipient.phone.in_(list(phones)))))


async def direct_recipients(session, audience, template: tuple[str, str] | None = None, stats: dict | None = None):
    """The pasted numbers that may be written to. With `template`, whoever already received that template
    is left out (unless the admin turned `skip_already_sent` off); `stats` says how many were left out."""
    from ..crm.models import ChatConsent
    from ..social_live.service import normalize_phone

    raw = audience['direct_phones']
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_AUDIENCE:
        raise ValueError(f'Introduce entre 1 y {MAX_AUDIENCE} números.')
    if audience.get('consent_confirmed') is not True:
        raise ValueError('Confirma que estas personas autorizaron recibir mensajes de WhatsApp.')
    phones = {}
    for index, value in enumerate(raw, start=1):
        if not isinstance(value, str) or not re.fullmatch(r'\+?[0-9 ()-]{8,28}', value.strip()):
            raise ValueError(f'Revisa el teléfono en la posición {index}.')
        digits = re.sub(r'[^0-9]', '', value)
        phone = normalize_phone(value.strip())
        if not phone or phone.lstrip('+') not in (digits, '51' + digits):
            raise ValueError(f'Revisa el teléfono en la posición {index}.')
        phones[phone] = None
    blocked = set(await session.scalars(select(OptOut.phone).where(OptOut.phone.in_(phones))))
    blocked.update(await session.scalars(select(ChatConsent.phone).where(
        ChatConsent.phone.in_(phones), ChatConsent.status == 'revoked')))
    seen = set()
    if audience.get('skip_already_sent', True):
        seen = await already_received(session, set(phones) - blocked, template)
    if stats is not None:
        stats.update(valid=len(phones), opted_out=len(blocked), already_sent=len(seen))
    return [(phone, None) for phone in phones if phone not in blocked and phone not in seen]


async def preview(session, audience: dict, now: datetime | None = None, *,
                  template: tuple[str, str] | None = None) -> dict:
    audience = clean_audience(audience)
    if 'direct_phones' in audience:
        stats: dict = {}
        rows = await direct_recipients(session, audience, template, stats)
        return {'count': len(rows), 'sample': [{'phone': p, 'name': n} for p, n in rows[:5]], 'capped': False,
                'already_sent': stats.get('already_sent', 0), 'opted_out': stats.get('opted_out', 0)}
    query = await _audience_query(session, audience, now or utcnow())
    total = await session.scalar(select(func.count()).select_from(query.subquery())) or 0
    sample = (await session.execute(query.limit(5))).all()
    return {'count': total, 'sample': [{'phone': p, 'name': n} for p, n in sample],
            'capped': total > MAX_AUDIENCE}


async def find_template(session, name: str | None, language: str | None) -> WaTemplate | None:
    if not name or not language:
        return None
    return await session.scalar(select(WaTemplate).where(WaTemplate.name == name, WaTemplate.language == language))


def template_message(template: WaTemplate, broadcast: Broadcast, person: str | None, fields: dict | None = None) -> dict:
    """What goes to Meta for one person: the template, one text per {{n}}, and the text as it reads."""
    variables = [render(v, person, fields) for v in (broadcast.template_variables or [])]
    return {'name': template.name, 'language': template.language, 'variables': variables,
            'image_url': template.image_url, 'preview': template.preview(),
            'body': cloud_api.fill(template.body, variables)}


async def create(session, actor: str, name: str, channel_id: str, body: str,
                 audience: dict, template: dict | None = None, quotes: list[dict] | None = None) -> Broadcast:
    channel = await session.get(ChatChannel, channel_id)
    if channel is None:
        raise ValueError('Canal inexistente.')
    audience = clean_audience(audience)
    chosen = None
    if channel.kind == 'whatsapp_cloud':
        # Business-initiated messages on the official API must be an approved template.
        template = template or {}
        chosen = await find_template(session, template.get('name'), template.get('language'))
        if chosen is None or chosen.status != 'APPROVED':
            raise ValueError('Elige una plantilla aprobada por Meta (sincroniza las plantillas si no aparece).')
        variables = [str(v).strip()[:200] for v in template.get('variables') or []]
        if len(variables) != chosen.variables or any(not v for v in variables):
            raise ValueError(f'La plantilla necesita {chosen.variables} variable(s), todas con texto.')
        body = chosen.body
    elif template:
        raise ValueError('Las plantillas solo existen en la API oficial de WhatsApp.')
    if not body.strip() or len(body) > 1024:
        raise ValueError('El mensaje debe tener entre 1 y 1000 caracteres.')
    from ..chat.service import normalize
    required = {m.group(1) for v in (variables if chosen else []) for m in TOKEN.finditer(v)} & QUOTE_FIELDS
    quote_by_phone = {}
    if quotes and not required:
        raise ValueError('Selecciona una variable de cotización para usar el Excel.')
    if required and not quotes:
        raise ValueError('Carga el Excel de cotizaciones para personalizar la plantilla.')
    for index, row in enumerate(quotes or [], start=2):
        raw_phone = row['telefono'].strip()
        if not re.fullmatch(r'\+?[0-9 ()-]+', raw_phone) or not 8 <= len(re.sub(r'\D', '', raw_phone)) <= 15:
            raise ValueError(f'Fila {index}: teléfono inválido.')
        phone = normalize(raw_phone)
        if phone in quote_by_phone:
            raise ValueError(f'Fila {index}: hay dos cotizaciones para el mismo teléfono.')
        values = {key: row.get(key, '').strip() for key in required}
        missing = [key for key in sorted(required) if not values[key]]
        if missing:
            raise ValueError(f'Fila {index}: falta {", ".join(missing)}.')
        quote_by_phone[phone] = values
    if quote_by_phone:
        selected = {normalize(p) for p in audience['phones']} if 'phones' in audience else set(quote_by_phone)
        audience['phones'] = [phone for phone in quote_by_phone if phone in selected]
        if not audience['phones']:
            raise ValueError('Ninguna cotización coincide con los teléfonos seleccionados.')
    if 'direct_phones' in audience:
        if channel.kind != 'whatsapp_cloud':
            raise ValueError('Selecciona WhatsApp Cloud para enviar a números nuevos.')
        stats: dict = {}
        # With personalised quotes the same template is meant to be sent again, so nobody is left out.
        again = None if quote_by_phone or chosen is None else (chosen.name, chosen.language)
        rows = await direct_recipients(session, audience, again, stats)
        if quote_by_phone and any(p not in quote_by_phone for p, _ in rows):
            raise ValueError('Faltan cotizaciones para algunos números.')
        if not rows:
            if stats.get('already_sent'):
                raise ValueError('Todos esos números ya recibieron esta plantilla en otra difusión.')
            raise ValueError('La lista no tiene destinatarios disponibles para el envío.')
        audience = {'source': 'direct', 'consent_confirmed': True}
    else:
        rows = (await session.execute((await _audience_query(session, audience, utcnow()))
                                      .limit(MAX_AUDIENCE))).all()
    now = utcnow()
    broadcast = Broadcast(name=name.strip()[:120], channel_id=channel_id, body=body.strip(),
                          audience=audience, status='draft', created_by=actor, created_at=now,
                          template_name=chosen.name if chosen else None,
                          template_language=chosen.language if chosen else None,
                          template_variables=variables if chosen else None)
    session.add(broadcast)
    await session.flush()
    session.add_all([BroadcastRecipient(broadcast_id=broadcast.id, phone=p, name=n, quote_fields=quote_by_phone.get(p))
                     for p, n in rows])
    if quote_by_phone:
        broadcast.audience = {key: value for key, value in audience.items() if key != 'phones'}
    broadcast.total = len(rows)
    await session.flush()
    return broadcast


async def test_send(session, broadcast: Broadcast, phone: str, now: datetime | None = None, *, actor: str | None = None):
    """The message exactly as a recipient would get it, to ONE number (it counts against the
    same policy, so on the mirror the number must be in the test list)."""
    from ..chat.service import normalize
    phone = normalize(phone)
    conversation = await get_conversation(session, broadcast.channel_id, phone)
    chosen = await find_template(session, broadcast.template_name, broadcast.template_language)
    if broadcast.template_name and (not chosen or chosen.status != 'APPROVED'):
        raise ValueError('Sincroniza las plantillas y comprueba su estado e idioma en Meta.')
    if chosen and chosen.needs_image:
        raise ValueError('Adjunta la imagen de encabezado de esta plantilla antes de enviar la prueba.')
    recipient = await session.scalar(select(BroadcastRecipient).where(
        BroadcastRecipient.broadcast_id == broadcast.id, BroadcastRecipient.phone == phone))
    message = template_message(chosen, broadcast, conversation.contact_name,
                               recipient.quote_fields if recipient else None) if chosen else None
    return await send_message(session, conversation,
                              message['body'] if message else render(broadcast.body, conversation.contact_name),
                              author_kind='bot', author_id=actor or 'broadcast:test',
                              broadcast_id=broadcast.id, now=now, template=message)


async def start(session, broadcast: Broadcast, confirm_total: int, scheduled_at=None,
                now: datetime | None = None) -> Broadcast:
    now = now or utcnow()
    if broadcast.status not in ('draft', 'paused'):
        raise ValueError('Solo se puede iniciar una difusión en borrador o en pausa.')
    pending = await session.scalar(select(func.count()).select_from(BroadcastRecipient).where(
        BroadcastRecipient.broadcast_id == broadcast.id,
        BroadcastRecipient.status == 'pending')) or 0
    if confirm_total != pending or pending == 0:
        raise ValueError(f'Confirma el número exacto de destinatarios: son {pending}.')
    broadcast.pause_reason = None
    if scheduled_at and aware(scheduled_at) > now:
        broadcast.status, broadcast.scheduled_at = 'scheduled', aware(scheduled_at)
    else:
        broadcast.status, broadcast.started_at = 'sending', broadcast.started_at or now
    return broadcast


async def set_state(session, broadcast: Broadcast, action: str, now: datetime | None = None):
    now = now or utcnow()
    if action == 'pause' and broadcast.status in ('scheduled', 'sending'):
        broadcast.status, broadcast.pause_reason = 'paused', 'Pausada por un administrador.'
    elif action == 'resume' and broadcast.status == 'paused':
        broadcast.status, broadcast.pause_reason = 'sending', None
    elif action == 'cancel' and broadcast.status in ('draft', 'scheduled', 'sending', 'paused'):
        broadcast.status, broadcast.finished_at = 'cancelled', now
    else:
        raise ValueError('Esa acción no corresponde al estado actual.')
    return broadcast


async def _pause(broadcast: Broadcast, reason: str):
    broadcast.status, broadcast.pause_reason = 'paused', reason[:200]


async def tick(factory, now: datetime | None = None) -> int:
    """Send the next small batch of every broadcast that is sending (or due)."""
    now = now or utcnow()
    sent_now = 0
    async with factory() as session, session.begin():
        await session.execute(update(Broadcast).where(
            Broadcast.status == 'scheduled', Broadcast.scheduled_at <= now)
            .values(status='sending', started_at=now))
        active = (await session.scalars(select(Broadcast).where(Broadcast.status == 'sending')
                                        .order_by(Broadcast.id))).all()
        for broadcast in active:
            batch = (await session.scalars(select(BroadcastRecipient).where(
                BroadcastRecipient.broadcast_id == broadcast.id,
                BroadcastRecipient.status == 'pending').order_by(BroadcastRecipient.id)
                .limit(BATCH))).all()
            if not batch:
                broadcast.status, broadcast.finished_at = 'done', now
                continue
            chosen = await find_template(session, broadcast.template_name, broadcast.template_language)
            if broadcast.template_name and (chosen is None or chosen.status != 'APPROVED'):
                await _pause(broadcast, 'La plantilla ya no está aprobada o desapareció en Meta.')
                continue
            if chosen and chosen.needs_image:
                await _pause(broadcast, 'Adjunta la imagen de encabezado de esta plantilla.')
                continue
            for recipient in batch:
                conversation = await get_conversation(session, broadcast.channel_id,
                                                      recipient.phone, recipient.name)
                message = template_message(chosen, broadcast, conversation.contact_name, recipient.quote_fields) if chosen else None
                try:
                    await send_message(session, conversation,
                                       message['body'] if message else render(broadcast.body, conversation.contact_name),
                                       author_kind='bot', author_id=f'broadcast:{broadcast.id}',
                                       broadcast_id=broadcast.id, now=now, template=message)
                except PolicyViolation as problem:
                    if problem.code == 'opted_out':
                        recipient.status, recipient.error = 'skipped', problem.code
                        broadcast.skipped += 1
                        continue
                    if problem.code in PER_PERSON:
                        recipient.status, recipient.error = 'failed', problem.message[:200]
                        broadcast.failed += 1
                        continue
                    if problem.code in HARD_STOP:
                        await _pause(broadcast, problem.message)
                    break  # rate limits (retry) just wait for the next tick
                recipient.status, recipient.sent_at = 'sent', now
                broadcast.sent += 1
                sent_now += 1
    return sent_now
