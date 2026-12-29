FROM python:3.12-slim-bookworm AS builder
WORKDIR /app

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=0

COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project

COPY . .
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev

# dummy envs to collect static without database connection
RUN DJANGO__SECRET_KEY=build-dummy-key \
    DJANGO__DEBUG=False \
    DJANGO__ALLOWED_HOSTS=localhost \
    DJANGO__PUBLIC_BASE_URL=https://localhost \
    APP_ENV=production \
    DB_HOST=db-dummy \
    DB_PORT=5432 \
    DB_NAME=dummy_db \
    DB_USER=dummy_user \
    DB_PASSWORD=dummy_pass \
    REDIS_URL=redis://dummy-redis:6379/0 \
    SECURITY_API_CLIENT_SECRET_PEPPER=build-dummy-api-client-pepper-0123456789 \
    CAPTCHA_SECRET_KEY=dummy-captcha \
    SMTP_HOST=dummy-smtp \
    SMTP_USER=dummy \
    SMTP_PASSWORD=dummy \
    SMTP_DEFAULT_FROM=dummy@local \
    .venv/bin/python manage.py collectstatic --noinput

FROM python:3.12-slim-bookworm
WORKDIR /app

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

COPY --from=builder /app /app

# add user
RUN groupadd --gid 10001 app \
    && useradd --uid 10001 --gid app \
        --no-create-home --shell /usr/sbin/nologin app \
    && chmod -R a+rX /app \
    && mkdir -p /app/cache \
        /exchange/1c_to_web /exchange/web_to_1c \
        /exchange/archive /exchange/error \
    && chown -R app:app /app/cache /exchange

USER app

EXPOSE 8000

CMD ["gunicorn", "config.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "4", "--worker-class", "gthread", "--threads", "4", "--keep-alive", "75", "--graceful-timeout", "10", "--timeout", "30"]