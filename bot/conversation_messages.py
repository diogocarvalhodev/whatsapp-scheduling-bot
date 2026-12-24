from collections import Counter
from datetime import datetime, tzinfo
from typing import Literal, NotRequired, TypedDict


class Row(TypedDict):
    id: str
    title: str
    description: NotRequired[str]


class ReplyButton(TypedDict):
    type: Literal["reply"]
    reply: Row


class Section(TypedDict):
    rows: list[Row]


class ListAction(TypedDict):
    button: str
    sections: list[Section]


class ButtonAction(TypedDict):
    buttons: list[ReplyButton]


class Body(TypedDict):
    text: str


class TextBody(TypedDict):
    body: str


class Interactive(TypedDict):
    type: Literal["list", "button"]
    body: Body
    action: ListAction | ButtonAction


class TextMessage(TypedDict):
    messaging_product: Literal["whatsapp"]
    type: Literal["text"]
    text: TextBody


class InteractiveMessage(TypedDict):
    messaging_product: Literal["whatsapp"]
    type: Literal["interactive"]
    interactive: Interactive


type Message = TextMessage | InteractiveMessage

CHOOSE_SERVICE = "Escolha um serviço."
CHOOSE_SLOT = "Escolha um horário."
SERVICES = "Serviços"
SLOTS = "Horários"
NO_SERVICES = "Nenhum serviço está disponível no momento."
NO_SLOTS = "Nenhum horário está disponível no momento."
TAP_OPTION = "Toque em uma opção para continuar."
INVALID_OPTION = "Essa opção não está disponível."
SLOT_OCCUPIED = "Esse horário acabou de ser reservado."
SLOT_PAST = "Esse horário já passou."
CONFIRM = "Confirmar"
OTHER_SLOT = "Outro horário"
RESTART = "Recomeçar"


def _limit(value: str, length: int) -> str:
    return value if len(value) <= length else value[: length - 1] + "…"


def _service_name(name: str) -> str:
    return " ".join(name.split()) or "Serviço"


def service_row(row_id: str, name: str) -> Row:
    title = _service_name(name)
    row: Row = {"id": row_id, "title": title}
    if len(title) > 24:
        row["description"] = _limit(title, 72)
    return row


def slot_titles(starts: list[datetime], zone: tzinfo) -> list[str]:
    labels = [start.astimezone(zone).strftime("%d/%m/%Y às %Hh%M") for start in starts]
    seen: Counter[str] = Counter()
    for index, label in enumerate(labels):
        seen[label] += 1
        if seen[label] > 1:
            labels[index] = f"{label} ({seen[label]})"
    return labels


def _appointment(name: str, start: datetime, zone: tzinfo) -> str:
    date = start.astimezone(zone).strftime("%d/%m/%Y às %Hh%M")
    return f"{_limit(_service_name(name), 100)} em {date}"


def upcoming_booking(name: str, start: datetime, zone: tzinfo) -> str:
    return f"Sua próxima reserva é {_appointment(name, start, zone)}."


def confirmation_prompt(name: str, start: datetime, zone: tzinfo) -> str:
    return f"Confirma a reserva de {_appointment(name, start, zone)}?"


def booking_confirmed(name: str, start: datetime, zone: tzinfo) -> str:
    return f"Reserva confirmada para {_appointment(name, start, zone)}."


def text_message(*parts: str) -> TextMessage:
    return {
        "messaging_product": "whatsapp",
        "type": "text",
        "text": {"body": _limit("\n\n".join(filter(None, parts)), 4096)},
    }


def menu(button: str, rows: list[Row], *parts: str) -> InteractiveMessage:
    return {
        "messaging_product": "whatsapp",
        "type": "interactive",
        "interactive": {
            "type": "list",
            "body": {"text": _limit("\n\n".join(filter(None, parts)), 4096)},
            "action": {
                "button": _limit(button, 20),
                "sections": [
                    {"rows": [{**row, "title": _limit(row["title"], 24)} for row in rows]}
                ],
            },
        },
    }


def confirmation(buttons: list[Row], *parts: str) -> InteractiveMessage:
    return {
        "messaging_product": "whatsapp",
        "type": "interactive",
        "interactive": {
            "type": "button",
            "body": {"text": _limit("\n\n".join(filter(None, parts)), 1024)},
            "action": {
                "buttons": [
                    {"type": "reply", "reply": {"id": row["id"], "title": _limit(row["title"], 20)}}
                    for row in buttons
                ]
            },
        },
    }
