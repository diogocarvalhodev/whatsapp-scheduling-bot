from pathlib import Path

from tests.unit.test_settings import ROOT, VALID, python

# Real server in a clean interpreter, with the most talkative configuration.
SERVE = """
import logging, threading
from urllib.error import HTTPError
from urllib.request import urlopen
import django
django.setup()
from django.core.servers.basehttp import WSGIRequestHandler, WSGIServer
from config.wsgi import application

logging.getLogger("django").setLevel(logging.DEBUG)
server = WSGIServer(("127.0.0.1", 0), WSGIRequestHandler)
server.set_app(application)
threading.Thread(target=server.serve_forever, daemon=True).start()
url = f"http://127.0.0.1:{server.server_port}/webhook?hub.challenge=1&hub.mode=subscribe"
for token in ("marked-token", "marked-wrong"):
    try:
        print(urlopen(f"{url}&hub.verify_token={token}", timeout=10).status)
    except HTTPError as error:
        print(error.code)
server.shutdown()
logging.getLogger("django.db.backends").debug("marked SQL parameters")
logging.getLogger("bot.views").info("visible event")
logging.getLogger("bot.views").warning("visible problem")
"""


def test_logs_show_events_but_neither_tokens_nor_sql():
    env = {
        "DJANGO_SETTINGS_MODULE": "config.settings",
        "DJANGO_DEBUG": "true",
        "WHATSAPP_VERIFY_TOKEN": "marked-token",
    }
    result = python(SERVE, VALID | env)

    assert result.stdout.split() == ["200", "403"], result.stderr
    assert "INFO bot.views visible event" in result.stderr
    assert "WARNING bot.views visible problem" in result.stderr
    assert "marked" not in result.stderr


def test_compose_database_does_not_log_refused_rows():
    compose = Path(ROOT, "docker-compose.yml").read_text(encoding="utf-8")

    assert "log_error_verbosity=terse" in compose
    assert "log_min_error_statement=panic" in compose
