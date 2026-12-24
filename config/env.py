import os
from urllib.parse import unquote, urlsplit

from django.core.exceptions import ImproperlyConfigured


def required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise ImproperlyConfigured(f"Missing required environment variable: {name}")
    return value


def bearer_token(name: str) -> str:
    value = required(name)
    if not value.isascii() or not value.isprintable() or " " in value or os.environ[name] != value:
        raise ImproperlyConfigured(f"{name} must contain only visible ASCII characters")
    return value


def flag(name: str) -> bool:
    value = os.environ.get(name, "false").strip().lower()
    if value not in ("true", "false"):
        raise ImproperlyConfigured(f"{name} must be 'true' or 'false'")
    return value == "true"


def http_base_url(name: str) -> str:
    value = required(name)
    error = ImproperlyConfigured(f"{name} must be an HTTP(S) base URL without credentials or query")
    try:
        url = urlsplit(value)
        if url.port == 0:
            raise ValueError
    except ValueError:
        raise error from None
    if (
        url.scheme not in {"http", "https"}
        or not url.hostname
        or url.username is not None
        or "?" in value
        or "#" in value
    ):
        raise error
    return value


def postgres_database(name: str) -> dict[str, str]:
    """Translate a postgresql:// URL into Django settings, never echoing its value."""
    error = ImproperlyConfigured(f"{name} must be postgresql://user:password@host:port/database")
    try:
        url = urlsplit(required(name))
        port = url.port
    except ValueError:
        raise error from None
    database = url.path.removeprefix("/")
    if url.scheme != "postgresql" or not url.hostname or not database:
        raise error
    if url.query or url.fragment or "/" in database:
        raise error
    return {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": unquote(database),
        "USER": unquote(url.username or ""),
        "PASSWORD": unquote(url.password or ""),
        "HOST": url.hostname,
        "PORT": str(port or 5432),
    }
