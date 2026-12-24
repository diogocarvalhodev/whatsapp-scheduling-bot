import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
VALID = {
    "DATABASE_URL": "postgresql://user:p%40ss@db.invalid:6000/name",
    "REDIS_URL": "redis://redis.invalid:6379/0",
    "DJANGO_SECRET_KEY": "test-only-secret-key",
    "BOOKINGS_API_KEY": "test-only-bookings-key",
    "WHATSAPP_APP_SECRET": "test-only-app-secret",
    "WHATSAPP_VERIFY_TOKEN": "test-only-verify-token",
    "WHATSAPP_PHONE_NUMBER_ID": "000000000000001",
    "WHATSAPP_ACCESS_TOKEN": "test-only-access-token",
    "META_API_BASE_URL": "http://simulator.invalid:8080/v-test",
}
PRINT_SETTINGS = (
    "from config import settings as s;"
    "d = s.DATABASES['default'];"
    "print(s.DEBUG, s.USE_TZ, s.TIME_ZONE, d['PASSWORD'], d['HOST'], d['PORT'], "
    "d['NAME'], s.DISPLAY_TIME_ZONE.key)"
)


def python(code: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Run in a clean interpreter so that each case imports the settings from scratch."""
    clean = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("DJANGO_", "CELERY_"))
        and key not in VALID
        and key != "DISPLAY_TIME_ZONE"
    }
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        env=clean | env,
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_defaults() -> None:
    result = python(PRINT_SETTINGS, VALID)

    assert result.stdout.split() == [
        "False",
        "True",
        "UTC",
        "p@ss",
        "db.invalid",
        "6000",
        "name",
        "America/Sao_Paulo",
    ]


@pytest.mark.parametrize("name", sorted(VALID))
def test_missing_variable_prevents_startup(name: str) -> None:
    env = {key: value for key, value in VALID.items() if key != name}

    result = python("import config.settings", env)

    assert result.returncode != 0
    assert f"Missing required environment variable: {name}" in result.stderr


@pytest.mark.parametrize(
    "url",
    [
        "mysql://user:hidden@host/name",
        "postgresql://user:hidden@host",
        "postgresql://user:hidden@host:port/name",
        "postgresql://user:hidden@host/name?sslmode=require",
    ],
)
def test_invalid_database_url_is_not_echoed(url: str) -> None:
    result = python("import config.settings", VALID | {"DATABASE_URL": url})

    assert result.returncode != 0
    assert "DATABASE_URL must be" in result.stderr
    assert "hidden" not in result.stderr


@pytest.mark.parametrize(
    "url", ["file:///hidden", "http://hidden@localhost", "http://localhost/?hidden"]
)
def test_invalid_meta_base_url_is_not_echoed(url: str) -> None:
    result = python("import config.settings", VALID | {"META_API_BASE_URL": url})
    assert result.returncode != 0
    assert "META_API_BASE_URL must be" in result.stderr
    assert "hidden" not in result.stderr


@pytest.mark.parametrize(
    "token", ["hidden café", "hiddené", "hidden token", "hidden\ntoken", "hidden\x7f", " hidden"]
)
def test_invalid_access_token_is_not_echoed(token: str) -> None:
    result = python("import config.settings", VALID | {"WHATSAPP_ACCESS_TOKEN": token})
    assert result.returncode != 0
    assert "WHATSAPP_ACCESS_TOKEN must contain only visible ASCII characters" in result.stderr
    assert "hidden" not in result.stderr


def test_invalid_debug_flag() -> None:
    result = python("import config.settings", VALID | {"DJANGO_DEBUG": "yes"})

    assert result.returncode != 0
    assert "DJANGO_DEBUG must be" in result.stderr


@pytest.mark.parametrize("name", ["DATABASE_URL", "REDIS_URL"])
def test_check_script_rejects_only_one_service_url(name: str) -> None:
    result = python(
        "import runpy; runpy.run_path('scripts/check.py', run_name='__main__')", {name: VALID[name]}
    )

    assert result.returncode != 0
    assert f"only {name} is set" in result.stderr


def test_blank_api_key_prevents_startup() -> None:
    result = python("import config.settings", VALID | {"BOOKINGS_API_KEY": " "})
    assert result.returncode != 0
    assert "Missing required environment variable: BOOKINGS_API_KEY" in result.stderr


def test_invalid_display_time_zone_prevents_startup() -> None:
    result = python("import config.settings", VALID | {"DISPLAY_TIME_ZONE": "invalid"})
    assert result.returncode != 0
    assert "DISPLAY_TIME_ZONE must be a valid IANA time zone" in result.stderr
