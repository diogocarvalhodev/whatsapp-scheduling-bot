import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from bot import conversation as flow
from bot.booking import BookingResult
from bot.models import ConversationStep, InboundKind

NOW = datetime(2030, 1, 2, 1, tzinfo=UTC)
ZONE = ZoneInfo("America/Sao_Paulo")
SERVICE = flow.ServiceOption(1, "Sessão de prática")
SLOT = flow.SlotOption(2, NOW + timedelta(minutes=30))
LATER = flow.SlotOption(3, NOW + timedelta(hours=1))
OPTIONS = flow.ConversationOptions(ZONE, (SERVICE,), (LATER, SLOT), SLOT)
STEPS = tuple(ConversationStep)
TOKEN = "menu-demo"


def state(step):
    return flow.ConversationState(
        step,
        TOKEN,
        NOW + timedelta(minutes=5),
        None if step == STEPS[0] else SERVICE.id,
        SLOT.id if step == STEPS[2] else None,
    )


def decide(current=None, selection=None, *, options=OPTIONS, at=NOW, now=NOW, kind=None):
    kind = kind or (InboundKind.TEXT if selection is None else InboundKind.SELECTION)
    return flow.decide_conversation(
        current,
        flow.ConversationEvent(kind, at, selection or ""),
        options,
        now=now,
        generate_token=lambda: "next-demo",
    )


def rows(decision):
    return decision.response["interactive"]["action"]["sections"][0]["rows"]


def buttons(decision):
    return decision.response["interactive"]["action"]["buttons"]


def body(decision):
    response = decision.response
    if response["type"] == "text":
        return response["text"]["body"]
    return response["interactive"]["body"]["text"]


def test_complete_conversation_uses_ids_from_the_messages():
    initial = decide()
    assert initial.state.step == STEPS[0]
    service_id = rows(initial)[0]["id"]
    assert service_id == "service:next-demo:1"

    slots = decide(initial.state, service_id)
    assert slots.state.step == STEPS[1]
    assert slots.state.service_id == SERVICE.id
    assert [row["id"] for row in rows(slots)] == ["slot:next-demo:2", "slot:next-demo:3"]

    summary = decide(slots.state, rows(slots)[0]["id"])
    assert summary.state.step == STEPS[2]
    assert summary.state.slot_id == SLOT.id
    assert "01/01/2030 às 22h30" in body(summary)
    assert [button["reply"]["title"] for button in buttons(summary)] == [
        "Confirmar",
        "Outro horário",
        "Recomeçar",
    ]

    pending = decide(summary.state, buttons(summary)[0]["reply"]["id"])
    assert pending.action == flow.ReserveSlot(SERVICE, SLOT)
    assert pending.response is None
    finished = flow.apply_booking_result(
        pending.state, pending.action, BookingResult.RESERVED, OPTIONS, now=NOW
    )
    assert finished.state is finished.action is None
    assert body(finished) == "Reserva confirmada para Sessão de prática em 01/01/2030 às 22h30."


@pytest.mark.parametrize("step", STEPS)
@pytest.mark.parametrize("kind", (InboundKind.TEXT, InboundKind.UNSUPPORTED))
def test_only_selections_advance_and_every_interaction_refreshes_expiry(step, kind):
    decision = decide(state(step), f"service:{TOKEN}:1", kind=kind)
    assert decision.state == replace(state(step), expires_at=NOW + timedelta(minutes=30))
    assert decision.action is None
    assert "Toque em uma opção" in body(decision)


@pytest.mark.parametrize(
    ("step", "selection"),
    [
        (STEPS[0], "service:old-demo:1"),
        (STEPS[1], f"service:{TOKEN}:1"),
        (STEPS[2], f"slot:{TOKEN}:2"),
        (STEPS[0], f"service:{TOKEN}:99"),
        (STEPS[1], f"slot:{TOKEN}:99"),
        (STEPS[2], f"confirm:{TOKEN}:3"),
        (STEPS[2], f"confirm:old-demo:{SLOT.id}"),
        (STEPS[0], ""),
        (STEPS[1], f"slot:{TOKEN}:2:extra"),
        (STEPS[2], f"confirm:{TOKEN}:not-a-number"),
        (STEPS[2], "confirm:" + "a" * 300),
    ],
)
def test_old_wrong_step_missing_and_malformed_options_repeat_current_step(step, selection):
    decision = decide(state(step), selection)
    assert decision.state.step == step
    assert decision.action is None
    assert "Essa opção não está disponível." in body(decision)


def test_expiration_uses_arrival_at_the_exact_boundary():
    current = state(STEPS[0])
    deadline = current.expires_at
    delayed = decide(
        current,
        f"service:{TOKEN}:1",
        at=deadline - timedelta(microseconds=1),
        now=deadline + timedelta(minutes=10),
    )
    assert delayed.state.step == STEPS[1]
    expired = decide(current, f"service:{TOKEN}:1", at=deadline)
    assert expired.state.step == STEPS[0]
    assert rows(expired)[0]["id"] == "service:next-demo:1"


@pytest.mark.parametrize(
    ("current", "selection", "token"),
    [
        (None, None, "next-demo"),
        (state(STEPS[0]), None, TOKEN),
        (state(STEPS[2]), f"restart:{TOKEN}:{SLOT.id}", "next-demo"),
    ],
    ids=["start", "renew", "restart"],
)
def test_delayed_processing_leaves_the_service_menu_valid(current, selection, token):
    processed_at = NOW + timedelta(minutes=40)
    next_arrival = processed_at + timedelta(minutes=1)
    options = replace(
        OPTIONS, available_slots=(replace(LATER, starts_at=processed_at + timedelta(hours=1)),)
    )
    decision = decide(current, selection, options=options, now=processed_at)
    assert decision.state.expires_at == processed_at + timedelta(minutes=30)
    assert rows(decision)[0]["id"] == f"service:{token}:{SERVICE.id}"

    following = decide(
        decision.state, rows(decision)[0]["id"], options=options, at=next_arrival, now=next_arrival
    )
    assert following.state.step == STEPS[1]


@pytest.mark.parametrize("selection", [None, f"restart:{TOKEN}:{SLOT.id}"])
def test_renewal_or_restart_keeps_a_later_existing_deadline(selection):
    current = replace(state(STEPS[2]), expires_at=NOW + timedelta(minutes=45))
    assert decide(current, selection).state.expires_at == current.expires_at


@pytest.mark.parametrize("selected_slot", [None, LATER], ids=["missing", "different"])
def test_confirming_with_an_inconsistent_slot_returns_to_slot_selection(selected_slot):
    decision = decide(
        state(STEPS[2]),
        f"confirm:{TOKEN}:{SLOT.id}",
        options=replace(OPTIONS, selected_slot=selected_slot),
    )
    assert decision.action is None
    assert decision.state.step == STEPS[1]
    assert decision.state.service_id == SERVICE.id
    assert decision.state.slot_id is None
    assert [row["id"] for row in rows(decision)] == [f"slot:{TOKEN}:2", f"slot:{TOKEN}:3"]
    assert "Essa opção não está disponível." in body(decision)


def test_other_slot_and_restart_use_the_current_options():
    current = state(STEPS[2])
    other = decide(current, f"other:{TOKEN}:2", options=replace(OPTIONS, available_slots=(LATER,)))
    assert other.state.step == STEPS[1]
    assert (other.state.service_id, other.state.slot_id) == (SERVICE.id, None)
    assert [row["id"] for row in rows(other)] == [f"slot:{TOKEN}:3"]
    restarted = decide(current, f"restart:{TOKEN}:2")
    assert restarted.state.step == STEPS[0]
    assert (restarted.state.service_id, restarted.state.slot_id) == (None, None)
    assert rows(restarted)[0]["id"] == "service:next-demo:1"


@pytest.mark.parametrize("step", STEPS)
def test_deactivated_service_is_invalid_even_when_confirming(step):
    pick = ("service", "slot", "confirm")[STEPS.index(step)]
    target = SERVICE.id if step == STEPS[0] else SLOT.id
    replacement = flow.ServiceOption(9, "Outra atividade")
    decision = decide(
        state(step),
        f"{pick}:{TOKEN}:{target}",
        options=replace(OPTIONS, active_services=(replacement,)),
    )
    assert decision.state.step == STEPS[0]
    assert decision.state.service_id is decision.state.slot_id is decision.action is None
    assert rows(decision)[0]["id"] == f"service:{TOKEN}:9"
    assert "Essa opção não está disponível." in body(decision)


@pytest.mark.parametrize("result", [BookingResult.OCCUPIED, BookingResult.PAST])
@pytest.mark.parametrize("has_more_slots", [True, False])
def test_reservation_failure_uses_a_fresh_list_or_ends(result, has_more_slots):
    options = replace(OPTIONS, available_slots=(LATER,) if has_more_slots else ())
    now = SLOT.starts_at if result == BookingResult.PAST else NOW
    pending = decide(state(STEPS[2]), f"confirm:{TOKEN}:2", options=options, now=now)
    assert pending.response is None
    decision = flow.apply_booking_result(pending.state, pending.action, result, options, now=now)
    warning = "acabou de ser reservado" if result == BookingResult.OCCUPIED else "já passou"
    assert warning in body(decision)
    assert decision.action is None
    if has_more_slots:
        assert decision.state.step == STEPS[1]
        assert decision.state.slot_id is None
        assert [row["id"] for row in rows(decision)] == [f"slot:{TOKEN}:3"]
    else:
        assert decision.state is None
        assert "Nenhum horário" in body(decision)


def test_no_services_or_no_future_slots_ends_and_start_mentions_next_booking():
    upcoming = flow.UpcomingBooking("Atividade anterior", SLOT.starts_at)
    options = replace(OPTIONS, next_booking=upcoming)
    assert "Sua próxima reserva é Atividade anterior em 01/01/2030 às 22h30." in body(
        decide(options=options)
    )
    empty = decide(options=replace(options, active_services=()))
    assert empty.state is None
    assert "Nenhum serviço" in body(empty)
    assert "Sua próxima reserva" in body(empty)
    no_slots = decide(state(STEPS[0]), f"service:{TOKEN}:1", now=LATER.starts_at)
    assert no_slots.state is None
    assert "Nenhum horário" in body(no_slots)


def test_meta_limits_and_distinct_titles_for_slots_with_the_same_local_time():
    long_name = "Á" * 4000
    services = tuple(flow.ServiceOption(2**63 - 1 - i, long_name) for i in range(11))
    slots = tuple(flow.SlotOption(2**63 - 1 - i, SLOT.starts_at) for i in range(11))
    options = replace(OPTIONS, active_services=services, available_slots=slots)
    current = replace(state(STEPS[0]), token="x" * 64)
    service_menu = decide(current, options=options)
    assert len(rows(service_menu)) == 10
    outside_menu = decide(current, f"service:{current.token}:{services[-1].id}", options=options)
    assert outside_menu.state.step == STEPS[0]
    slot_menu = decide(current, rows(service_menu)[0]["id"], options=options)
    assert len(rows(slot_menu)) == 10
    assert len({row["title"] for row in rows(slot_menu)}) == 10
    assert "01/01/2030 às 22h30" in rows(slot_menu)[0]["title"]
    assert rows(slot_menu)[0]["id"].endswith(f":{slots[-1].id}")
    summary = decide(slot_menu.state, rows(slot_menu)[0]["id"], options=options)
    for menu in (service_menu, slot_menu):
        assert len(menu.response["interactive"]["action"]["button"]) <= 20
        assert len(body(menu)) <= 4096
        assert all(0 < len(row["title"]) <= 24 and 0 < len(row["id"]) <= 200 for row in rows(menu))
    assert len(buttons(summary)) == 3
    assert len(body(summary)) <= 1024
    for button in buttons(summary):
        assert button["type"] == "reply"
        assert 0 < len(button["reply"]["title"]) <= 20
        assert 0 < len(button["reply"]["id"]) <= 256
    for decision in (service_menu, slot_menu, summary):
        assert decision.response["messaging_product"] == "whatsapp"
        assert decision.response["type"] == "interactive"
        assert "to" not in decision.response
        assert json.loads(json.dumps(decision.response)) == decision.response


def test_only_truncated_service_titles_have_descriptions_up_to_72_characters():
    long_names = ("Sessão de prática longa A", "Sessão de prática longa B")
    names = (*long_names, "Á" * 72, "Á" * 73, "B" * 24)
    options = replace(
        OPTIONS,
        active_services=tuple(flow.ServiceOption(i, name) for i, name in enumerate(names, 1)),
    )
    first, second, exact, trimmed, short = rows(decide(options=options))
    assert first["title"] == second["title"]
    assert (first["description"], second["description"]) == long_names
    assert exact["description"] == "Á" * 72
    assert trimmed["description"] == "Á" * 71 + "…"
    assert short == {"id": "service:next-demo:5", "title": "B" * 24}
