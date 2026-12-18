"""Official WhatsApp API as the sender: free text inside 24 hours, approved templates outside it and in
mass messages, template sync, delivery failures reported later, and the policy of the channel."""
import hashlib
import hmac
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from livepulse.modules.automation import broadcasts as sender
from livepulse.modules.chat.models import ChatChannel, ChatConversation, ChatMessage, OptOut
from livepulse.modules.crm.models import AutoLog
from livepulse.modules.whatsapp import cloud_api, cloud_send, service
from livepulse.modules.whatsapp.models import WaTemplate
from livepulse.shared import auth as clerk
from livepulse.shared.config import settings

INGEST = {'Authorization': 'Bearer ingest-secret'}
API, WA, AUTO = '/api/social-live', '/api/whatsapp', '/api/automation'
HOOK, SECRET = '/api/whatsapp-cloud/webhook', 'app-secret-123'
PHONE = '+51987654321'
ROLES = {'jefa': 'jefe_marketing', 'ana': 'agente_ventas', 'bea': 'agente_ventas', 'sup': 'supervisor', 'boss': None}


def auth(user):
    return {'Authorization': f'Bearer {user}'}


@pytest.fixture
def cloud(monkeypatch):
    monkeypatch.setattr(settings, 'wa_send_via', 'cloud')
    monkeypatch.setattr(settings, 'wa_cloud_token', 'EAAB-secret')
    monkeypatch.setattr(settings, 'wa_cloud_phone_number_id', '15167466')
    monkeypatch.setattr(settings, 'wa_cloud_waba_id', '16727781')
    monkeypatch.setattr(settings, 'wa_cloud_app_secret', SECRET)
    monkeypatch.setattr(settings, 'admin_user_ids', ['boss'])
    monkeypatch.setattr(clerk, 'clerk_configured', lambda: True)

    def verify(token):
        if token not in ROLES:
            raise HTTPException(401)
        return {'id': token, 'role': ROLES[token]}

    monkeypatch.setattr(clerk, 'verify_token', verify)


@pytest.fixture
def meta(monkeypatch):
    class Fake:
        texts, templates, listing = [], [], []
        error = None

    fake = Fake()
    fake.texts, fake.templates, fake.user_texts = [], [], []

    async def send_text(phone, text, user_id=None):
        fake.texts.append((phone, text))
        if user_id:
            fake.user_texts.append((user_id, text))
        if fake.error:
            raise fake.error
        return f'wamid.T{len(fake.texts)}'

    async def send_template(phone, name, language, variables, image_url=None):
        fake.templates.append((phone, name, language, variables))
        if fake.error:
            raise fake.error
        return f'wamid.P{len(fake.templates)}'

    async def list_templates():
        return fake.listing

    monkeypatch.setattr(cloud_api, 'send_text', send_text)
    monkeypatch.setattr(cloud_api, 'send_template', send_template)
    monkeypatch.setattr(cloud_api, 'list_templates', list_templates)
    fake.listing = [
        {'id': '101', 'name': 'recordatorio_cita', 'language': 'es', 'category': 'UTILITY', 'status': 'APPROVED',
         'components': [{'type': 'BODY', 'text': 'Hola {{1}}, tu cita es el {{2}}.'}]},
        {'id': '102', 'name': 'promo_octubre', 'language': 'es', 'category': 'MARKETING', 'status': 'APPROVED',
         'components': [{'type': 'BODY', 'text': 'Hola {{1}}, tenemos una promoción para ti.'}]},
        {'id': '103', 'name': 'pendiente', 'language': 'es', 'category': 'MARKETING', 'status': 'PENDING',
         'components': [{'type': 'BODY', 'text': 'Texto'}]},
    ]
    return fake


async def hear(factory, phone=PHONE, minutes_ago=5):
    async with factory() as s, s.begin():
        await service.ingest(s, {'id': str(uuid4()), 'type': 'message', 'phone': phone,
                                 'external_id': str(uuid4()), 'from_me': False, 'body': 'Hola',
                                 'at': (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).isoformat()})


async def chat(client, phone=PHONE, user='ana'):
    r = await client.post(f'{WA}/conversations', headers=auth(user), json={'phone': phone})
    assert r.status_code == 200, r.text
    conversation = r.json()['id']
    assert (await client.post(f'{WA}/conversations/{conversation}/claim', headers=auth(user))).status_code == 200
    return conversation


async def text(client, conversation, body='Claro', user='ana', request_id=None):
    """Send, then read the message as stored: the answer itself says "queued" and Meta is called
    right after it (a background task, already done when the test client returns)."""
    answer = await client.post(f'{WA}/conversations/{conversation}/messages', headers=auth(user),
                               json={'request_id': request_id or str(uuid4()), 'text': body})
    if answer.status_code != 202:
        return answer
    assert answer.json()['status'] in ('queued', 'sent', 'delivered', 'read'), answer.text
    thread = (await client.get(f'{WA}/conversations/{conversation}', headers=auth(user))).json()['messages']
    stored = next(m for m in thread if m['id'] == answer.json()['id'])
    return SimpleNamespace(status_code=202, text=answer.text, json=lambda: stored)


async def sync(client):
    r = await client.post(f'{WA}/templates/sync', headers=auth('sup'))
    assert r.status_code == 200, r.text
    return r.json()


async def test_free_text_goes_out_inside_the_24_hour_window(env, cloud, meta):
    client, factory = env
    await hear(factory)
    conversation = await chat(client)
    request_id = str(uuid4())
    sent = await text(client, conversation, request_id=request_id)
    assert sent.status_code == 202 and sent.json()['status'] == 'sent'
    assert meta.texts == [(PHONE, 'Claro')]
    again = await text(client, conversation, request_id=request_id)
    assert again.json()['id'] == sent.json()['id'] and len(meta.texts) == 1        # one send per request id
    async with factory() as s:
        message = (await s.scalars(select(ChatMessage).where(ChatMessage.direction == 'out'))).one()
        assert (message.external_id, message.author_id, message.status) == ('wamid.T1', 'ana', 'sent')


async def test_after_24_hours_only_a_template_may_be_sent(env, cloud, meta):
    client, factory = env
    await hear(factory, minutes_ago=60 * 30)
    conversation = await chat(client)
    blocked = await text(client, conversation)
    assert blocked.status_code == 409 and 'plantilla' in blocked.json()['detail'] and meta.texts == []
    await sync(client)
    bad = await client.post(f'{WA}/conversations/{conversation}/template', headers=auth('ana'),
                            json={'request_id': str(uuid4()), 'template_id': '101', 'variables': ['Rosa']})
    assert bad.status_code == 422                                                    # needs two variables
    pending = await client.post(f'{WA}/conversations/{conversation}/template', headers=auth('ana'),
                                json={'request_id': str(uuid4()), 'template_id': '103', 'variables': []})
    assert pending.status_code == 409                                                # not approved yet
    ok = await client.post(f'{WA}/conversations/{conversation}/template', headers=auth('ana'),
                           json={'request_id': str(uuid4()), 'template_id': '101',
                                 'variables': ['Rosa', 'lunes 3 de agosto']})
    assert ok.status_code == 202 and ok.json()['body'] == 'Hola Rosa, tu cita es el lunes 3 de agosto.'
    assert meta.templates == [(PHONE, 'recordatorio_cita', 'es', ['Rosa', 'lunes 3 de agosto'])]


async def test_who_may_send_and_to_whom(env, cloud, meta):
    client, factory = env
    await hear(factory)
    conversation = await chat(client)
    assert (await text(client, conversation, user='bea')).status_code in (403, 409)   # another agent's chat
    async with factory() as s, s.begin():
        s.add(OptOut(phone=PHONE, reason='BAJA'))
    assert (await text(client, conversation)).status_code == 409                       # asked not to be messaged
    assert meta.texts == []


async def test_what_meta_refuses_is_recorded(env, cloud, meta):
    client, factory = env
    await hear(factory)
    conversation = await chat(client)
    meta.error = cloud_api.CloudError('La persona no tiene WhatsApp.', definitive=True, code=131026)
    refused = await text(client, conversation)
    assert refused.json()['status'] == 'blocked' and refused.json()['error'] == 'La persona no tiene WhatsApp.'
    meta.error = cloud_api.CloudError('No se pudo confirmar el envío con Meta.', definitive=False)
    assert (await text(client, conversation, body='otra vez')).json()['status'] == 'unknown'


async def test_templates_are_synced_by_supervisors_and_kept_up_to_date(env, cloud, meta):
    client, factory = env
    assert (await client.post(f'{WA}/templates/sync', headers=auth('ana'))).status_code == 403
    assert await sync(client) == {'synced': 3, 'deleted': 0}
    listed = (await client.get(f'{WA}/templates', headers=auth('ana'))).json()
    assert [t['name'] for t in listed['items']] == ['pendiente', 'promo_octubre', 'recordatorio_cita']
    assert {t['name']: t['variables'] for t in listed['items']}['recordatorio_cita'] == 2
    assert listed['cloud'] == {'send_via': 'cloud', 'configured': True, 'templates': True}
    meta.listing = meta.listing[:2]                                                     # one disappeared in Meta
    assert await sync(client) == {'synced': 2, 'deleted': 1}
    assert [t['name'] for t in (await client.get(f'{WA}/templates', headers=auth('ana'))).json()['items']] == [
        'promo_octubre', 'recordatorio_cita']
    # Meta approves the pending one later and tells us by webhook
    meta.listing = []
    async with factory() as s, s.begin():
        (await s.get(WaTemplate, '103')).status = 'PENDING'
    change = {'field': 'message_template_status_update',
              'value': {'event': 'APPROVED', 'message_template_id': 103, 'message_template_name': 'pendiente'}}
    body = json.dumps({'object': 'whatsapp_business_account', 'entry': [{'id': 'w', 'changes': [change]}]}).encode()
    sig = hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    assert (await client.post(HOOK, content=body, headers={'X-Hub-Signature-256': f'sha256={sig}'})).status_code == 200
    async with factory() as s:
        assert (await s.get(WaTemplate, '103')).status == 'APPROVED'


async def test_a_delivery_failure_reported_later_marks_the_message(env, cloud, meta):
    client, factory = env
    await hear(factory)
    conversation = await chat(client)
    assert (await text(client, conversation)).status_code == 202
    failed = {'field': 'messages', 'value': {'messaging_product': 'whatsapp', 'metadata': {'phone_number_id': '15167466'},
              'statuses': [{'id': 'wamid.T1', 'status': 'failed', 'timestamp': '1800000000',
                            'recipient_id': PHONE.lstrip('+'), 'errors': [{'code': 131047}]}]}}
    body = json.dumps({'object': 'whatsapp_business_account', 'entry': [{'id': 'w', 'changes': [failed]}]}).encode()
    sig = hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    assert (await client.post(HOOK, content=body, headers={'X-Hub-Signature-256': f'sha256={sig}'})).status_code == 200
    async with factory() as s:
        message = (await s.scalars(select(ChatMessage).where(ChatMessage.direction == 'out'))).one()
        assert message.status == 'blocked' and '24 horas' in message.error


async def test_the_channel_follows_the_sender_and_rejects_corrupt_images(env, cloud, meta):
    client, factory = env
    await hear(factory)
    conversation = await chat(client)
    async with factory() as s:
        assert (await s.get(ChatChannel, service.CHANNEL)).kind == 'whatsapp_cloud'
    photo = await client.post(f'{WA}/conversations/{conversation}/images', headers=auth('ana'),
                              data={'request_id': str(uuid4()), 'text': ''},
                              files={'file': ('a.png', b'\x89PNG\r\n\x1a\n' + b'0' * 40, 'image/png')})
    assert photo.status_code == 422
    status = (await client.get(f'{WA}/status', headers=auth('ana'))).json()
    assert status['cloud']['send_via'] == 'cloud' and status['cloud']['configured'] is True


async def test_in_mirror_mode_templates_do_not_exist(env, cloud, meta, monkeypatch):
    client, factory = env
    monkeypatch.setattr(settings, 'wa_send_via', 'mirror')
    await hear(factory)
    conversation = await chat(client)
    await sync(client)
    r = await client.post(f'{WA}/conversations/{conversation}/template', headers=auth('ana'),
                          json={'request_id': str(uuid4()), 'template_id': '101', 'variables': ['a', 'b']})
    assert r.status_code == 409


async def contacts(client, count):
    await client.post(f'{API}/accounts', headers=INGEST,
                      json={'id': 'medical', 'name': 'm', 'username': 'medical.cirugias'})
    await client.post(f'{API}/lives', headers=INGEST, json={
        'live_id': 'L1', 'account_id': 'medical', 'started_at': '2026-10-01T12:00:00'})
    phones = []
    for i in range(count):
        phone = f'98{i + 1:07d}'
        await client.post(f'{API}/lives/L1/comments', headers=INGEST, json={
            'username': f'user{i}', 'text': f'quiero info {phone}',
            'timestamp': (datetime.now(timezone.utc) - timedelta(minutes=500 - i)).isoformat()})
        phones.append('+51' + phone)
    return phones


async def test_a_broadcast_on_the_official_channel_is_an_approved_template(env, cloud, meta):
    client, factory = env
    phones = await contacts(client, 3)
    meta.listing[1]['components'].append({'type': 'BUTTONS', 'buttons': [{'text': 'Sede norte'}]})
    await sync(client)
    async with factory() as s, s.begin():
        await service.ensure_channel(s)
        (await s.get(WaTemplate, '102')).image_url = 'https://example.org/promo.png'
        (await s.get(ChatChannel, service.CHANNEL)).policy = {'min_delay_s': 0}       # no pause between sends
    base = {'name': 'Promo', 'channel_id': service.CHANNEL, 'audience': {'phones': phones, 'require_consent': False}}
    # a plain text is not enough, and neither is a template that is not approved
    assert (await client.post(f'{AUTO}/broadcasts', headers=auth('boss'), json={**base, 'body': 'Hola'})).status_code == 422
    pending = {**base, 'template_name': 'pendiente', 'template_language': 'es'}
    assert (await client.post(f'{AUTO}/broadcasts', headers=auth('boss'), json=pending)).status_code == 422
    wrong = {**base, 'template_name': 'promo_octubre', 'template_language': 'es', 'template_variables': []}
    assert (await client.post(f'{AUTO}/broadcasts', headers=auth('boss'), json=wrong)).status_code == 422
    good = {**base, 'template_name': 'promo_octubre', 'template_language': 'es',
            'template_variables': ['{{nombre|paciente}}']}
    created = await client.post(f'{AUTO}/broadcasts', headers=auth('boss'), json=good)
    assert created.status_code == 201, created.text
    bid = created.json()['id']
    assert created.json()['template_name'] == 'promo_octubre' and created.json()['total'] == 3
    assert (await client.get('/api/crm/contacts', headers=auth('boss'))).json()['items'] == []
    started = await client.post(f'{AUTO}/broadcasts/{bid}/start', headers=auth('boss'), json={'confirm_total': 3})
    assert started.status_code == 200, started.text
    assert await sender.tick(factory) == 3
    assert sorted(t[3][0] for t in meta.templates) == ['user0', 'user1', 'user2']        # {{nombre}} per person
    for path in ('/api/crm/conversations', '/api/crm/contacts'):
        listing = (await client.get(path, headers=auth('boss'))).json()['items']
        assert {row['phone'] for row in listing} == set(phones)
        assert (await client.get(path, headers=auth('sup'))).json()['items'] == []
    summary = (await client.get('/api/crm/summary', headers=auth('boss'))).json()
    assert summary['conversations'] == summary['contacts'] == 3
    detail = (await client.get(f'{AUTO}/broadcasts/{bid}', headers=auth('boss'))).json()
    assert detail['status'] == 'sending' or detail['sent'] == 3
    async with factory() as s:
        sent = (await s.scalars(select(ChatMessage).where(ChatMessage.broadcast_id == bid))).all()
        assert sorted(m.body for m in sent) == [f'Hola user{i}, tenemos una promoción para ti.' for i in range(3)]
        assert all(m.external_id.startswith('wamid.P') for m in sent)

        assert all(m.template_preview == {'image_url': 'https://example.org/promo.png',
                                          'buttons': ['Sede norte']} for m in sent)
        conv_id = sent[0].conversation_id
        parent = sent[0].external_id
        phone = (await s.get(ChatConversation, conv_id)).phone
    event = {'from': phone.lstrip('+'), 'type': 'button', 'id': 'wamid.selected', 'timestamp': '1800000000',
             'context': {'id': parent}, 'button': {'text': 'Sede norte'}}
    payload = {'object': 'whatsapp_business_account', 'entry': [{'changes': [{'field': 'messages', 'value': {
        'metadata': {'phone_number_id': '15167466'}, 'messaging_product': 'whatsapp', 'messages': [event]}}]}]}
    raw = json.dumps(payload).encode()
    signature = hmac.new(SECRET.encode(), raw, hashlib.sha256).hexdigest()
    assert (await client.post(HOOK, content=raw, headers={'X-Hub-Signature-256': 'sha256=' + signature})).status_code == 200
    history = (await client.get(f'{WA}/conversations/{conv_id}', headers=auth('boss'))).json()['messages']
    outgoing, = [m for m in history if m['direction'] == 'out']
    reply, = [m for m in history if m['direction'] == 'in']
    assert outgoing['is_broadcast'] and outgoing['template_preview']['buttons'] == ['Sede norte']
    assert reply['body'] == 'Sede norte' and reply['quoted_body'] == outgoing['body']


async def test_broadcast_failures_pause_or_skip_the_right_way(env, cloud, meta):
    client, factory = env
    phones = await contacts(client, 3)
    await sync(client)
    async with factory() as s, s.begin():
        await service.ensure_channel(s)
        (await s.get(ChatChannel, service.CHANNEL)).policy = {'min_delay_s': 0}       # no pause between sends
    body = {'name': 'Promo', 'channel_id': service.CHANNEL, 'audience': {'phones': phones, 'require_consent': False},
            'template_name': 'promo_octubre', 'template_language': 'es', 'template_variables': ['Rosa']}
    bid = (await client.post(f'{AUTO}/broadcasts', headers=auth('boss'), json=body)).json()['id']
    await client.post(f'{AUTO}/broadcasts/{bid}/start', headers=auth('boss'), json={'confirm_total': 3})
    # one person cannot receive it: only that person is marked, the others go out
    calls = {'n': 0}
    original = meta.templates

    async def flaky(phone, name, language, variables, image_url=None):
        calls['n'] += 1
        original.append((phone, name, language, variables))
        if calls['n'] == 1:
            raise cloud_api.CloudError('La persona no tiene WhatsApp.', definitive=True, code=131026)
        return f'wamid.P{calls["n"]}'

    cloud_api.send_template, saved = flaky, cloud_api.send_template
    try:
        assert await sender.tick(factory) == 2
    finally:
        cloud_api.send_template = saved
    detail = (await client.get(f'{AUTO}/broadcasts/{bid}', headers=auth('boss'))).json()
    assert detail['failed'] == 1 and detail['sent'] == 2
    # a rejected token pauses the whole broadcast instead of failing everyone
    phones2 = phones[:1]
    body2 = {**body, 'name': 'Otra', 'audience': {'phones': phones2, 'require_consent': False}}
    bid2 = (await client.post(f'{AUTO}/broadcasts', headers=auth('boss'), json=body2)).json()['id']
    await client.post(f'{AUTO}/broadcasts/{bid2}/start', headers=auth('boss'), json={'confirm_total': 1})
    meta.error = cloud_api.CloudError('El token venció.', definitive=True, code=190)
    assert await sender.tick(factory) == 0
    paused = (await client.get(f'{AUTO}/broadcasts/{bid2}', headers=auth('boss'))).json()
    assert paused['status'] == 'paused' and 'token' in paused['pause_reason']


async def test_a_conversation_is_not_created_twice_for_the_same_phone(env, cloud, meta):
    client, factory = env
    await hear(factory)
    await chat(client)
    async with factory() as s:
        assert len((await s.scalars(select(ChatConversation))).all()) == 1

async def test_submit_template_roles_and_examples(env, cloud, monkeypatch):
    client, _ = env
    calls = []

    async def post(path, payload):
        calls.append((path, payload))
        return {'id': '1234', 'status': 'PENDING'}

    monkeypatch.setattr(cloud_api, '_post', post)
    draft = {'name': 'cotizacion', 'language': 'es', 'category': 'UTILITY',
             'body': 'Tu sede es {{1}}.', 'examples': ['Sede de ejemplo']}
    endpoint = f'{WA}/templates'
    for role in ('supervisor', 'jefe_marketing', 'gerente'):
        monkeypatch.setitem(ROLES, 'tester', role)
        response = await client.post(endpoint, headers=auth('tester'), json=draft)
        assert response.status_code == 201
        assert response.json() == {'id': '1234', 'status': 'PENDING'}
        path, payload = calls[-1]
        assert path == '16727781/message_templates'
        assert payload['components'] == [{'type': 'BODY', 'text': draft['body'],
                                           'example': {'body_text': [draft['examples']]}}]
    assert (await client.post(endpoint, headers=auth('ana'), json=draft)).status_code == 403
    for body in ('{{2}}', '{{sede}}', '{{1'):
        response = await client.post(endpoint, headers=auth('sup'), json={**draft, 'body': body})
        assert response.status_code == 422
    assert len(calls) == 3


async def test_settings_reads_the_number_used_to_send_from_meta(env, cloud, monkeypatch):
    import httpx

    client, _ = env
    def metadata(request):
        assert request.url.path.endswith('/15167466')
        assert request.url.params['fields'] == 'display_phone_number'
        return httpx.Response(200, json={'display_phone_number': '+51 900 000 001'})

    http_client = httpx.AsyncClient
    monkeypatch.setattr(cloud_api.httpx, 'AsyncClient', lambda **kwargs: http_client(
        transport=httpx.MockTransport(metadata), **kwargs))
    response = await client.get(f'{WA}/cloud/sender', headers=auth('sup'))
    assert response.status_code == 200
    assert response.json() == {'phone': '+51 900 000 001'}


async def test_image_template_review_and_broadcast_header(env, cloud, monkeypatch):
    import base64
    import io
    from urllib.parse import urlsplit

    from PIL import Image

    from livepulse.modules.chat.channels import CloudApiAdapter

    client, factory = env
    image = io.BytesIO()
    Image.new('RGB', (3, 3), 'red').save(image, format='PNG')
    content = image.getvalue()
    posts = []

    async def upload(data, mime):
        assert data == content and mime == 'image/png'
        return 'sample-handle'

    async def post(path, payload):
        posts.append(payload)
        if path.endswith('/message_templates'):
            return {'id': '9876', 'status': 'PENDING'}
        return {'messages': [{'id': 'wamid.image'}]}

    monkeypatch.setattr(cloud_api, 'upload_template_sample', upload)
    monkeypatch.setattr(cloud_api, '_post', post)
    draft = {'name': 'promo_imagen', 'language': 'es', 'category': 'MARKETING',
             'body': 'Hola {{1}}.', 'examples': ['Ana'], 'image_base64': 'invalid',
             'quick_replies': ['San Isidro', 'Los Olivos']}
    assert (await client.post(f'{WA}/templates', headers=auth('sup'), json=draft)).status_code == 422
    draft['image_base64'] = base64.b64encode(content).decode()
    response = await client.post(f'{WA}/templates', headers=auth('sup'), json=draft)
    assert response.status_code == 201, response.text
    assert posts[0]['components'][-1] == {'type': 'BUTTONS', 'buttons': [
        {'type': 'QUICK_REPLY', 'text': 'San Isidro'}, {'type': 'QUICK_REPLY', 'text': 'Los Olivos'}]}
    assert posts[0]['components'][0] == {'type': 'HEADER', 'format': 'IMAGE',
                                         'example': {'header_handle': ['sample-handle']}}
    async with factory() as session:
        row = await session.get(WaTemplate, '9876')
        outgoing = sender.template_message(row, SimpleNamespace(template_variables=['Ana']), 'Ana')
    url = outgoing['image_url']
    response = await client.get(urlsplit(url).path)
    assert response.headers['content-type'] == 'image/png' and response.content == content
    await CloudApiAdapter().send_template(PHONE, outgoing['name'], 'es', outgoing['variables'], url)
    assert posts[-1]['template']['components'][0]['parameters'] == [{'type': 'image', 'image': {'link': url}}]


async def test_quote_values_are_matched_by_phone_in_each_message(env, cloud, meta):
    client, factory = env
    phones = await contacts(client, 3)
    await sync(client)
    async with factory() as session, session.begin():
        await service.ensure_channel(session)
        (await session.get(ChatChannel, service.CHANNEL)).policy = {'min_delay_s': 0}
    endpoint = f'{AUTO}/broadcasts'
    rows = [{'telefono': phone, 'codigo_cotizacion': f'C-{i}', 'asesor': f'Asesor {i}',
             'sede': f'Sede {i}', 'monto_cotizacion': f'S/ {i + 100}'}
            for i, phone in enumerate(phones[:2])]
    draft = {'name': 'Cotizaciones', 'channel_id': service.CHANNEL, 'template_name': 'promo_octubre',
             'template_language': 'es', 'audience': {'require_consent': False},
             'template_variables': ['{{codigo_cotizacion}} / {{asesor}} / {{sede}} / {{monto_cotizacion}}']}
    for invalid in ([], [rows[0], rows[0]], [{**rows[0], 'sede': ''}]):
        assert (await client.post(endpoint, headers=auth('sup'), json={**draft, 'quotes': invalid})).status_code == 422
    res = await client.post(endpoint, headers=auth('sup'), json={**draft, 'quotes': rows[::-1]})
    assert res.status_code == 201, res.text
    assert res.json()['total'] == 2
    path = f"{endpoint}/{res.json()['id']}"
    assert (await client.post(path + '/test', headers=auth('sup'), json={'phone': phones[2]})).status_code == 422
    assert (await client.post(path + '/start', headers=auth('sup'), json={'confirm_total': 2})).status_code == 200
    assert await sender.tick(factory) == 2
    assert {phone: params for phone, _, _, params in meta.templates} == {
        row['telefono']: [' / '.join(row[key] for key in ('codigo_cotizacion', 'asesor', 'sede', 'monto_cotizacion'))]
        for row in rows}


async def test_imported_image_template_can_test_with_empty_audience(env, cloud, meta):
    import io

    from PIL import Image

    client, factory = env
    meta.listing[1]['components'].insert(0, {'type': 'HEADER', 'format': 'IMAGE'})
    await sync(client)
    async with factory() as session, session.begin():
        await service.ensure_channel(session)
    draft = {'name': 'Reagendar', 'channel_id': service.CHANNEL, 'template_name': 'promo_octubre',
             'template_language': 'es', 'template_variables': ['Paciente']}
    created = await client.post(f'{AUTO}/broadcasts', headers=auth('sup'), json=draft)
    assert created.status_code == 201 and created.json()['total'] == 0
    path = f"{AUTO}/broadcasts/{created.json()['id']}"
    assert (await client.get(path, headers=auth('sup'))).json()['missing_image_for'] == '102'
    res = await client.post(path + '/test', headers=auth('sup'), json={'phone': PHONE})
    assert res.status_code == 422 and not meta.templates
    image = io.BytesIO()
    Image.new('RGB', (4, 4)).save(image, format='PNG')
    res = await client.put(f'{WA}/templates/102/header-image', headers=auth('sup'),
                           files={'file': ('promo.png', image.getvalue(), 'image/png')})
    assert res.status_code == 200, res.text
    assert (await client.get(path, headers=auth('sup'))).json()['image_url']
    assert (await client.post(path + '/test', headers=auth('sup'), json={'phone': PHONE})).status_code == 200


async def test_direct_numbers_preview_and_dispatch_without_crm_contacts(env, cloud, meta):
    client, factory = env
    await sync(client)
    async with factory() as s, s.begin():
        await service.ensure_channel(s)
        (await s.get(ChatChannel, service.CHANNEL)).policy = {'min_delay_s': 0}
        s.add(OptOut(phone='+51987654322', reason='Baja'))
    path = f'{AUTO}/broadcasts'
    audience = {'direct_phones': ['987654321', '+51 987 654 321', '+51987654322']}
    draft = {'name': 'Prueba directa', 'channel_id': service.CHANNEL, 'template_name': 'promo_octubre',
             'template_language': 'es', 'template_variables': ['Paciente'], 'audience': audience}
    assert (await client.post(path, headers=auth('sup'), json=draft)).status_code == 422
    audience['consent_confirmed'] = True
    preview = await client.post(path + '/preview', headers=auth('sup'), json={'audience': audience})
    assert preview.json()['count'] == 1, preview.text
    response = await client.post(path, headers=auth('sup'), json=draft)
    assert response.status_code == 201 and response.json()['total'] == 1, response.text
    bid = response.json()['id']
    assert (await client.post(f'{path}/{bid}/start', headers=auth('sup'), json={'confirm_total': 1})).status_code == 200
    assert await sender.tick(factory) == 1
    assert [item[0] for item in meta.templates] == ['+51987654321']


async def test_a_new_broadcast_leaves_out_who_already_got_that_template(env, cloud, meta):
    client, factory = env
    await sync(client)
    async with factory() as s, s.begin():
        await service.ensure_channel(s)
        (await s.get(ChatChannel, service.CHANNEL)).policy = {'min_delay_s': 0}
    path = f'{AUTO}/broadcasts'
    template = {'template_name': 'promo_octubre', 'template_language': 'es'}
    draft = {'name': 'Primera', 'channel_id': service.CHANNEL, **template, 'template_variables': ['Paciente'],
             'audience': {'direct_phones': ['987654321'], 'consent_confirmed': True}}
    first = (await client.post(path, headers=auth('sup'), json=draft)).json()
    assert (await client.post(f"{path}/{first['id']}/start", headers=auth('sup'),
                              json={'confirm_total': 1})).status_code == 200
    assert await sender.tick(factory) == 1

    again = {'direct_phones': ['987654321', '987654323'], 'consent_confirmed': True}
    preview = (await client.post(path + '/preview', headers=auth('sup'),
                                 json={'audience': again, **template})).json()
    assert (preview['count'], preview['already_sent']) == (1, 1)
    assert preview['sample'][0]['phone'] == '+51987654323'
    second = await client.post(path, headers=auth('sup'), json={**draft, 'name': 'Segunda', 'audience': again})
    assert second.status_code == 201 and second.json()['total'] == 1
    # Turned off by the admin, the number is sent again.
    forced = {**again, 'skip_already_sent': False}
    preview = (await client.post(path + '/preview', headers=auth('sup'),
                                 json={'audience': forced, **template})).json()
    assert (preview['count'], preview['already_sent']) == (2, 0)
    # Nobody new in the list: a clear refusal instead of an empty broadcast.
    only_old = {'direct_phones': ['987654321'], 'consent_confirmed': True}
    refused = await client.post(path, headers=auth('sup'), json={**draft, 'name': 'Tercera', 'audience': only_old})
    assert refused.status_code == 422 and 'ya recibieron' in refused.text


BSUID = 'PE.13491208655302741918'


def username_delivery(text='Hola, quiero una cita', wamid='wamid.U1', name='Rosa Quispe'):
    """What Meta sends when the person writes with a WhatsApp username and shares no phone."""
    value = {'messaging_product': 'whatsapp', 'metadata': {'phone_number_id': '15167466',
                                                           'display_phone_number': '51900000000'},
             'contacts': [{'profile': {'name': name, 'username': 'rosaq'}, 'user_id': BSUID}],
             'messages': [{'from_user_id': BSUID, 'id': wamid, 'timestamp': '1800000000', 'type': 'text',
                           'text': {'body': text}}]}
    body = json.dumps({'object': 'whatsapp_business_account',
                       'entry': [{'id': 'waba', 'changes': [{'field': 'messages', 'value': value}]}]}).encode()
    digest = hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    return body, {'X-Hub-Signature-256': f'sha256={digest}', 'Content-Type': 'application/json'}


async def test_a_person_with_a_whatsapp_username_becomes_a_chat_and_can_be_answered_by_user_id(
        env, cloud, meta, caplog):
    client, factory = env
    body, headers = username_delivery()
    with caplog.at_level('WARNING', logger='livepulse'):
        assert (await client.post(HOOK, content=body, headers=headers)).json() == {'received': 1}
        assert (await client.post(HOOK, content=body, headers=headers)).json() == {'received': 0}   # Meta resends
    assert not any(BSUID in r.getMessage() or 'quiero una cita' in r.getMessage() for r in caplog.records)

    async with factory() as s:
        row = (await s.scalars(select(ChatConversation))).one()
        assert (row.channel_id, row.phone, row.contact_ref, row.contact_name) == (
            service.CHANNEL, None, BSUID, 'Rosa Quispe')
        assert row.sender_key == '15167466' and row.unread == 1 and row.last_inbound_at is not None
    contacts = (await client.get('/api/crm/contacts', headers=auth('sup'))).json()['items']
    assert [(c['channel'], c['phone'], c['name']) for c in contacts] == [('whatsapp', None, 'Rosa Quispe')]

    assert (await client.post(f'{WA}/conversations/{row.id}/claim', headers=auth('sup'))).status_code == 200
    sent = await text(client, row.id, 'Claro, te ayudo', user='sup')
    assert sent.status_code == 202 and sent.json()['status'] == 'sent', sent.text
    assert meta.user_texts == [(BSUID, 'Claro, te ayudo')] and meta.texts == [(None, 'Claro, te ayudo')]

    # A template needs a phone number, so it is refused with the reason instead of sent to nobody.
    await sync(client)
    refused = await client.post(f'{WA}/conversations/{row.id}/template', headers=auth('sup'),
                                json={'request_id': str(uuid4()), 'template_id': '102', 'variables': ['Rosa']})
    assert refused.status_code == 409 and meta.templates == []


@pytest.mark.parametrize('stage', ['new', 'contacted'])
async def test_short_confirmation_moves_on_cloud_send_without_receipt(env, cloud, meta, stage):
    client, factory = env
    await hear(factory)
    cid = await chat(client)
    async with factory() as session, session.begin():
        conversation = await session.get(ChatConversation, cid)
        conversation.stage = stage
        conversation.appointment_label = 'Horario registrado'
    body = ('Perfecto 👌 Cita agendada, te esperamos ✅\n\n'
            'También te escribirán a WhatsApp para enviarte los datos de tu cita 😊✌️')
    for incomplete in ('¿Cita agendada, te esperamos?', 'No hay cita agendada', 'Cita agendada, te esperamos si confirmas'):
        await text(client, cid, incomplete)
    async with factory() as session:
        assert (await session.get(ChatConversation, cid)).stage == stage
    meta.error = cloud_api.CloudError('Prueba', definitive=True)
    await text(client, cid, body)
    async with factory() as session:
        assert (await session.get(ChatConversation, cid)).stage == stage
    meta.error = None
    for _ in range(2):
        result = await text(client, cid, body)
        assert result.json()['status'] == 'sent'
    async with factory() as session:
        current = await session.get(ChatConversation, cid)
        assert current.stage == 'qualified' and 'Cita agendada' in current.tags
        assert current.advisor_id == 'ana' and current.site_id is None
        assert current.appointment_label == 'Horario registrado' and current.appointment_at is None
        assert (await session.scalars(select(AutoLog))).one().conversation_id == cid


async def test_chat_cloud_status_does_not_wait_for_mirror(env, cloud, monkeypatch):
    from livepulse.modules.whatsapp import gateway

    async def unexpected(*args, **kwargs):
        pytest.fail('Cloud chat should not contact the linked device')

    monkeypatch.setattr(gateway, 'call', unexpected)
    client, _ = env
    response = await client.get(f'{WA}/status?chat_only=true', headers=auth('ana'))
    assert response.json()['cloud']['configured']


async def test_cloud_sends_share_client_until_shutdown(cloud, monkeypatch):
    import httpx

    clients = []
    original = httpx.AsyncClient

    def build(**options):
        transport = httpx.MockTransport(lambda request: httpx.Response(200, json={'messages': [{'id': 'wamid.1'}]}))
        clients.append(original(transport=transport, **options))
        return clients[-1]

    monkeypatch.setattr(httpx, 'AsyncClient', build)
    async with cloud_api.sender_pool():
        for body in ('Hola', 'Gracias'):
            assert await cloud_api.send_text(PHONE, body) == 'wamid.1'
        assert len(clients) == 1 and not clients[0].is_closed
    assert clients[0].is_closed



# ---- the send queue -------------------------------------------------------------------------------

async def test_the_agent_gets_the_message_back_before_meta_answers(env, cloud, meta, monkeypatch):
    client, factory = env
    await hear(factory)
    conversation = await chat(client)
    order = []
    original = cloud_api.send_text

    async def slow(*args, **kwargs):
        order.append('meta')
        return await original(*args, **kwargs)

    monkeypatch.setattr(cloud_api, 'send_text', slow)
    answer = await client.post(f'{WA}/conversations/{conversation}/messages', headers=auth('ana'),
                               json={'request_id': str(uuid4()), 'text': 'Hola'})
    assert answer.status_code == 202 and answer.json()['status'] == 'queued'
    assert order == ['meta']                      # Meta was called after the answer was built
    async with factory() as session:
        stored = await session.get(ChatMessage, answer.json()['id'])
        assert stored.status == 'sent' and stored.external_id


async def test_the_worker_sends_what_stayed_queued_and_never_resends_a_half_done_send(env, cloud, meta):
    client, factory = env
    await hear(factory)
    conversation = await chat(client)
    old = service.now() - timedelta(minutes=5)
    async with factory() as session, session.begin():
        for request_id, status in (('q-1', 'queued'), ('s-1', 'sending')):
            session.add(ChatMessage(conversation_id=conversation, direction='out', author_kind='agent',
                                    author_id='ana', body=f'texto {request_id}', status=status,
                                    wa_request_id=request_id, created_at=old))
    before = len(meta.texts)
    assert await cloud_send.recover(factory) == 2
    async with factory() as session:
        rows = {m.wa_request_id: m for m in (await session.scalars(select(ChatMessage).where(
            ChatMessage.wa_request_id.in_(('q-1', 's-1'))))).all()}
    assert rows['q-1'].status == 'sent'
    assert rows['s-1'].status == 'unknown' and 'Revisa WhatsApp' in rows['s-1'].error
    assert meta.texts[before:] == [(PHONE, 'texto q-1')]                 # only the queued one went out
    assert await cloud_send.recover(factory) == 0                         # nothing twice


async def test_a_queued_message_is_sent_only_once_even_if_both_try(env, cloud, meta):
    client, factory = env
    await hear(factory)
    conversation = await chat(client)
    async with factory() as session, session.begin():
        message = ChatMessage(conversation_id=conversation, direction='out', author_kind='agent',
                              author_id='ana', body='una vez', status='queued', wa_request_id='once')
        session.add(message)
    async with factory() as session:
        message_id = (await session.scalar(select(ChatMessage).where(ChatMessage.wa_request_id == 'once'))).id
    before = len(meta.texts)
    assert await cloud_send.deliver(factory, message_id) == 'sent'
    assert await cloud_send.deliver(factory, message_id) is None
    assert meta.texts[before:] == [(PHONE, 'una vez')]


@pytest.mark.parametrize(('name', 'kind', 'mime', 'data'), [
    ('foto.png', 'image', 'image/png', None),
    ('video.mp4', 'video', 'video/mp4', b'0000ftypisom....moov....avc1....mdat'),
    ('nota.mp3', 'audio', 'audio/mpeg', b'ID3' + bytes(60)),
    ('info.pdf', 'document', 'application/pdf', b'%PDF-1.7 example %%EOF'),
])
async def test_cloud_chat_media_is_uploaded_once_and_stays_private(env, cloud, monkeypatch, name, kind, mime, data):
    import io

    import httpx
    from PIL import Image

    if data is None:
        buf = io.BytesIO()
        Image.new('RGB', (3, 3)).save(buf, 'PNG')
        data = buf.getvalue()
    client, factory = env
    await hear(factory)
    conversation = await chat(client, user='jefa')
    requests = []

    def handle(req):
        requests.append(req)
        if req.url.path.endswith('/media'):
            return httpx.Response(200, json={'id': 'media-123'})
        return httpx.Response(200, json={'messages': [{'id': 'wamid.outgoing'}]})

    path = f'{WA}/conversations/{conversation}/media'
    caption = '' if kind == 'audio' else 'Adjunto'
    form = {'request_id': str(uuid4()), 'text': caption}
    files = {'file': (name, data, mime)}
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as sender_http:
        monkeypatch.setattr(cloud_api, '_sender', sender_http)
        assert (await client.post(path, headers=auth('bea'), data=form, files=files)).status_code == 409
        first = await client.post(path, headers=auth('jefa'), data=form, files=files)
        assert first.status_code == 202, first.text
        message = first.json()
        assert message['media']['kind'] == kind and message['media']['size'] == len(data)
        retry = await client.post(path, headers=auth('jefa'), data=form, files=files)
        assert retry.json()['id'] == message['id'] and retry.json()['status'] == 'sent'
        assert len(requests) == 2 and requests[0].url.path.endswith('/15167466/media')
        assert data in requests[0].content and mime.encode() in requests[0].content
        payload = json.loads(requests[1].content)
        assert payload['to'] == PHONE[1:] and payload['type'] == kind
        expected = {'id': 'media-123'}
        if caption:
            expected['caption'] = caption
        if kind == 'document':
            expected['filename'] = name
        assert payload[kind] == expected
        url = f"{WA}/messages/{message['id']}/media"
        assert (await client.get(url, headers=auth('bea'))).status_code == 403
        assert (await client.get(url, headers=auth('jefa'))).content == data
        other = {'file': ('otro.pdf', b'%PDF-1.7 another %%EOF', 'application/pdf')}
        assert (await client.post(path, headers=auth('jefa'), data=form, files=other)).status_code == 409
        assert len(requests) == 2


async def test_cloud_attachments_reject_invalid_files_captions_and_closed_window(env, cloud):
    client, factory = env
    await hear(factory, minutes_ago=1500)
    conversation = await chat(client)

    async def upload(filename, content, caption=''):
        response = await client.post(f'{WA}/conversations/{conversation}/media', headers=auth('ana'),
                                     data={'request_id': str(uuid4()), 'text': caption},
                                     files={'file': (filename, content, 'application/octet-stream')})
        return response.status_code

    assert await upload('audio.mp3', b'ID3' + bytes(50), 'Texto') == 422
    assert await upload('archivo.pdf', b'%PDF-1.7 test %%EOF', 'x' * 1025) == 422
    assert await upload('video.mp4', b'<html>Not video</html>') == 422
    assert await upload('imagen.png', bytes(5 * 1024 * 1024 + 1)) == 413
    assert await upload('archivo.pdf', b'%PDF-1.7 test %%EOF') == 409


async def test_cloud_worker_recovers_media_without_mirror_send_or_text_fallback(env, cloud, meta, monkeypatch):
    from fastapi import BackgroundTasks

    from livepulse.modules.whatsapp.outgoing_media import Attachment

    client, factory = env
    await hear(factory)
    conversation = await chat(client)
    calls = []

    async def upload(*args, **kwargs):
        calls.append(args)
        return 'wamid.recovered'

    monkeypatch.setattr(cloud_api, 'send_media', upload)
    data = b'%PDF-1.7 example %%EOF'
    file = Attachment('document', 'application/pdf', 'info.pdf', data, hashlib.sha256(data).hexdigest())
    async with factory() as session:
        chat_row = await session.get(ChatConversation, conversation)
        message = await cloud_send.send(session, chat_row, 'ana', str(uuid4()), text='Ficha',
                                        attachment=file, background=BackgroundTasks())
        mid = message.id
    await service.tick(factory)
    assert not calls and not meta.texts
    assert await cloud_send.recover(factory, service.now() + timedelta(seconds=30)) == 1
    assert await cloud_send.deliver(factory, mid) is None
    assert calls == [(PHONE, 'document', 'info.pdf', 'application/pdf', data, 'Ficha')]
    assert not meta.texts


async def test_refused_upload_never_posts_the_message(cloud, monkeypatch):
    import httpx

    calls = []

    def refuse(req):
        calls.append(req.url.path)
        return httpx.Response(400, json={'error': {'message': 'private'}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(refuse)) as sender_http:
        monkeypatch.setattr(cloud_api, '_sender', sender_http)
        with pytest.raises(cloud_api.CloudError) as error:
            await cloud_api.send_media(PHONE, 'audio', 'nota.mp3', 'audio/mpeg', b'ID3', '')
    assert error.value.definitive and 'private' not in str(error.value)
    assert len(calls) == 1 and calls[0].endswith('/media')
