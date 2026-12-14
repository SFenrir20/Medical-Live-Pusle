"""What is new for the bell in the top bar: leads (a person writing for the first time) and messages.

The browser asks "anything after message N?" every few seconds and rings for what comes back, so
nothing is stored and nothing is pushed: the cursor is the id of the last message it has seen.
  * everyone: leads, and messages of chats nobody has taken yet (for example replies to a broadcast,
    which are not leads because the first message was ours);
  * work roles (agents, advisors) also hear the messages of their own chats; roles that review
    everything do not hear chats another advisor already has, so they are not flooded."""
from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, or_, select
from sqlalchemy.orm import aliased

from ...shared.db import get_session
from ..chat.models import ChatConversation, ChatMessage
from ..whatsapp import service as wa
from .api import iso, message_preview, owner_expr, perms, reader, visible_conversations

router = APIRouter(prefix='/api/crm', tags=['crm'])

FIRST_LOOK = 10     # how many recent ones fill the bell the first time, without ringing
BATCH = 30


@router.get('/notifications')
async def notifications(after: int | None = Query(None, ge=0), who=Depends(reader),
                        session=Depends(get_session)):
    me = who['user_id']
    team = 'wa:read_all' in perms(who)
    owner = owner_expr()
    # The visibility rules hold subqueries on ChatMessage: joining the plain table here would make
    # them correlate to it and break (PostgreSQL only), so the new messages come from an alias.
    new = aliased(ChatMessage)
    query = visible_conversations(who, include_incoming=True).join(
        new, new.conversation_id == ChatConversation.id).where(new.direction == 'in')
    if not team:
        query = query.where(or_(owner == me, owner.is_(None)))
    if after is not None:
        query = query.where(new.id > after)
    rows = (await session.execute(query.with_only_columns(
        new, ChatConversation, owner, maintain_column_froms=True)
        .order_by(new.id.desc()).limit(FIRST_LOOK if after is None else BATCH))).all()

    # A lead is a conversation whose very first message (of any direction) is this one.
    first = dict((await session.execute(select(ChatMessage.conversation_id, func.min(ChatMessage.id)).where(
        ChatMessage.conversation_id.in_({m.conversation_id for m, _, _ in rows})).group_by(
        ChatMessage.conversation_id))).all()) if rows else {}
    items = []
    for message, conversation, advisor in reversed(rows):
        lead = first.get(message.conversation_id) == message.id
        if not lead and advisor not in (me, None):
            continue
        items.append({'id': message.id, 'kind': 'lead' if lead else 'message', 'free': advisor is None,
                      'conversation_id': conversation.id, 'channel': 'whatsapp' if conversation.channel_id == wa.CHANNEL
                      else conversation.channel_id,
                      'name': conversation.contact_name, 'phone': conversation.phone,
                      'avatar': conversation.avatar_url, 'last': message_preview(message),
                      'at': iso(message.created_at)})
    seen = max((m.id for m, _, _ in rows), default=after or 0)
    if after is None and not rows:
        seen = await session.scalar(select(func.coalesce(func.max(ChatMessage.id), 0))) or 0
    return {'last_id': seen, 'items': items, 'view': 'team' if team else 'personal'}
