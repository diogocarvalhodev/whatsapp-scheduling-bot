import subprocess

import pytest

from scripts import scenario
from simulator.client import Webhook


class FakeCompose:
    def __init__(self, failures):
        self.failures = failures
        self.commands = []

    def __call__(self, *args, **kwargs):
        self.commands.append(args[0])
        if args[0] in self.failures:
            raise self.failures[args[0]]
        return ""


def run_main(monkeypatch, run=lambda: None, **failures):
    compose = FakeCompose(failures)
    monkeypatch.setattr(scenario, "compose", compose)
    monkeypatch.setattr(scenario, "run", run)
    scenario.main()
    return compose


def fail():
    raise scenario.Failure("forced")


@pytest.mark.parametrize(
    "error", [subprocess.TimeoutExpired("docker", 1), OSError("docker is gone")]
)
def test_services_are_removed_when_the_logs_cannot_be_read(monkeypatch, capsys, error):
    compose = FakeCompose({"logs": error})
    monkeypatch.setattr(scenario, "compose", compose)
    monkeypatch.setattr(scenario, "run", fail)

    with pytest.raises(SystemExit):
        scenario.main()

    assert compose.commands[-1] == "down"
    assert "could not read the logs" in capsys.readouterr().err


@pytest.mark.parametrize("run", [lambda: None, fail])
def test_failed_removal_says_how_to_clean_up(monkeypatch, capsys, run):
    with pytest.raises(SystemExit) as exit_info:
        run_main(monkeypatch, run, down=subprocess.CalledProcessError(1, "docker"))

    assert exit_info.value.code == 1
    command = f"docker compose --project-name {scenario.PROJECT} down --volumes --remove-orphans"
    assert command in capsys.readouterr().err


def test_a_second_effect_of_a_repeated_message_fails_the_step(monkeypatch):
    class FakePhone(scenario.Phone):
        def deliver(self, body):
            pass

        def reply(self, timeout=0):
            return {"type": "text", "text": {"body": "Toque em uma opção"}}

        def received(self):
            return 2

    webhook = Webhook("http://unused", "secret", "000000000000009")
    phone = FakePhone(1, webhook, None)
    # The repeated message produced two replies; the control one is still queued.
    effects = iter([["processed|1"], ["processed|2"]])
    monkeypatch.setattr(scenario, "effects", lambda message_id: next(effects), raising=False)
    monkeypatch.setattr(scenario, "outbound_statuses", lambda number: ["sent", "sent", "pending"])

    with pytest.raises(scenario.Failure):
        scenario.repeated_delivery(phone)
