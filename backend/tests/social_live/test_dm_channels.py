"""Messenger and Instagram direct messages: signed delivery to the same webhook, conversations
identified by the person's platform id (no phone), shared inbox/CRM/funnels, read-only for now."""
import hashlib
import hmac
import json
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from livepulse.modules.chat.models import ChatConversation, ChatMessage
from livepulse.modules.whatsapp import gateway, service
from livepulse.shared import auth as clerk
from livepulse.shared.config import settings

URL = '/api/whatsapp-cloud/webhook'
SECRET = 'app-secret-123'
CRM, WA = '/api/crm', '/api/whatsapp'
PERSON, PAGE = '6012345678901234', '1098765432101234'


@pytest.fixture
def meta(monkeypatch):
    monkeypatch.setattr(settings, 'wa_cloud_app_secret', SECRET)
    monkeypatch.setattr(settings, 'wa_cloud_verify_token', 'x')
    monkeypatch.setattr(clerk, 'clerk_configured', lambda: True)
    roles = {'ana': 'agente_ventas', 'sup': 'supervisor'}

    def verify(token):
        if token not in roles:
            raise HTTPException(401)
        return {'id': token, 'role': roles[token]}

    monkeypatch.setattr(clerk, 'verify_token', verify)


def auth(user):
    return {'Authorization': f'Bearer {user}'}


def delivery(obj, messaging):
    body = json.dumps({'object': obj, 'entry': [{'id': PAGE, 'time': 1, 'messaging': messaging}]}).encode()
    digest = hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    return body, {'X-Hub-Signature-256': f'sha256={digest}', 'Content-Type': 'application/json'}


def inbound(text='Hola, ¿tienen citas?', mid='m_AAA', ts=1_800_000_000_000, **message):
    return {'sender': {'id': PERSON}, 'recipient': {'id': PAGE}, 'timestamp': ts,
            'message': {'mid': mid, **({'text': text} if text else {}), **message}}


async def send(client, obj, *messaging):
    body, headers = delivery(obj, list(messaging))
    return await client.post(URL, content=body, headers=headers)


async def listed(client, user='sup'):
    return (await client.get(f'{CRM}/conversations', headers=auth(user))).json()['items']


async def test_a_messenger_message_becomes_a_conversation_without_a_phone(env, meta):
    client, factory = env
    first = await send(client, 'page', inbound())
    assert first.status_code == 200 and first.json() == {'received': 1}
    assert (await send(client, 'page', inbound())).json() == {'received': 0}          # Meta delivers it again
    (item,) = await listed(client)
    assert (item['channel'], item['phone'], item['contact_ref'], item['unread']) == (
        'messenger', None, PERSON, 1)
    assert item['last']['body'] == 'Hola, ¿tienen citas?' and item['waiting'] is True
    thread = (await client.get(f'{WA}/conversations/{item["id"]}', headers=auth('sup'))).json()
    assert [m['body'] for m in thread['messages']] == ['Hola, ¿tienen citas?']
    async with factory() as s:
        assert len((await s.scalars(select(ChatMessage))).all()) == 1


async def test_instagram_is_a_separate_channel_and_page_echoes_join_the_same_conversation(env, meta):
    client, factory = env
    await send(client, 'instagram', inbound(mid='ig_1'))
    echo = {'sender': {'id': PAGE}, 'recipient': {'id': PERSON}, 'timestamp': 1_800_000_060_000,
            'message': {'mid': 'ig_2', 'text': 'Claro, ¿qué día?', 'is_echo': True}}
    await send(client, 'instagram', echo)
    await send(client, 'page', inbound(mid='m_9', text='Mismo id en otra plataforma'))
    items = {i['channel']: i for i in await listed(client)}
    assert set(items) == {'instagram', 'messenger'}                      # same id, two platforms, two chats
    thread = (await client.get(f'{WA}/conversations/{items["instagram"]["id"]}', headers=auth('sup'))).json()
    assert [(m['direction'], m['body']) for m in thread['messages']] == [
        ('in', 'Hola, ¿tienen citas?'), ('out', 'Claro, ¿qué día?')]
    assert items['instagram']['waiting'] is False


async def test_attachments_and_noise(env, meta):
    client, factory = env
    photo = inbound(text='', mid='m_img', attachments=[{'type': 'image', 'payload': {'url': 'https://x/y.jpg'}}])
    reaction = {'sender': {'id': PERSON}, 'recipient': {'id': PAGE}, 'timestamp': 1,
                'reaction': {'mid': 'm_img', 'action': 'react'}}
    read = {'sender': {'id': PERSON}, 'recipient': {'id': PAGE}, 'timestamp': 1, 'read': {'watermark': 1}}
    bad = inbound(mid='m_bad')
    bad['sender'] = {'id': 'has spaces!'}
    assert (await send(client, 'page', photo, reaction, read, bad)).json() == {'received': 1}
    async with factory() as s:
        (message,) = (await s.scalars(select(ChatMessage))).all()
    assert message.body == '[Imagen: consultar en el teléfono]'


async def test_an_unsigned_delivery_is_refused(env, meta):
    client, factory = env
    body, _ = delivery('page', [inbound()])
    assert (await client.post(URL, content=body, headers={'X-Hub-Signature-256': 'sha256=00'})).status_code == 403
    async with factory() as s:
        assert (await s.scalars(select(ChatConversation))).all() == []


async def test_the_team_can_take_stage_and_note_them_but_not_answer_yet(env, meta):
    client, _ = env
    await send(client, 'page', inbound())
    (item,) = await listed(client, 'ana')                                  # free: every agent sees it
    conversation = item['id']
    assert (await client.post(f'{WA}/conversations/{conversation}/claim', headers=auth('ana'))).status_code == 200
    patched = await client.patch(f'{CRM}/conversations/{conversation}', headers=auth('ana'),
                                 json={'stage': 'contacted', 'tags': ['Instagram']})
    assert patched.status_code == 200 and patched.json()['stage'] == 'contacted'
    assert (await client.post(f'{CRM}/conversations/{conversation}/notes', headers=auth('ana'),
                              json={'body': 'Pregunta por precios'})).status_code == 201
    blocked = await client.post(f'{WA}/conversations/{conversation}/messages', headers=auth('ana'),
                                json={'request_id': str(uuid4()), 'text': 'hola'})
    assert blocked.status_code == 409 and 'no está configurado' in blocked.json()['detail']
    assert (await client.post(f'{CRM}/conversations/{conversation}/scheduled', headers=auth('ana'),
                              json={'text': 'hola', 'send_at': '2099-01-01T10:00:00-05:00'})).status_code == 409
    assert (await client.put(f'{CRM}/conversations/{conversation}/consent', headers=auth('ana'),
                             json={'status': 'granted'})).status_code == 409
    detail = (await client.get(f'{CRM}/conversations/{conversation}', headers=auth('ana'))).json()
    assert detail['consent'] == 'unknown' and detail['channel'] == 'messenger'


async def test_they_appear_in_the_funnel_board_but_not_in_the_phone_contacts_table(env, meta):
    client, _ = env
    await send(client, 'instagram', inbound())
    pipes = (await client.get(f'{CRM}/pipelines', headers=auth('sup'))).json()['items']
    board = (await client.get(f'{CRM}/pipelines/{pipes[0]["id"]}/board', headers=auth('sup'))).json()
    assert board['total'] == 1 and board['stages'][0]['cards'][0]['channel'] == 'instagram'
    contacts = (await client.get(f'{CRM}/contacts', headers=auth('sup'))).json()
    assert contacts['items'] == []


async def test_the_whatsapp_media_recovery_ignores_them(env, meta, monkeypatch):
    client, factory = env
    await send(client, 'page', inbound(text='', mid='m_img', attachments=[{'type': 'audio'}]))

    async def boom(*args, **kwargs):
        raise AssertionError('the WhatsApp connector must not be asked about a Messenger message')

    monkeypatch.setattr(gateway, 'call', boom)
    assert await service.adopt_old_media(factory) == 0


async def test_messenger_inbound_visible_in_cloud_board_before_reply(env, meta, monkeypatch):
    client, _ = env
    monkeypatch.setattr(settings, 'wa_send_via', 'cloud')
    await send(client, 'page', inbound('Hola'))
    pipes = (await client.get(f'{CRM}/pipelines', headers=auth('sup'))).json()['items']
    path = f'{CRM}/pipelines/{pipes[0]["id"]}'
    for params in ({}, {'messenger_only': True}):
        board = (await client.get(f'{path}/board', headers=auth('sup'), params=params)).json()
        assert board['total'] == 1
        stage = board['stages'][0]
        card, = stage['cards']
        assert card['channel'] == 'messenger' and card['last']['body'] == 'Hola'
        page = (await client.get(f'{path}/stages/{stage["id"]}/cards',
                                 headers=auth('sup'), params=params)).json()
        assert [c['id'] for c in page['cards']] == [card['id']]


async def test_tiktok_private_messages_and_channel_filter(env, meta, monkeypatch):
    import time

    client, _ = env
    monkeypatch.setattr(settings, 'wa_send_via', 'cloud')
    monkeypatch.setattr(settings, 'tiktok_messaging_app_secret', SECRET)
    monkeypatch.setattr(settings, 'tiktok_messaging_business_id', 'business-1')

    async def push(account, secret):
        content = {'conversation_id': 'opaque+/=', 'message_id': 'msg-1', 'from': 'cliente',
                   'timestamp': 1800000000000, 'type': 'text', 'text': {'body': 'Hola desde TikTok'}}
        raw = json.dumps({'event': 'im_receive_msg', 'user_openid': account,
                          'content': json.dumps(content)}).encode()
        stamp = str(int(time.time()))
        sig = hmac.new(secret.encode(), stamp.encode() + b'.' + raw, hashlib.sha256).hexdigest()
        return await client.post('/api/integrations/tiktok/messages/webhook', content=raw,
                                 headers={'TikTok-Signature': f't={stamp},s={sig}'})

    assert (await push('business-1', 'wrong')).status_code == 403
    assert (await push('another-business', SECRET)).json() == {'received': 0}
    assert (await push('business-1', SECRET)).json() == {'received': 1}
    assert (await push('business-1', SECRET)).json() == {'received': 0}
    await send(client, 'instagram', inbound('Hola desde Instagram'))
    await send(client, 'page', inbound('Hola desde Messenger'))
    pipes = (await client.get(f'{CRM}/pipelines', headers=auth('sup'))).json()['items']
    path = f'{CRM}/pipelines/{pipes[0]["id"]}'
    for channel, count in [('all', 3), ('whatsapp', 0), ('instagram', 1), ('messenger', 1), ('tiktok', 1)]:
        params = {'channel': channel}
        board = (await client.get(f'{path}/board', params=params, headers=auth('sup'))).json()
        stage = board['stages'][0]
        page = (await client.get(f'{path}/stages/{stage["id"]}/cards', params=params, headers=auth('sup'))).json()
        assert board['total'] == len(page['cards']) == count
        if count == 1:
            card, = stage['cards']
            assert card['channel'] == channel
            thread = (await client.get(f'{WA}/conversations/{card["id"]}', headers=auth('sup'))).json()
            assert thread['messages'][0]['body'] == card['last']['body']


async def test_the_contacts_list_and_counters_include_messenger_with_the_official_api(env, meta, monkeypatch):
    client, _ = env
    monkeypatch.setattr(settings, 'wa_send_via', 'cloud')
    assert (await send(client, 'page', inbound())).status_code == 200
    contacts = (await client.get(f'{CRM}/contacts', headers=auth('sup'))).json()['items']
    assert [(c['channel'], c['phone'], c['contact_ref']) for c in contacts] == [('messenger', None, PERSON)]
    summary = (await client.get(f'{CRM}/summary', headers=auth('sup'))).json()
    assert (summary['contacts'], summary['conversations']) == (1, 1)


async def test_the_channel_map_says_what_is_connected_and_what_is_missing(env, meta, monkeypatch):
    client, _ = env
    monkeypatch.setattr(settings, 'meta_messenger_page_id', PAGE)
    monkeypatch.setattr(settings, 'meta_messenger_token', 'tok')
    monkeypatch.setattr(settings, 'meta_instagram_token', '')
    assert (await send(client, 'page', inbound())).status_code == 200
    data = (await client.get('/api/automation/overview', headers=auth('sup'))).json()
    by_kind = {c['kind']: c for c in data['connections']}
    assert [c['kind'] for c in data['connections']] == ['whatsapp', 'messenger', 'instagram', 'tiktok']
    assert by_kind['messenger']['connected'] and by_kind['messenger']['conversations'] == 1
    assert by_kind['messenger']['last_message_at'] and by_kind['messenger']['missing'] is None
    assert not by_kind['instagram']['connected'] and 'INSTAGRAM' in by_kind['instagram']['missing']
    assert by_kind['tiktok']['can_reply'] is False


async def test_the_bell_works_with_the_official_api_whose_visibility_rules_query_messages(env, meta, monkeypatch):
    client, _ = env
    monkeypatch.setattr(settings, 'wa_send_via', 'cloud')
    base = (await client.get(f'{CRM}/notifications', headers=auth('sup'))).json()
    assert (await send(client, 'page', inbound())).status_code == 200
    res = await client.get(f'{CRM}/notifications', headers=auth('sup'), params={'after': base['last_id']})
    assert res.status_code == 200, res.text
    assert [(i['kind'], i['channel']) for i in res.json()['items']] == [('lead', 'messenger')]


# ---- files (photos, audio, documents) ------------------------------------------------------------

import httpx  # noqa: E402

from livepulse.modules.chat import dm_media  # noqa: E402

PHOTO = 'https://scontent.xx.fbcdn.net/v/t1.15752-9/foto.jpg?_nc_cat=1&oh=abc'


@pytest.fixture
def files(monkeypatch):
    calls = []
    state = {'ok': True}

    async def download(url, kind):
        calls.append((url, kind))
        return ('image/jpeg', b'\xff\xd8JPEGDATA') if state['ok'] else None

    monkeypatch.setattr(dm_media, 'download', download)
    return calls, state


def photo(url=PHOTO, kind='image'):
    return [{'type': kind, 'payload': {'url': url}}]


async def thread_of(client, user='sup'):
    (item,) = await listed(client, user)
    return item, (await client.get(f'{WA}/conversations/{item["id"]}', headers=auth(user))).json()['messages']


async def test_a_photo_sent_by_the_person_is_copied_and_shown_in_the_chat(env, meta, files):
    client, _ = env
    calls, _ = files
    assert (await send(client, 'page', inbound(text=None, attachments=photo()))).status_code == 200
    item, messages = await thread_of(client)
    (m,) = messages
    assert m['media']['kind'] == 'image' and m['body'] == '' and calls == [(PHOTO, 'image')]
    assert item['last']['kind'] == 'image'
    got = await client.get(f'{WA}/messages/{m["id"]}/media', headers=auth('sup'))
    assert got.status_code == 200 and got.content == b'\xff\xd8JPEGDATA'
    assert got.headers['content-type'] == 'image/jpeg' and got.headers['content-disposition'] == 'inline'
    assert len(calls) == 1                                  # served from the copy, Meta is not asked again


async def test_a_photo_the_page_sent_from_business_suite_is_shown_too(env, meta, files):
    client, _ = env
    echo = {'sender': {'id': PAGE}, 'recipient': {'id': PERSON}, 'timestamp': 1_800_000_000_000,
            'message': {'mid': 'm_ECHO', 'is_echo': True, 'attachments': photo()}}
    assert (await send(client, 'page', inbound(), echo)).status_code == 200
    _, messages = await thread_of(client)
    out = [m for m in messages if m['direction'] == 'out']
    assert len(out) == 1 and out[0]['media']['kind'] == 'image'


async def test_if_meta_does_not_answer_the_file_is_fetched_when_someone_opens_it(env, meta, files):
    client, _ = env
    calls, state = files
    state['ok'] = False
    assert (await send(client, 'page', inbound(text=None, attachments=photo()))).status_code == 200
    _, (m,) = await thread_of(client)
    path = f'{WA}/messages/{m["id"]}/media'
    assert (await client.get(path, headers=auth('sup'))).status_code == 503
    state['ok'] = True
    assert (await client.get(path, headers=auth('sup'))).content == b'\xff\xd8JPEGDATA'
    assert len(calls) == 3


async def test_links_that_are_not_meta_servers_are_never_followed(env, meta, files):
    client, _ = env
    calls, _ = files
    bad = inbound(text=None, attachments=photo('https://evil.example.com/x.jpg'))
    assert (await send(client, 'page', bad)).status_code == 200
    _, (m,) = await thread_of(client)
    assert m['media'] is None and 'consultar en el teléfono' in m['body'] and calls == []


async def test_the_downloader_checks_every_redirect_the_type_and_the_size(monkeypatch):
    routes = {
        'https://lookaside.fbsbx.com/ok': httpx.Response(302, headers={'location': 'https://scontent.xx.fbcdn.net/a.jpg'}),
        'https://scontent.xx.fbcdn.net/a.jpg': httpx.Response(200, content=b'img', headers={'content-type': 'image/jpeg'}),
        'https://lookaside.fbsbx.com/away': httpx.Response(302, headers={'location': 'http://169.254.169.254/latest'}),
        'https://lookaside.fbsbx.com/html': httpx.Response(200, content=b'<script>', headers={'content-type': 'text/html'}),
        'https://lookaside.fbsbx.com/big': httpx.Response(200, content=b'x' * (8 * 1024 * 1024 + 1),
                                                         headers={'content-type': 'image/png'}),
    }
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return routes[str(request.url)]

    real = httpx.AsyncClient
    monkeypatch.setattr(dm_media.httpx, 'AsyncClient',
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    assert await dm_media.download('https://lookaside.fbsbx.com/ok', 'image') == ('image/jpeg', b'img')
    assert await dm_media.download('https://lookaside.fbsbx.com/away', 'image') is None
    assert 'http://169.254.169.254/latest' not in seen
    assert await dm_media.download('https://lookaside.fbsbx.com/html', 'image') is None
    assert await dm_media.download('https://lookaside.fbsbx.com/big', 'image') is None


async def test_an_instagram_delivery_for_another_account_says_so_in_the_log(env, meta, monkeypatch, caplog):
    client, _ = env
    monkeypatch.setattr(settings, 'meta_instagram_account_id', '17840000000000001')
    with caplog.at_level('INFO', logger='livepulse'):
        assert (await send(client, 'instagram', inbound())).json() == {'received': 0}
    lines = [r.getMessage() for r in caplog.records if 'delivery' in r.getMessage()]
    assert lines == ['instagram delivery not stored (entries=1 other_account=1 messaging=0 changes=0 stored=0)']
    assert not any(PERSON in r.getMessage() or PAGE in r.getMessage() for r in caplog.records)


async def test_no_database_connection_is_held_while_a_file_downloads(env, meta, monkeypatch):
    """A slow download from Meta must not keep a connection: with a few photos open the pool ran
    out and sending messages stalled for everyone."""
    from livepulse.modules.chat.models import ChatAttachment
    from livepulse.modules.whatsapp import api as wa_api
    from livepulse.modules.whatsapp import cloud_api

    client, factory = env
    assert (await send(client, 'page', inbound(text=None, attachments=photo()))).status_code == 200
    async with factory() as session:
        holding = []

        async def slow(url, kind_or_limit, *_):
            holding.append(session.in_transaction())
            return ('image/jpeg', b'img')

        monkeypatch.setattr(dm_media, 'download', slow)
        monkeypatch.setattr(cloud_api, 'download_media', slow)
        attachment = await session.scalar(select(ChatAttachment))
        attachment.data, attachment.url = None, PHOTO
        assert await dm_media.fetch(session, attachment, 'image')
        message = await session.get(ChatMessage, attachment.message_id)
        message.media_kind = 'image'
        attachment.data, attachment.url = None, PHOTO
        await session.commit()
        await session.get(ChatMessage, message.id)          # a read is open again, as in the endpoint
        assert await wa_api.cloud_file(session, message, 'image') == (b'img', 'image/jpeg')
        assert holding == [False, False]
