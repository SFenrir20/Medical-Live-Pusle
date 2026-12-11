"""Replying on Messenger and Instagram: Meta's 24-hour window, one send per request id, what Meta
refuses, the echo of our own message, the person's name, and that the token never leaks."""
import hashlib
import hmac
import json
import time
from datetime import datetime, timezone
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import select

from livepulse.modules.chat import dm, meta_graph
from livepulse.modules.chat.models import ChatConversation, ChatMessage
from livepulse.shared import auth as clerk
from livepulse.shared.config import settings

URL = '/api/whatsapp-cloud/webhook'
SECRET, TOKEN = 'app-secret-123', 'EAAB-super-secret-token'
CRM, WA = '/api/crm', '/api/whatsapp'
PERSON, PAGE = '6012345678901234', '1098765432101234'
RECENT, OLD = 1_800_000_000_000, 1_700_000_000_000


@pytest.fixture
def meta(monkeypatch):
    monkeypatch.setattr(settings, 'wa_cloud_app_secret', SECRET)
    monkeypatch.setattr(settings, 'wa_cloud_verify_token', 'x')
    monkeypatch.setattr(settings, 'meta_messenger_page_id', PAGE)
    monkeypatch.setattr(settings, 'meta_messenger_token', TOKEN)
    monkeypatch.setattr(settings, 'meta_instagram_token', '')
    monkeypatch.setattr(clerk, 'clerk_configured', lambda: True)
    roles = {'ana': 'agente_ventas', 'bea': 'agente_ventas', 'sup': 'supervisor'}

    def verify(token):
        if token not in roles:
            raise HTTPException(401)
        return {'id': token, 'role': roles[token]}

    monkeypatch.setattr(clerk, 'verify_token', verify)


@pytest.fixture
def graph(monkeypatch):
    """A stand-in for Meta: records every send and answers as told."""
    class Fake:
        sent, answer, profile, picture, before_answer = [], None, None, None, None

    fake = Fake()
    fake.sent = []

    async def send_text(kind, recipient, text):
        fake.sent.append((kind, recipient, text))
        if fake.before_answer:
            await fake.before_answer(f'm_out_{len(fake.sent)}')
        if isinstance(fake.answer, Exception):
            raise fake.answer
        return f'm_out_{len(fake.sent)}'

    async def profile(kind, ref):
        return meta_graph.Profile(fake.profile, meta_graph.safe_picture(fake.picture))

    monkeypatch.setattr(meta_graph, 'send_text', send_text)
    monkeypatch.setattr(meta_graph, 'profile', profile)
    return fake


def auth(user):
    return {'Authorization': f'Bearer {user}'}


async def hear(client, text='Hola, ¿tienen citas?', mid='m_in_1', ts=RECENT, obj='page'):
    item = {'sender': {'id': PERSON}, 'recipient': {'id': PAGE}, 'timestamp': ts,
            'message': {'mid': mid, 'text': text}}
    body = json.dumps({'object': obj, 'entry': [{'id': PAGE, 'messaging': [item]}]}).encode()
    digest = hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    r = await client.post(URL, content=body, headers={'X-Hub-Signature-256': f'sha256={digest}',
                                                      'Content-Type': 'application/json'})
    assert r.status_code == 200, r.text
    (item,) = (await client.get(f'{CRM}/conversations', headers=auth('sup'))).json()['items']
    return item['id']


async def take(client, conversation, user='ana'):
    assert (await client.post(f'{WA}/conversations/{conversation}/claim', headers=auth(user))).status_code == 200


async def reply(client, conversation, text='Claro, ¿qué día le acomoda?', user='ana', request_id=None):
    return await client.post(f'{WA}/conversations/{conversation}/messages', headers=auth(user),
                             json={'request_id': request_id or str(uuid4()), 'text': text})


async def test_an_agent_answers_a_messenger_conversation(env, meta, graph):
    client, factory = env
    conversation = await hear(client, ts=int(time.time() * 1000) - 60_000)    # a minute ago
    await take(client, conversation)
    answer = await reply(client, conversation)
    assert answer.status_code == 202, answer.text
    assert answer.json()['status'] == 'sent' and answer.json()['body'] == 'Claro, ¿qué día le acomoda?'
    assert graph.sent == [('messenger', PERSON, 'Claro, ¿qué día le acomoda?')]
    async with factory() as s:
        message = (await s.scalars(select(ChatMessage).where(ChatMessage.direction == 'out'))).one()
        assert (message.author_kind, message.author_id, message.external_id) == ('agent', 'ana', 'm_out_1')
    thread = (await client.get(f'{WA}/conversations/{conversation}', headers=auth('ana'))).json()
    assert [m['direction'] for m in thread['messages']] == ['in', 'out']
    (item,) = (await client.get(f'{CRM}/conversations', headers=auth('ana'))).json()['items']
    assert item['waiting'] is False


async def test_a_retry_with_the_same_request_id_never_sends_twice(env, meta, graph):
    client, _ = env
    conversation = await hear(client)
    await take(client, conversation)
    request_id = str(uuid4())
    first = await reply(client, conversation, request_id=request_id)
    again = await reply(client, conversation, request_id=request_id)
    assert first.json()['id'] == again.json()['id'] and len(graph.sent) == 1
    other = await reply(client, conversation, text='otro texto', request_id=request_id)
    assert other.status_code == 409


async def test_who_may_answer_and_when(env, meta, graph):
    client, _ = env
    conversation = await hear(client)
    assert (await reply(client, conversation)).status_code == 409           # take it first
    await take(client, conversation)
    assert (await reply(client, conversation, user='bea')).status_code in (403, 409)   # another agent's
    assert (await reply(client, conversation, text='x' * 2001)).status_code == 422     # Messenger's limit
    assert graph.sent == []


async def test_after_24_hours_meta_does_not_allow_it_and_nothing_is_sent(env, meta, graph):
    client, _ = env
    conversation = await hear(client, ts=OLD)
    await take(client, conversation)
    blocked = await reply(client, conversation)
    assert blocked.status_code == 409 and '24 horas' in blocked.json()['detail']
    assert graph.sent == []


async def test_a_platform_without_credentials_stays_read_only(env, meta, graph):
    client, _ = env
    conversation = await hear(client, obj='instagram')                       # Instagram has no token here
    await take(client, conversation)
    blocked = await reply(client, conversation)
    assert blocked.status_code == 409 and 'Instagram no está configurado' in blocked.json()['detail']
    status = (await client.get(f'{WA}/status', headers=auth('ana'))).json()
    assert status['dm'] == {'messenger': True, 'instagram': False}


async def test_what_meta_refuses_is_recorded_with_a_reason(env, meta, graph):
    client, factory = env
    conversation = await hear(client)
    await take(client, conversation)
    graph.answer = meta_graph.GraphError('Meta no permite responder.', definitive=True, code=10)
    refused = await reply(client, conversation)
    assert refused.json()['status'] == 'blocked' and refused.json()['error'] == 'Meta no permite responder.'
    graph.answer = meta_graph.GraphError('No se pudo confirmar el envío con Meta.', definitive=False)
    unsure = await reply(client, conversation, text='otra vez')
    assert unsure.json()['status'] == 'unknown'
    async with factory() as s:
        assert len((await s.scalars(select(ChatMessage).where(ChatMessage.direction == 'out'))).all()) == 2


async def test_the_echo_of_our_own_message_never_duplicates_it(env, meta, graph):
    client, factory = env

    async def echo_first(mid):
        async with factory() as s, s.begin():
            await dm.ingest_dm(s, 'messenger', ref=PERSON, message_id=mid, text='Claro, ¿qué día le acomoda?',
                               at=datetime.now(timezone.utc), from_me=True)

    conversation = await hear(client)
    await take(client, conversation)
    graph.before_answer = echo_first                       # Meta's echo reaches us before its answer does
    answer = await reply(client, conversation)
    assert answer.status_code == 202 and answer.json()['status'] == 'sent'
    async with factory() as s:
        outgoing = (await s.scalars(select(ChatMessage).where(ChatMessage.direction == 'out'))).all()
    assert len(outgoing) == 1 and outgoing[0].author_id == 'ana' and outgoing[0].author_kind == 'agent'
    # and the echo arriving later through the webhook is recognised too
    item = {'sender': {'id': PAGE}, 'recipient': {'id': PERSON}, 'timestamp': RECENT + 1000,
            'message': {'mid': 'm_out_1', 'text': 'Claro', 'is_echo': True}}
    body = json.dumps({'object': 'page', 'entry': [{'id': PAGE, 'messaging': [item]}]}).encode()
    digest = hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    await client.post(URL, content=body, headers={'X-Hub-Signature-256': f'sha256={digest}'})
    async with factory() as s:
        assert len((await s.scalars(select(ChatMessage).where(ChatMessage.direction == 'out'))).all()) == 1


async def test_images_and_scheduled_messages_are_whatsapp_only(env, meta, graph):
    client, _ = env
    conversation = await hear(client)
    await take(client, conversation)
    photo = await client.post(f'{WA}/conversations/{conversation}/images', headers=auth('ana'),
                              data={'request_id': str(uuid4()), 'text': ''},
                              files={'file': ('a.png', b'\x89PNG\r\n\x1a\n' + b'0' * 40, 'image/png')})
    assert photo.status_code == 409
    later = await client.post(f'{CRM}/conversations/{conversation}/scheduled', headers=auth('ana'),
                              json={'text': 'hola', 'send_at': '2099-01-01T10:00:00-05:00'})
    assert later.status_code == 409


async def test_the_name_is_learned_on_the_first_message(env, meta, graph):
    client, factory = env
    graph.profile = 'Rosa Quispe'
    conversation = await hear(client)
    async with factory() as s:
        assert (await s.get(ChatConversation, conversation)).contact_name == 'Rosa Quispe'
    graph.profile = 'Otro Nombre'
    await hear(client, text='segundo', mid='m_in_2')                       # an existing name is kept
    async with factory() as s:
        assert (await s.get(ChatConversation, conversation)).contact_name == 'Rosa Quispe'


async def test_the_photo_is_kept_shown_and_only_from_meta_servers(env, meta, graph):
    client, factory = env
    graph.profile, graph.picture = 'Rosa Quispe', 'https://scontent.xx.fbcdn.net/v/t1/rosa.jpg?oh=1'
    conversation = await hear(client)
    item = (await client.get(f'{CRM}/conversations/{conversation}', headers=auth('sup'))).json()
    assert item['avatar'] == 'https://scontent.xx.fbcdn.net/v/t1/rosa.jpg?oh=1'
    for bad in ('http://scontent.xx.fbcdn.net/a.jpg', 'https://evil.example.com/a.jpg',
                'https://fbcdn.net.evil.com/a.jpg', 'javascript:alert(1)', 123, None):
        assert meta_graph.safe_picture(bad) is None


async def test_a_nameless_chat_is_read_again_when_meta_starts_sharing_the_profile(env, meta, graph):
    client, factory = env
    conversation = await hear(client)                      # Meta shares nothing yet
    async with factory() as s:
        row = await s.get(ChatConversation, conversation)
        assert (row.contact_name, row.avatar_url, row.avatar_at) == (None, None, None)
    graph.profile, graph.picture = 'Rosa Quispe', 'https://scontent.xx.fbcdn.net/v/t1/rosa.jpg'
    await hear(client, text='segundo', mid='m_in_2')
    async with factory() as s:
        row = await s.get(ChatConversation, conversation)
        assert (row.contact_name, row.avatar_url) == ('Rosa Quispe', 'https://scontent.xx.fbcdn.net/v/t1/rosa.jpg')
        assert row.avatar_at is not None


async def test_the_graph_request_and_its_errors_never_expose_the_token(monkeypatch):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(url=str(request.url), auth=request.headers.get('authorization'),
                    body=json.loads(request.content))
        mode = seen.get('mode')
        if mode == 'token':
            return httpx.Response(400, json={'error': {'message': f'Invalid OAuth {TOKEN}', 'code': 190}})
        if mode == 'window':
            return httpx.Response(400, json={'error': {'code': 10, 'error_subcode': 2018278}})
        if mode == 'down':
            return httpx.Response(503, text='bad gateway')
        return httpx.Response(200, json={'recipient_id': PERSON, 'message_id': 'm_ok'})

    real = httpx.AsyncClient
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(meta_graph.httpx, 'AsyncClient', lambda **kw: real(transport=transport, **kw))
    monkeypatch.setattr(settings, 'meta_messenger_page_id', PAGE)
    monkeypatch.setattr(settings, 'meta_messenger_token', TOKEN)

    assert await meta_graph.send_text('messenger', PERSON, 'hola') == 'm_ok'
    assert seen['url'] == f'https://graph.facebook.com/v25.0/{PAGE}/messages'
    assert seen['auth'] == f'Bearer {TOKEN}' and TOKEN not in seen['url']
    assert seen['body'] == {'recipient': {'id': PERSON}, 'messaging_type': 'RESPONSE', 'message': {'text': 'hola'}}
    for mode, definitive, words in (('token', True, 'token'), ('window', True, '24 horas'),
                                    ('down', False, 'No se pudo')):
        seen['mode'] = mode
        with pytest.raises(meta_graph.GraphError) as problem:
            await meta_graph.send_text('messenger', PERSON, 'hola')
        assert problem.value.definitive is definitive and words in problem.value.message
        assert TOKEN not in problem.value.message


async def test_a_refused_profile_is_logged_with_codes_only(monkeypatch, caplog):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith('/me'):
            return httpx.Response(200, json={'id': '999000111'})
        return httpx.Response(400, json={'error': {'message': f'Invalid OAuth {TOKEN}', 'code': 100,
                                                    'error_subcode': 33}})

    real = httpx.AsyncClient
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(meta_graph.httpx, 'AsyncClient', lambda **kw: real(transport=transport, **kw))
    monkeypatch.setattr(settings, 'meta_messenger_page_id', PAGE)
    monkeypatch.setattr(settings, 'meta_messenger_token', TOKEN)
    with caplog.at_level('WARNING', logger=meta_graph.log.name):
        assert await meta_graph.profile('messenger', PERSON) == meta_graph.Profile()
    assert 'status=400 code=100 subcode=33' in caplog.text and TOKEN not in caplog.text
    assert f'belongs to id=999000111 and the configured account is {PAGE} (status=200' in caplog.text

async def test_open_recovers_existing_profile_without_another_message(env, meta, graph):
    client, _ = env
    conversation = await hear(client)
    graph.profile = 'Perfil Recuperado'
    graph.picture = 'https://scontent.xx.fbcdn.net/avatar.jpg'
    item = (await client.get(f'{CRM}/conversations/{conversation}', headers=auth('sup'))).json()
    assert item['name'] == graph.profile and item['avatar'] == graph.picture


async def test_messenger_fallback_uses_matching_participant(meta, monkeypatch):
    picture = 'https://scontent.xx.fbcdn.net/avatar.jpg'

    def handler(request):
        assert request.headers['authorization'] == f'Bearer {TOKEN}'
        if request.url.path.endswith('/conversations'):
            assert request.url.params['user_id'] == PERSON
            return httpx.Response(200, json={'data': [{'participants': {'data': [
                {'id': PAGE, 'name': 'Page'}, {'id': PERSON, 'name': 'Person'}]}}]})
        if request.url.path.endswith('/picture'):
            return httpx.Response(200, json={'data': {'url': picture, 'is_silhouette': False}})
        return httpx.Response(400, json={'error': {'code': 100, 'error_subcode': 33}})

    real = httpx.AsyncClient
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(meta_graph.httpx, 'AsyncClient', lambda **kw: real(transport=transport, **kw))
    assert await meta_graph.profile('messenger', PERSON) == meta_graph.Profile('Person', picture)
