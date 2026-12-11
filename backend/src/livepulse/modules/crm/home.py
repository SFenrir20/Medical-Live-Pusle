"""The summary behind the home screen: how many conversations a person has, how warm they are and who
stopped answering, so each one knows what to follow up today.

Two views of the same numbers, decided by what the role may see (never by a flag from the browser):
  * work roles (contact-centre agents and advisors) see their own conversations;
  * roles that review everything (`wa:read_all`: supervisor, admin, manager, marketing head) see the
    whole team, with the load of each advisor.

Temperature is read from the last message the contact wrote, nothing is stored:
  caliente  wrote in the last 3 days;   tibio  between 3 and 14 days;
  frío      14 days or more without writing (or never answered us and it has been 14 days).
Conversations that are archived or discarded do not count."""
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends
from sqlalchemy import and_, case, func, select

from ...shared.db import get_session
from ..chat.models import ChatConversation
from ..chat.service import aware, utcnow
from ..social_live.leads import names_of
from ..social_live.models import PhoneRegistry
from ..whatsapp import service as wa
from .api import (
    build_items,
    in_scope,
    last_direction,
    owner_expr,
    perms,
    reader,
    visible_conversations,
)

router = APIRouter(prefix='/api/crm', tags=['crm'])

HOT_DAYS = 3
COLD_DAYS = 14
LIMA = timezone(timedelta(hours=-5))
FOLLOW_UP_LIMIT = 8
TEAM_LIMIT = 6


async def count(session, query, *where) -> int:
    return await session.scalar(select(func.count()).select_from(query.where(*where).subquery())) or 0


def day_start(now: datetime) -> datetime:
    local = now.astimezone(LIMA)
    return local.replace(hour=0, minute=0, second=0, microsecond=0)


@router.get('/home')
async def home(who=Depends(reader), session=Depends(get_session)):
    me = who['user_id']
    team = 'wa:read_all' in perms(who)
    now = utcnow()
    everything = visible_conversations(who, include_incoming=True)
    focus = in_scope(everything, 'all' if team else 'mine', me)

    stage = func.coalesce(PhoneRegistry.status, ChatConversation.stage)
    open_ = stage != 'discarded'
    silent_since = func.coalesce(ChatConversation.last_inbound_at, ChatConversation.created_at)
    hot = and_(ChatConversation.last_inbound_at.is_not(None),
               ChatConversation.last_inbound_at >= now - timedelta(days=HOT_DAYS))
    cold = silent_since <= now - timedelta(days=COLD_DAYS)

    n_hot = await count(session, focus, open_, hot)
    n_cold = await count(session, focus, open_, cold)
    n_open = await count(session, focus, open_)
    today = day_start(now)
    totals = {
        'conversations': await count(session, focus),
        'unread': await count(session, focus, ChatConversation.unread > 0),
        'waiting': await count(session, focus, last_direction() == 'in'),
        'unassigned': await count(session, in_scope(everything, 'unassigned', me)),
        'appointments_today': await count(session, focus, ChatConversation.appointment_at >= today,
                                          ChatConversation.appointment_at < today + timedelta(days=1)),
        'appointments_week': await count(session, focus, ChatConversation.appointment_at >= today,
                                         ChatConversation.appointment_at < today + timedelta(days=7)),
    }
    temperature = {'hot': n_hot, 'cold': n_cold, 'warm': max(n_open - n_hot - n_cold, 0)}

    by_channel = dict((await session.execute(focus.with_only_columns(
        ChatConversation.channel_id, func.count(), maintain_column_froms=True).group_by(
        ChatConversation.channel_id))).all())
    channels = {'whatsapp': by_channel.pop(wa.CHANNEL, 0), **by_channel}

    rows = (await session.execute(focus.where(open_, cold).order_by(
        ChatConversation.last_inbound_at.desc().nullslast(), ChatConversation.id.desc())
        .limit(FOLLOW_UP_LIMIT))).all()
    items = await build_items(session, rows, who)
    for item, (conversation, _) in zip(items, rows, strict=True):
        since = aware(conversation.last_inbound_at or conversation.created_at)
        item['silent_days'] = max((now - since).days, COLD_DAYS)
        item['never_answered'] = conversation.last_inbound_at is None

    people = []
    if team:
        owner = owner_expr()
        waiting = case((last_direction() == 'in', 1), else_=0)
        grouped = (await session.execute(focus.where(owner.is_not(None)).with_only_columns(
            owner, func.count(), func.sum(waiting), func.sum(case((and_(open_, cold), 1), else_=0)),
            maintain_column_froms=True).group_by(owner))).all()
        names = await names_of(session, {row[0] for row in grouped})
        people = sorted(({'advisor_id': advisor, 'name': names.get(advisor) or 'Sin nombre',
                          'conversations': total, 'waiting': int(waiting_n or 0), 'cold': int(cold_n or 0)}
                         for advisor, total, waiting_n, cold_n in grouped),
                        key=lambda p: (-p['waiting'], -p['conversations']))[:TEAM_LIMIT]

    return {'view': 'team' if team else 'personal', 'totals': totals, 'temperature': temperature,
            'channels': channels, 'thresholds': {'hot_days': HOT_DAYS, 'cold_days': COLD_DAYS},
            'follow_up': {'total': n_cold, 'items': items}, 'people': people,
            'can_assign': 'contacts:assign_any' in perms(who),
            'can_broadcast': 'automation:read' in perms(who)}
