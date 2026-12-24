"""Talk to the bot in the terminal. Run it inside Compose, in the simulator service."""

import argparse
import os
import re
import sys
from collections.abc import Callable
from typing import Any

from simulator.client import Option, SimulatorApi, Webhook, body_text, options, wait_for

EXIT_COMMAND = "/sair"
# Area code 00 does not exist, so these numbers belong to nobody.
_PHONE = re.compile(r"5500[0-9]{9}")


def render(payload: dict[str, Any]) -> str:
    lines = [f"bot> {body_text(payload)}"]
    for number, option in enumerate(options(payload), start=1):
        detail = f" ({option.description})" if option.description else ""
        lines.append(f"  {number}. {option.title}{detail}")
    return "\n".join(lines)


def chat(
    simulator: SimulatorApi,
    webhook: Webhook,
    phone: str,
    *,
    read: Callable[[str], str] = input,
    write: Callable[[str], None] = print,
    reply_timeout: float = 20,
) -> None:
    # Start after what is already there: earlier replies are not shown again.
    seen = max((item["seq"] for item in simulator.messages(phone)), default=0)
    menu: list[Option] = []

    def show_new(timeout: float) -> bool:
        nonlocal seen, menu
        items = wait_for(lambda: simulator.messages(phone, after=seen), timeout)
        for item in items or []:
            seen = item["seq"]
            menu = options(item["payload"])
            write(render(item["payload"]))
        return bool(items)

    write(
        f"Escreva qualquer coisa para começar. Digite o número para escolher uma opção, "
        f"Enter para buscar respostas e {EXIT_COMMAND} para sair."
    )
    while True:
        try:
            line = read("você> ").strip()
        except (EOFError, KeyboardInterrupt):
            write("")
            return
        if line == EXIT_COMMAND:
            return
        if not line:
            show_new(0)
            continue
        # A late reply may have replaced the menu the person was answering.
        answered = menu
        show_new(0)
        if menu != answered:
            write("Chegou resposta nova. Escolha outra vez: nada foi enviado.")
            continue
        if menu and line.isascii() and line.isdecimal():
            # int() refuses endless digit strings; no menu needs more than three.
            number = int(line) if len(line) <= 3 else 0
            if not 1 <= number <= len(menu):
                write(f"Escolha um número de 1 a {len(menu)}.")
                continue
            body = webhook.selection(phone, menu[number - 1])
        else:
            body = webhook.text(phone, line)
        try:
            status = webhook.post(body)
        except OSError:
            write("Não foi possível alcançar o bot. Tente de novo.")
            continue
        if status != 200:
            write(f"O bot recusou a mensagem (HTTP {status}).")
        elif not show_new(reply_timeout):
            write("Sem resposta ainda. Aperte Enter para verificar de novo.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--phone", default="5500000000001", help="número fictício com DDD 00")
    arguments = parser.parse_args()
    if not _PHONE.fullmatch(arguments.phone):
        sys.exit("Use um número fictício: 5500 seguido de 9 dígitos.")
    chat(
        SimulatorApi(os.environ.get("SIMULATOR_URL", "http://127.0.0.1:8080")),
        Webhook(
            os.environ["WEBHOOK_URL"],
            os.environ["WHATSAPP_APP_SECRET"],
            os.environ["WHATSAPP_PHONE_NUMBER_ID"],
        ),
        arguments.phone,
    )


if __name__ == "__main__":
    main()
