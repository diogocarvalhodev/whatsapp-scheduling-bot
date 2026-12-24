import os
import subprocess
import sys
from uuid import uuid4


def check(*args: str) -> None:
    subprocess.run([sys.executable, "-m", *args], check=True)


def manage(*args: str) -> None:
    # Django reports success on stdout even at verbosity 0, so show it only on failure.
    result = subprocess.run([sys.executable, "manage.py", *args], stdout=subprocess.PIPE, text=True)
    if result.returncode:
        print(result.stdout, file=sys.stderr)
        result.check_returncode()


def compose(project: str, *args: str) -> str:
    result = subprocess.run(
        ["docker", "compose", "--project-name", project, *args],
        capture_output=True,
        text=True,
    )
    if result.returncode:
        output = result.stdout + result.stderr
        print("\n".join(output.splitlines()[-50:]), file=sys.stderr)
        result.check_returncode()
    return result.stdout.strip()


def published_port(project: str, service: str, port: int) -> str:
    return compose(project, "port", service, str(port)).rsplit(":", 1)[1]


def run_checks() -> None:
    check("ruff", "check", "--quiet")
    check("ruff", "format", "--check", "--quiet")
    check("mypy", "--no-error-summary", "bot", "config", "scripts", "simulator", "manage.py")
    manage("check")
    manage("makemigrations", "--check", "--dry-run")
    check("pytest", "-q")


def main() -> None:
    provided = [name for name in ("DATABASE_URL", "REDIS_URL") if os.environ.get(name)]
    if len(provided) == 1:
        sys.exit(f"Set both DATABASE_URL and REDIS_URL, or neither (only {provided[0]} is set).")
    # Throwaway values for the checks; the application itself has no default.
    os.environ.setdefault("DJANGO_SECRET_KEY", "check-only-secret-key")
    os.environ.setdefault("BOOKINGS_API_KEY", "check-only-bookings-key")
    os.environ.setdefault("WHATSAPP_APP_SECRET", "check-only-app-secret")
    os.environ.setdefault("WHATSAPP_VERIFY_TOKEN", "check-only-verify-token")
    os.environ.setdefault("WHATSAPP_PHONE_NUMBER_ID", "000000000000001")
    os.environ.setdefault("WHATSAPP_ACCESS_TOKEN", "check-only-access-token")
    os.environ.setdefault("META_API_BASE_URL", "http://127.0.0.1:1")

    if provided:
        run_checks()
        return

    project = f"bot-check-{uuid4().hex}"
    check_failed = False
    try:
        compose(project, "up", "-d", "--wait", "--wait-timeout", "90", "db", "redis")
        db_port = published_port(project, "db", 5432)
        redis_port = published_port(project, "redis", 6379)
        os.environ["DATABASE_URL"] = (
            f"postgresql://demo:demo_password@127.0.0.1:{db_port}/scheduling"
        )
        os.environ["REDIS_URL"] = f"redis://127.0.0.1:{redis_port}/0"
        run_checks()
    except BaseException:
        check_failed = True
        raise
    finally:
        try:
            compose(project, "down", "--volumes", "--remove-orphans")
        except BaseException as cleanup_error:
            if not check_failed:
                raise
            print(f"Failed to clean up test services: {cleanup_error}", file=sys.stderr)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        sys.exit(error.returncode)
