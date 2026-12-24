FROM ghcr.io/astral-sh/uv:0.12.15 AS uv
FROM python:3.12-slim

WORKDIR /app
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONUNBUFFERED=1
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev
ENV PATH="/app/.venv/bin:$PATH"
RUN useradd --create-home --uid 10001 appuser
COPY manage.py ./
COPY config ./config
COPY bot ./bot

USER appuser
EXPOSE 8000
# No access log: its lines would include the query string, with the verification token.
CMD ["gunicorn", "config.wsgi:application", "--bind", "0.0.0.0:8000"]
