"""WhatsApp Cloud API webhook: Meta's handshake, the signature on every delivery, messages and
statuses turned into conversations, and safe replays."""
import hashlib
import hmac
import json

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import select

from livepulse.modules.chat.models import ChatMessage
from livepulse.modules.whatsapp import cloud_api
from livepulse.modules.whatsapp.cloud_content import text_of
from livepulse.modules.whatsapp.models import MirrorReceipt
from livepulse.shared import auth as clerk
from livepulse.shared.config import settings

URL = '/api/whatsapp-cloud/webhook'
SECRET, VERIFY, NUMBER = 'app-secret-123', 'verify-me-please', '109876543210'


@pytest.fixture
def cloud(monkeypatch):
    monkeypatch.setattr(settings, 'wa_send_via', 'cloud')
    monkeypatch.setattr(settings, 'wa_cloud_app_secret', SECRET)
    monkeypatch.setattr(settings, 'wa_cloud_verify_token', VERIFY)
    monkeypatch.setattr(settings, 'wa_cloud_phone_number_id', NUMBER)
    monkeypatch.setattr(clerk, 'clerk_configured', lambda: True)

    def verify(token):
        if token != 'sup':
            raise HTTPException(401)
        return {'id': 'sup', 'role': 'supervisor'}

    monkeypatch.setattr(clerk, 'verify_token', verify)


def sign(body: bytes, secret=SECRET) -> dict:
    digest = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return {'X-Hub-Signature-256': f'sha256={digest}', 'Content-Type': 'application/json'}


def delivery(*, messages=None, statuses=None, number=NUMBER):
    value = {'messaging_product': 'whatsapp', 'metadata': {'phone_number_id': number,
                                                           'display_phone_number': '51900000000'}}
    if messages:
        value['messages'] = messages
        value['contacts'] = [{'wa_id': '51987654321', 'profile': {'name': 'Rosa Quispe'}}]
    if statuses:
        value['statuses'] = statuses
    return json.dumps({'object': 'whatsapp_business_account',
                       'entry': [{'id': 'waba', 'changes': [{'field': 'messages', 'value': value}]}]}).encode()


def text(wamid='wamid.AAA', body='Hola, quisiera una cita', at=1_800_000_000):
    return {'from': '51987654321', 'id': wamid, 'timestamp': str(at), 'type': 'text', 'text': {'body': body}}


async def post(client, body, headers=None):
    return await client.post(URL, content=body, headers=headers if headers is not None else sign(body))


async def test_meta_handshake_returns_the_challenge_only_with_the_right_token(env, cloud):
    client, _ = env
    ok = await client.get(URL, params={'hub.mode': 'subscribe', 'hub.verify_token': VERIFY,
                                       'hub.challenge': '1158201444'})
    assert ok.status_code == 200 and ok.text == '1158201444'
    for params in ({'hub.mode': 'subscribe', 'hub.verify_token': 'wrong', 'hub.challenge': '1'},
                   {'hub.mode': 'unsubscribe', 'hub.verify_token': VERIFY, 'hub.challenge': '1'},
                   {'hub.mode': 'subscribe', 'hub.verify_token': VERIFY},
                   {}):
        assert (await client.get(URL, params=params)).status_code == 403


async def test_nothing_is_accepted_until_it_is_configured(env, monkeypatch):
    client, _ = env
    monkeypatch.setattr(settings, 'wa_cloud_app_secret', '')
    monkeypatch.setattr(settings, 'wa_cloud_verify_token', '')
    assert (await client.get(URL, params={'hub.mode': 'subscribe', 'hub.verify_token': '',
                                          'hub.challenge': '1'})).status_code == 503
    assert (await post(client, delivery(messages=[text()]), {})).status_code == 503


async def test_a_delivery_without_a_valid_signature_is_refused(env, cloud):
    client, factory = env
    body = delivery(messages=[text()])
    assert (await post(client, body, {})).status_code == 403
    assert (await post(client, body, sign(body, 'another-secret'))).status_code == 403
    assert (await post(client, body, {'X-Hub-Signature-256': 'sha256=zz'})).status_code == 403
    tampered = sign(body)
    assert (await post(client, body + b' ', tampered)).status_code == 403
    async with factory() as s:
        assert (await s.scalars(select(ChatMessage))).all() == []


async def test_a_signed_message_becomes_a_conversation_and_a_replay_changes_nothing(env, cloud):
    client, factory = env
    body = delivery(messages=[text()])
    first = await post(client, body)
    assert first.status_code == 200 and first.json() == {'received': 1}
    assert (await post(client, body)).status_code == 200                    # Meta delivers it again
    async with factory() as s:
        rows = (await s.scalars(select(ChatMessage))).all()
        assert len(rows) == 1
        assert (rows[0].direction, rows[0].body, rows[0].external_id) == (
            'in', 'Hola, quisiera una cita', 'wamid.AAA')
    thread = await client.get(f'/api/whatsapp/conversations/{rows[0].conversation_id}',
                              headers={'Authorization': 'Bearer sup'})
    assert thread.json()['cloud'] == cloud_api.ready()
    assert thread.json()['cloud']['send_via'] == 'cloud'
    listed = (await client.get('/api/crm/conversations', headers={'Authorization': 'Bearer sup'})).json()
    assert listed['items'] == []
    item = (await client.get(f'/api/crm/conversations/{rows[0].conversation_id}',
                             headers={'Authorization': 'Bearer sup'})).json()
    assert (item['phone'], item['name'], item['unread']) == ('+51987654321', 'Rosa Quispe', 1)
    assert item['last']['body'] == 'Hola, quisiera una cita' and item['waiting'] is True


async def test_invalid_media_references_and_empty_location_have_clear_fallbacks(env, cloud):
    client, factory = env
    messages = [
        {'from': '51987654321', 'id': 'wamid.IMG', 'timestamp': '1800000001', 'type': 'image',
         'image': {'id': 'm1', 'caption': 'mi receta'}},
        {'from': '51987654321', 'id': 'wamid.AUD', 'timestamp': '1800000002', 'type': 'audio',
         'audio': {'id': 'm2'}},
        {'from': '51987654321', 'id': 'wamid.BTN', 'timestamp': '1800000003', 'type': 'button',
         'button': {'text': 'Sí, confirmo'}},
        {'from': '51987654321', 'id': 'wamid.LOC', 'timestamp': '1800000004', 'type': 'location',
         'location': {}},
    ]
    assert (await post(client, delivery(messages=messages))).json() == {'received': 4}
    async with factory() as s:
        bodies = {m.external_id: m.body for m in (await s.scalars(select(ChatMessage))).all()}
    assert bodies['wamid.IMG'] == 'Imagen sin archivo disponible. Solicita que lo reenvíen.\nmi receta'
    assert bodies['wamid.AUD'] == 'Audio sin archivo disponible. Solicita que lo reenvíen.'
    assert bodies['wamid.BTN'] == 'Sí, confirmo'
    assert bodies['wamid.LOC'].startswith('Ubicación compartida')


async def test_delivery_statuses_are_recorded_even_before_the_message_is_known(env, cloud):
    client, factory = env
    statuses = [{'id': 'wamid.OUT', 'status': 'sent', 'timestamp': '1800000010', 'recipient_id': '51987654321'},
                {'id': 'wamid.OUT', 'status': 'read', 'timestamp': '1800000020', 'recipient_id': '51987654321'},
                {'id': 'wamid.OUT', 'status': 'failed', 'timestamp': '1800000030', 'recipient_id': '51987654321',
                 'errors': [{'code': 131047}]}]
    assert (await post(client, delivery(statuses=statuses))).json() == {'received': 2}   # failed is only logged
    async with factory() as s:
        receipt = await s.get(MirrorReceipt, 'wamid.OUT')
        assert receipt.sent_at is not None and receipt.read_at is not None and receipt.delivered_at is None
        assert receipt.read_clock == 'provider'


async def test_other_numbers_other_objects_and_garbage_are_ignored_without_failing(env, cloud):
    client, factory = env
    assert (await post(client, delivery(messages=[text()], number='555'))).json() == {'received': 0}
    instagram = json.dumps({'object': 'instagram', 'entry': []}).encode()
    assert (await post(client, instagram)).status_code == 200
    assert (await post(client, b'not json')).status_code == 400
    bad = delivery(messages=[{'from': 'abc', 'id': 'wamid.BAD', 'timestamp': '1', 'type': 'text',
                              'text': {'body': 'x'}}])
    assert (await post(client, bad)).json() == {'received': 0}       # an invalid phone skips the item only
    big = b'{' + b' ' * 1_100_000 + b'}'
    assert (await post(client, big)).status_code == 413
    async with factory() as s:
        assert (await s.scalars(select(ChatMessage))).all() == []


async def test_personal_chat_and_cloud_chat_with_same_recipient_are_separate(env, cloud):
    from livepulse.modules.whatsapp import service

    client, factory = env
    async with factory() as session, session.begin():
        old = await service.conversation_for(session, '+51987654321', 'Personal', sender_key='')
        old.unread = 48
        old_id = old.id
    await post(client, delivery(messages=[text()]))
    async with factory() as session, session.begin():
        current = await service.conversation_for(session, '+51987654321')
        outgoing = ChatMessage(conversation_id=current.id, author_kind='agent', author_id='sup',
                               direction='out', status='sent', body='Hola', external_id='wamid.OUT')
        session.add(outgoing)
    headers = {'Authorization': 'Bearer sup'}
    listed = (await client.get('/api/crm/conversations', headers=headers)).json()['items']
    assert [(c['name'], c['unread']) for c in listed] == [('Rosa Quispe', 1)]
    assert (await client.get(f'/api/crm/conversations/{old_id}', headers=headers)).status_code == 404
    changed = await client.patch(f"/api/crm/conversations/{listed[0]['id']}", headers=headers,
                                 json={'name': 'Contacto Medical'})
    assert changed.status_code == 200 and changed.json()['name'] == 'Contacto Medical'

async def test_a_new_client_shows_up_in_the_funnel_before_anyone_answers(env, cloud):
    from livepulse.modules.whatsapp import service

    client, factory = env
    async with factory() as session, session.begin():
        personal = await service.conversation_for(session, '+51911111111', 'Personal', sender_key='')
        session.add(ChatMessage(conversation_id=personal.id, direction='in', author_kind='contact',
                                body='chat del celular', status='received', external_id='qr-in'))
    await post(client, delivery(messages=[text()]))
    headers = {'Authorization': 'Bearer sup'}
    pipes = (await client.get('/api/crm/pipelines', headers=headers)).json()['items']
    board = (await client.get(f'/api/crm/pipelines/{pipes[0]["id"]}/board', headers=headers,
                              params={'channel': 'whatsapp'})).json()
    assert board['total'] == 1                      # the personal chat of the old connection stays out
    card, = board['stages'][0]['cards']
    assert (card['name'], card['last']['body']) == ('Rosa Quispe', 'Hola, quisiera una cita')


async def test_receipt_from_current_line_recovers_only_confirmed_legacy_message(env, cloud):
    from livepulse.modules.whatsapp import service

    client, factory = env
    async with factory() as session, session.begin():
        old = await service.conversation_for(session, '+51987654321', 'Personal', sender_key='')
        for external_id in ('qr-history', 'wamid.MEDICAL'):
            session.add(ChatMessage(conversation_id=old.id, direction='out', author_kind='agent',
                                    body=external_id, status='sent', external_id=external_id))
        old_id = old.id
    status = {'id': 'wamid.MEDICAL', 'status': 'delivered', 'timestamp': '1800000010',
              'recipient_id': '51987654321'}
    assert (await post(client, delivery(statuses=[status]))).status_code == 200
    async with factory() as session:
        old_ids = await session.scalars(select(ChatMessage.external_id).where(
            ChatMessage.conversation_id == old_id))
        assert old_ids.all() == ['qr-history']
        medical = await service.conversation_for(session, '+51987654321')
        assert medical.id != old_id and medical.contact_name is None and medical.unread == 0
        moved = await session.scalar(select(ChatMessage).where(ChatMessage.conversation_id == medical.id))
        assert moved.external_id == 'wamid.MEDICAL' and moved.status == 'delivered'


async def test_a_message_for_another_number_leaves_a_warning_and_a_normal_one_does_not(env, cloud, caplog):
    client, _ = env
    with caplog.at_level('INFO', logger='livepulse'):
        assert (await post(client, delivery(messages=[text()], number='555'))).json() == {'received': 0}
        warned = [r for r in caplog.records if r.levelname == 'WARNING']
        assert len(warned) == 1 and 'other_number=1' in warned[0].getMessage()
        assert '555' not in warned[0].getMessage() and '51987654321' not in warned[0].getMessage()
        caplog.clear()
        assert (await post(client, delivery(messages=[text('wamid.BBB')]))).json() == {'received': 1}
        assert [r.levelname for r in caplog.records if 'delivery' in r.getMessage()] == ['INFO']


async def test_a_message_with_no_phone_and_no_user_id_is_not_stored_and_says_which_fields_came(env, cloud, caplog):
    client, _ = env
    odd = {'id': 'wamid.CCC', 'timestamp': '1800000000', 'type': 'text', 'text': {'body': 'Hola'},
           'from_something_new': 'XX-secret-value'}
    with caplog.at_level('WARNING', logger='livepulse'):
        assert (await post(client, delivery(messages=[odd]))).json() == {'received': 0}
    lines = [r.getMessage() for r in caplog.records]
    assert any('without phone' in line and 'from_something_new' in line for line in lines)
    assert not any('XX-secret-value' in line or 'Hola' in line for line in lines)


async def test_cloud_photo_download_retries_caches_and_checks_line(env, cloud, monkeypatch):
    client, factory = env
    monkeypatch.setattr(settings, 'wa_cloud_token', 'test-only')
    photo = {'from': '51987654321', 'id': 'wamid.photo', 'timestamp': '1800000001',
             'type': 'image', 'image': {'id': '123456', 'caption': 'Hola'}}
    for _ in range(2):
        assert (await post(client, delivery(messages=[photo]))).status_code == 200
    async with factory() as s:
        message = (await s.scalars(select(ChatMessage))).one()
        assert message.media_kind == 'image' and message.body == 'Hola'
        path = f'/api/whatsapp/messages/{message.id}/media'
        thread = f'/api/whatsapp/conversations/{message.conversation_id}'
    headers = {'Authorization': 'Bearer sup'}
    item = (await client.get(thread, headers=headers)).json()['messages'][0]
    assert item['media']['kind'] == 'image' and not item['media_unavailable']
    requests = []
    data = b'\xff\xd8\xff\xe0test\xff\xd9'

    def respond(request):
        assert request.headers['authorization'] == 'Bearer test-only'
        requests.append(request.url.host)
        if request.url.host == 'graph.facebook.com':
            assert request.url.path.endswith('/123456') and request.url.params['phone_number_id'] == NUMBER
            return httpx.Response(200, json={'url': 'https://lookaside.fbsbx.com/photo'})
        assert request.url.host == 'lookaside.fbsbx.com'
        if len(requests) == 2:
            return httpx.Response(403)
        return httpx.Response(200, content=data, headers={'content-type': 'image/jpeg'})

    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: original(transport=httpx.MockTransport(respond), **kw))
    assert (await client.get(path, headers=headers)).status_code == 503
    for _ in range(2):
        result = await client.get(path, headers=headers)
        assert result.content == data and result.headers['content-type'] == 'image/jpeg'
    assert len(requests) == 4
    monkeypatch.setattr(settings, 'wa_cloud_phone_number_id', '9999')
    assert (await client.get(path, headers=headers)).status_code == 404


async def test_cloud_image_rejects_untrusted_link_and_oversize(cloud, monkeypatch):
    monkeypatch.setattr(settings, 'wa_cloud_token', 'test-only')
    original = httpx.AsyncClient

    def respond(request):
        if request.url.host == 'graph.facebook.com':
            host = 'lookaside.fbsbx.com.invalid' if request.url.path.endswith('/1') else 'lookaside.fbsbx.com'
            return httpx.Response(200, json={'url': f'https://{host}/file'})
        assert request.url.host == 'lookaside.fbsbx.com'
        return httpx.Response(200, content=b'12345', headers={'content-type': 'image/jpeg'})

    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: original(transport=httpx.MockTransport(respond), **kw))
    assert await cloud_api.download_media('1', 10, {'image/jpeg'}) is None
    assert await cloud_api.download_media('2', 4, {'image/jpeg'}) is None


async def test_cloud_files_reach_the_thread_and_download_with_their_own_rules(env, cloud, monkeypatch):
    client, _ = env
    files = [('audio', 'voice', 'audio/ogg'), ('audio', 'audio', 'audio/aac'),
             ('video', 'video', 'video/mp4'), ('sticker', 'sticker', 'image/webp'),
             ('document', 'document', 'application/pdf')]
    messages = [{'from': '51987654321', 'id': f'wamid.{i}', 'timestamp': str(1800000000 + i),
                 'type': kind, kind: {'id': str(i + 100), 'voice': display == 'voice',
                                     'filename': 'cita.pdf'}} for i, (kind, display, _) in enumerate(files)]
    assert (await post(client, delivery(messages=messages))).json()['received'] == len(files)
    headers = {'Authorization': 'Bearer sup'}
    url = '/api/whatsapp/conversations'
    async with env[1]() as session:
        cid = await session.scalar(select(ChatMessage.conversation_id))
    thread = (await client.get(f'{url}/{cid}', headers=headers)).json()['messages']

    async def fetch(ref, limit, allowed):
        mime = files[int(ref) - 100][2]
        assert cloud_api.accepts_media(allowed, mime)
        return mime, b'file'

    monkeypatch.setattr(cloud_api, 'download_media', fetch)
    assert [m['media']['kind'] for m in thread] == [x[1] for x in files]
    for msg in thread:
        path = f"/api/whatsapp/messages/{msg['id']}"
        assert (await client.get(path + '/image', headers=headers)).status_code == 404
        for _ in range(2):
            result = await client.get(path + '/media', headers=headers)
            assert result.content == b'file'
        if msg['media']['kind'] == 'document':
            assert msg['media']['name'] == 'cita.pdf'
            assert result.headers['content-disposition'].startswith('attachment')


def test_cloud_content_instead_of_phone_placeholders():
    assert 'Lima' in text_of({'type': 'location', 'location': {'name': 'Lima', 'latitude': -12, 'longitude': -77}})
    assert '123' in text_of({'type': 'contacts', 'contacts': [{'phones': [{'phone': '123'}]}]})
    assert '👍' in text_of({'type': 'reaction', 'reaction': {'emoji': '👍'}})
    assert 'Retiró' in text_of({'type': 'reaction', 'reaction': {'emoji': ''}})
    assert 'Producto' in text_of({'type': 'order', 'order': {'product_items': [{'quantity': 2}]}})
    assert '131051' in text_of({'type': 'unsupported', 'errors': [{'code': 131051}]})
    assert 'future_type' in text_of({'type': 'future_type'})
    flow = text_of({'type': 'interactive', 'interactive': {'nfm_reply': {
        'response_json': '{"sede":"Ate","flow_token":"private"}'}}})
    assert 'Ate' in flow and 'private' not in flow


async def test_cloud_reaction_references_original_and_legacy_placeholder_needs_no_phone(env, cloud):
    client, factory = env
    messages = [text(body='Hola'), {'type': 'reaction', 'from': '51987654321', 'id': 'wamid.react',
                                    'timestamp': '1800000001', 'reaction': {'message_id': 'wamid.AAA', 'emoji': '👍'}},
                text('wamid.old', '[Mensaje no textual: consultar en el teléfono]', 1800000002)]
    assert (await post(client, delivery(messages=messages))).json()['received'] == 3
    async with factory() as session:
        cid = await session.scalar(select(ChatMessage.conversation_id))
    result = await client.get(f'/api/whatsapp/conversations/{cid}', headers={'Authorization': 'Bearer sup'})
    _, reaction, old = result.json()['messages']
    assert reaction['quoted_body'] == 'Hola' and '👍' in reaction['body']
    assert 'reenvíen' in old['body'] and 'teléfono' not in old['body']
