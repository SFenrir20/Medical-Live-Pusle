"""Branch funnels that follow LOLCLI: a patient who was attended moves to "Asistió" by itself.

How a chat is matched with a LOLCLI patient: the chat's mobile number against the patient's phones.
A number that belongs to more than one patient (a family phone) matches nobody: a card that waits
is better than a wrong one. Only a visit on or after the day the card entered the funnel counts, so
an old patient who writes again does not jump ahead.

The rule only moves forward and only once per card: if a person moves it back (or a supervisor
undoes it), it stays where they put it. Every move is written to crm_auto_log and can be undone.
Nothing is written to LOLCLI. Logs carry counts only, never phones or patient codes."""
import asyncio
import logging
import re
from collections import defaultdict
from datetime import timedelta

from sqlalchemy import func, select

from ..chat.models import ChatConversation
from ..chat.service import aware, plain, utcnow
from . import funnels, lolcli
from .autopipeline import LIMA
from .models import AutoLog, Pipeline, PipelineCard, PipelineEvent, PipelineStage

log = logging.getLogger(__name__)
SYSTEM = 'system:lolcli'
KIND = 'lolcli'
EVERY = timedelta(minutes=5)
WINDOW = timedelta(days=120)
ATTENDED_STAGE = 'asistio'


def mobiles(text: str | None) -> set[str]:
    """Peruvian mobile numbers (9 digits, starting with 9) written in a phone field."""
    found = set()
    for token in re.split(r'\D+', text or ''):
        if len(token) == 11 and token.startswith('51'):
            token = token[2:]
        elif len(token) == 13 and token.startswith('0051'):
            token = token[4:]
        if len(token) == 9 and token.startswith('9'):
            found.add(token)
    return found


def attended_by_mobile(rows: list[dict]) -> dict[str, list]:
    """Mobile -> the attended visits (local datetimes, oldest first) of its only patient."""
    owners, visits = defaultdict(set), defaultdict(list)
    for row in rows:
        for mobile in mobiles(row['phone']):
            owners[mobile].add(row['patient'])
        if row['attended']:
            visits[row['patient']].append(row['at'])
    return {mobile: sorted(visits[next(iter(patients))])
            for mobile, patients in owners.items() if len(patients) == 1}


async def sync(factory, rows: list[dict]) -> int:
    """Move the cards whose patient was attended. Returns how many moved."""
    attended = {mobile: at for mobile, at in attended_by_mobile(rows).items() if at}
    if not attended:
        return 0
    async with factory() as session:
        stages = (await session.execute(
            select(PipelineStage.pipeline_id, PipelineStage.id, PipelineStage.name, PipelineStage.position)
            .join(Pipeline, Pipeline.id == PipelineStage.pipeline_id)
            .where(Pipeline.site_id.is_not(None), Pipeline.archived.is_(False)))).all()
        target = {pid: (sid, position, name) for pid, sid, name, position in stages
                  if plain(name) == ATTENDED_STAGE}
        position_of = {sid: position for _, sid, _, position in stages}
        cards = (await session.execute(
            select(PipelineCard.id, PipelineCard.pipeline_id, PipelineCard.stage_id, ChatConversation.phone)
            .join(ChatConversation, ChatConversation.id == PipelineCard.conversation_id)
            .where(PipelineCard.pipeline_id.in_(list(target)), ChatConversation.phone.is_not(None),
                   ChatConversation.archived.is_(False)))).all() if target else []
    moved = 0
    for card_id, pipeline_id, stage_id, phone in cards:
        visits = next((attended[m] for m in mobiles(phone) if m in attended), None)
        to_id, to_position, to_name = target[pipeline_id]
        if not visits or position_of.get(stage_id, -1) >= to_position:
            continue
        async with factory() as session, session.begin():
            card = await session.get(PipelineCard, card_id, with_for_update=True)
            if card is None or card.stage_id != stage_id:
                continue                                       # someone moved it meanwhile
            conversation_id = card.conversation_id
            if await session.scalar(select(PipelineEvent.id).where(
                    PipelineEvent.pipeline_id == pipeline_id, PipelineEvent.conversation_id == conversation_id,
                    PipelineEvent.actor_id == SYSTEM).limit(1)):
                continue                                       # moved once already: a person decides now
            entered = await session.scalar(select(func.min(PipelineEvent.at)).where(
                PipelineEvent.pipeline_id == pipeline_id, PipelineEvent.conversation_id == conversation_id))
            since = (aware(entered or card.entered_at).astimezone(LIMA).date() - timedelta(days=1))
            visit = next((at for at in visits if at.date() >= since), None)
            if visit is None:
                continue
            card.stage_id, card.entered_at, card.updated_by = to_id, utcnow(), SYSTEM
            await funnels.record_move(session, pipeline_id, conversation_id, stage_id, to_id, SYSTEM)
            session.add(AutoLog(
                conversation_id=conversation_id, kind=KIND, created_at=utcnow(),
                summary=f'LOLCLI registra que asistió a su cita del {visit:%d/%m %H:%M}: pasa a «{to_name}».',
                before={'cards': [{'pipeline_id': pipeline_id, 'stage_id': stage_id, 'moved_to': to_id}]}))
            moved += 1
    return moved


async def undo(session, log_row: AutoLog, actor: str) -> None:
    """Put the card back in the stage it had, if it is still where the rule left it."""
    for item in (log_row.before or {}).get('cards', []):
        card = await session.scalar(select(PipelineCard).where(
            PipelineCard.pipeline_id == item['pipeline_id'],
            PipelineCard.conversation_id == log_row.conversation_id).with_for_update())
        if card is not None and card.stage_id == item['moved_to']:
            await funnels.record_move(session, card.pipeline_id, card.conversation_id, card.stage_id,
                                      item['stage_id'], actor)
            card.stage_id, card.entered_at, card.updated_by = item['stage_id'], utcnow(), actor
    log_row.undone_at, log_row.undone_by = utcnow(), actor


async def run(factory) -> int:
    """One pass: read LOLCLI (in a thread, it is a blocking driver) and move what is due."""
    if not lolcli.configured():
        return 0
    since = (utcnow().astimezone(LIMA) - WINDOW).replace(tzinfo=None)
    try:
        rows = await asyncio.to_thread(lolcli.recent_visits, since)
    except lolcli.LookupUnavailable:
        log.warning('LOLCLI not reachable; funnel sync skipped until the next pass')
        return 0
    moved = await sync(factory, rows)
    log.info('LOLCLI funnel sync: appointments=%d moved=%d', len(rows), moved)
    return moved
