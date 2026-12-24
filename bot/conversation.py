import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, tzinfo

from bot import conversation_messages as messages
from bot.booking import BookingResult
from bot.models import ConversationStep, InboundKind

_ID_TOKEN = re.compile(r"[A-Za-z0-9_-]{1,64}")
_IDLE_TIMEOUT = timedelta(minutes=30)
_MENU_LIMIT = 10


@dataclass(frozen=True)
class ConversationState:
    step: ConversationStep
    token: str
    expires_at: datetime
    service_id: int | None = None
    slot_id: int | None = None


@dataclass(frozen=True)
class ConversationEvent:
    kind: InboundKind
    received_at: datetime
    selection_id: str = ""


@dataclass(frozen=True)
class ServiceOption:
    id: int
    name: str


@dataclass(frozen=True)
class SlotOption:
    id: int
    starts_at: datetime


@dataclass(frozen=True)
class UpcomingBooking:
    service_name: str
    starts_at: datetime


@dataclass(frozen=True)
class ConversationOptions:
    display_time_zone: tzinfo
    active_services: tuple[ServiceOption, ...] = ()
    available_slots: tuple[SlotOption, ...] = ()
    selected_slot: SlotOption | None = None
    next_booking: UpcomingBooking | None = None


@dataclass(frozen=True)
class ReserveSlot:
    service: ServiceOption
    slot: SlotOption


@dataclass(frozen=True)
class ConversationDecision:
    state: ConversationState | None
    response: messages.Message | None
    action: ReserveSlot | None = None


def _id(action: str, state: ConversationState, target: int) -> str:
    return f"{action}:{state.token}:{target}"


def _row(action: str, state: ConversationState, target: int, title: str) -> messages.Row:
    return {"id": _id(action, state, target), "title": title}


def _new_state(expires_at: datetime, generate_token: Callable[[], str]) -> ConversationState:
    token = generate_token()
    if not _ID_TOKEN.fullmatch(token):
        raise ValueError("Conversation token must contain 1–64 URL-safe ASCII characters")
    return ConversationState(ConversationStep.CHOOSING_SERVICE, token, expires_at)


def _services(
    state: ConversationState, options: ConversationOptions, prefix: str = ""
) -> ConversationDecision:
    if not options.active_services:
        return ConversationDecision(None, messages.text_message(prefix, messages.NO_SERVICES))
    rows = [
        messages.service_row(_id("service", state, service.id), service.name)
        for service in options.active_services[:_MENU_LIMIT]
    ]
    return ConversationDecision(
        state, messages.menu(messages.SERVICES, rows, prefix, messages.CHOOSE_SERVICE)
    )


def _slots(options: ConversationOptions, now: datetime) -> list[SlotOption]:
    return sorted(
        (slot for slot in options.available_slots if slot.starts_at > now),
        key=lambda slot: (slot.starts_at, slot.id),
    )[:_MENU_LIMIT]


def _slot_menu(
    state: ConversationState,
    slots: list[SlotOption],
    options: ConversationOptions,
    prefix: str = "",
) -> ConversationDecision:
    if not slots:
        return ConversationDecision(None, messages.text_message(prefix, messages.NO_SLOTS))
    titles = messages.slot_titles([slot.starts_at for slot in slots], options.display_time_zone)
    rows = [_row("slot", state, slot.id, title) for slot, title in zip(slots, titles, strict=True)]
    state = replace(state, step=ConversationStep.CHOOSING_SLOT, slot_id=None)
    return ConversationDecision(
        state, messages.menu(messages.SLOTS, rows, prefix, messages.CHOOSE_SLOT)
    )


def _confirmation(
    state: ConversationState,
    service: ServiceOption,
    slot: SlotOption,
    options: ConversationOptions,
    prefix: str = "",
) -> ConversationDecision:
    buttons = [
        _row("confirm", state, slot.id, messages.CONFIRM),
        _row("other", state, slot.id, messages.OTHER_SLOT),
        _row("restart", state, slot.id, messages.RESTART),
    ]
    prompt = messages.confirmation_prompt(service.name, slot.starts_at, options.display_time_zone)
    state = replace(state, step=ConversationStep.CONFIRMING, slot_id=slot.id)
    return ConversationDecision(state, messages.confirmation(buttons, prefix, prompt))


def _start(
    expires_at: datetime, options: ConversationOptions, generate_token: Callable[[], str]
) -> ConversationDecision:
    upcoming = options.next_booking
    prefix = (
        messages.upcoming_booking(
            upcoming.service_name, upcoming.starts_at, options.display_time_zone
        )
        if upcoming
        else ""
    )
    return _services(_new_state(expires_at, generate_token), options, prefix)


def decide_conversation(
    state: ConversationState | None,
    event: ConversationEvent,
    options: ConversationOptions,
    *,
    now: datetime,
    generate_token: Callable[[], str],
) -> ConversationDecision:
    """Check expiry at arrival and give each reply time from processing."""
    expires_at = now + _IDLE_TIMEOUT
    if state is not None:
        expires_at = max(state.expires_at, expires_at)
    if state is None or event.received_at >= state.expires_at:
        return _start(expires_at, options, generate_token)

    state = replace(state, expires_at=expires_at)
    selection = event.selection_id if event.kind == InboundKind.SELECTION else ""
    hint = messages.INVALID_OPTION if event.kind == InboundKind.SELECTION else messages.TAP_OPTION
    if state.step == ConversationStep.CHOOSING_SERVICE:
        for candidate in options.active_services[:_MENU_LIMIT]:
            if selection == _id("service", state, candidate.id):
                return _slot_menu(
                    replace(state, service_id=candidate.id), _slots(options, now), options
                )
        return _services(state, options, hint)

    service = next((item for item in options.active_services if item.id == state.service_id), None)
    if service is None:
        state = replace(
            state, step=ConversationStep.CHOOSING_SERVICE, service_id=None, slot_id=None
        )
        return _services(state, options, messages.INVALID_OPTION)

    if state.step == ConversationStep.CHOOSING_SLOT:
        slots = _slots(options, now)
        for candidate_slot in slots:
            if selection == _id("slot", state, candidate_slot.id):
                return _confirmation(state, service, candidate_slot, options)
        return _slot_menu(state, slots, options, hint)

    slot = options.selected_slot
    if slot is None or slot.id != state.slot_id:
        return _slot_menu(state, _slots(options, now), options, messages.INVALID_OPTION)
    if selection == _id("confirm", state, slot.id):
        return ConversationDecision(state, None, ReserveSlot(service, slot))
    if selection == _id("other", state, slot.id):
        return _slot_menu(state, _slots(options, now), options)
    if selection == _id("restart", state, slot.id):
        return _start(expires_at, options, generate_token)
    return _confirmation(state, service, slot, options, hint)


def apply_booking_result(
    state: ConversationState,
    action: ReserveSlot,
    result: BookingResult,
    options: ConversationOptions,
    *,
    now: datetime,
) -> ConversationDecision:
    """Build the reply after the caller attempts the reservation."""
    if result == BookingResult.RESERVED:
        body = messages.booking_confirmed(
            action.service.name, action.slot.starts_at, options.display_time_zone
        )
        return ConversationDecision(None, messages.text_message(body))
    warning = messages.SLOT_OCCUPIED if result == BookingResult.OCCUPIED else messages.SLOT_PAST
    return _slot_menu(state, _slots(options, now), options, warning)
