"""Where other modules listen to the chat core without the core knowing them."""
import logging
from collections.abc import Awaitable, Callable

log = logging.getLogger(__name__)
Handler = Callable[..., Awaitable[None]]
_INBOUND: list[Handler] = []


def register_inbound(handler: Handler) -> None:
    if handler not in _INBOUND:
        _INBOUND.append(handler)


async def run_inbound(session, conversation, message) -> None:
    """A failing handler must never lose the incoming message: it is logged and skipped."""
    for handler in list(_INBOUND):
        try:
            async with session.begin_nested():
                await handler(session, conversation, message)
        except Exception:
            log.exception('Inbound handler %s failed', getattr(handler, '__name__', handler))


_OUTBOUND: list[Handler] = []


def register_outbound(handler: Handler) -> None:
    if handler not in _OUTBOUND:
        _OUTBOUND.append(handler)


async def run_outbound(session, conversation, message) -> None:
    """A message that really left (sent from the CRM or from the phone). A failing handler is
    logged and skipped: it must never lose the message or stop the mirror."""
    for handler in list(_OUTBOUND):
        try:
            async with session.begin_nested():
                await handler(session, conversation, message)
        except Exception:
            log.exception('Outbound handler %s failed', getattr(handler, '__name__', handler))


# Rules of the CRM that read what a WhatsApp contact wrote (e.g. the answer to an appointment
# reminder). Kept apart from the inbound handlers above, which also start bots: registering here
# never makes a bot talk on WhatsApp.
_RULES: list[Handler] = []


def register_rule(handler: Handler) -> None:
    if handler not in _RULES:
        _RULES.append(handler)


async def run_rules(session, conversation, message) -> None:
    for handler in list(_RULES):
        try:
            async with session.begin_nested():
                await handler(session, conversation, message)
        except Exception:
            log.exception('Inbound rule %s failed', getattr(handler, '__name__', handler))
