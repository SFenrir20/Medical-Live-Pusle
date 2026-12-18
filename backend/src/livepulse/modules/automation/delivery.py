"""Per-recipient evidence of broadcast delivery, including campaigns sent before this report."""
from collections import Counter
from typing import Literal

from sqlalchemy import and_, case, func, select

from ..chat.models import ChatConversation, ChatMessage
from ..chat.service import aware
from ..whatsapp.models import MirrorReceipt
from .models import BroadcastRecipient

Filter = Literal['all', 'pending', 'accepted', 'sent', 'delivered', 'read', 'failed', 'skipped', 'unknown']
PAGE = 50


def _timeline(broadcast):
    # Test sends share the broadcast id. Only the worker uses this exact author.
    # Keep one attempt per phone even if a paused campaign later resumed.
    r, m, c, w = BroadcastRecipient, ChatMessage, ChatConversation, MirrorReceipt
    attempts = (select(
        c.phone, m.status, m.error, m.external_id, m.sent_at, m.delivered_at, m.read_at,
        func.row_number().over(partition_by=c.phone, order_by=m.id.desc()).label('position'),
    ).select_from(m).join(c, c.id == m.conversation_id).where(
        m.broadcast_id == broadcast.id, m.author_id == f'broadcast:{broadcast.id}',
        m.direction == 'out', c.channel_id == broadcast.channel_id,
    ).subquery())
    a = attempts.c
    # A webhook can arrive before the worker commits the batch. Its receipt is still valid.
    sent = func.coalesce(w.sent_at, a.sent_at)
    delivered = func.coalesce(w.delivered_at, a.delivered_at)
    read = func.coalesce(w.read_at, a.read_at)
    state = case(
        (r.status == 'pending', 'pending'),
        (r.status == 'skipped', 'skipped'),
        (read.is_not(None) | (a.status == 'read'), 'read'),
        (delivered.is_not(None) | (a.status == 'delivered'), 'delivered'),
        ((a.error == 'send_unknown') | (a.status == 'unknown'), 'unknown'),
        ((r.status == 'failed') | a.status.in_(('blocked', 'failed')), 'failed'),
        (sent.is_not(None), 'sent'),
        else_='accepted',
    )
    return (select(r.id, r.phone, r.name, r.status, state.label('delivery_status'),
                   func.coalesce(r.error, a.error).label('error'),
                   r.sent_at.label('processed_at'), sent.label('sent_at'),
                   delivered.label('delivered_at'), read.label('read_at'))
            .select_from(r)
            .outerjoin(attempts, and_(a.phone == r.phone, a.position == 1))
            .outerjoin(w, and_(w.external_id == a.external_id, w.phone == r.phone))
            .where(r.broadcast_id == broadcast.id).subquery())


async def report(session, broadcast, *, details: bool, state: Filter, offset: int):
    rows = _timeline(broadcast)
    fields = rows.c
    counts = Counter()
    states = Counter()
    grouped = select(fields.status, fields.delivery_status, func.count()).group_by(
        fields.status, fields.delivery_status)
    for status, actual, count in await session.execute(grouped):
        counts[status] += count
        states[actual] += count
    result = {'recipients_by_status': dict(counts), 'delivery_counts': dict(states)}
    if not details:
        return result

    total = sum(states.values()) if state == 'all' else states[state]
    offset = min(offset, max(0, total - 1)) // PAGE * PAGE
    query = select(rows)
    if state != 'all':
        query = query.where(fields.delivery_status == state)
    page = await session.execute(query.order_by(fields.id).offset(offset).limit(PAGE))
    recipients = []
    for row in page.mappings():
        item = dict(row)
        for key in ('processed_at', 'sent_at', 'delivered_at', 'read_at'):
            item[key] = aware(row[key]).isoformat() if row[key] else None
        recipients.append(item)
    result.update(recipients=recipients, recipient_page={
        'offset': offset, 'limit': PAGE, 'total': total, 'state': state})
    return result
