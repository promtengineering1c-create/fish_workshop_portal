"""
Настройки Django, инициализируемые строго из типизированного объекта AppConfig без прямых вызовов os.getenv.
"""
from config.env import BASE_DIR, get_settings

config = get_settings()

SECRET_KEY = config.django.secret_key.get_secret_value()
DEBUG = config.django.debug
_EXTRA_HOSTS = ["127.0.0.1", "localhost"] if DEBUG else ["127.0.0.1"]
ALLOWED_HOSTS = list(
    dict.fromkeys([*config.django.allowed_hosts, *_EXTRA_HOSTS])
)

# stub: remaining db.* and cli apps are registered in Stages 2-7 when their packages are created
LOCAL_APPS = [
    "db.users.apps.UsersConfig",
    "db.catalog.apps.CatalogConfig",
    "db.tasks.apps.TasksConfig",
    "db.apiclient.apps.ApiClientConfig",
    "db.exchange.apps.ExchangeConfig",
    "db.orders.apps.OrdersConfig",
    "cli.apps.CliConfig",
    "web.apps.WebConfig",
]

# runserver_nostatic must precede staticfiles so WhiteNoise serves static in dev only
THIRD_PARTY_APPS = (
    ["whitenoise.runserver_nostatic", "django.contrib.staticfiles"]
    if DEBUG
    else ["django.contrib.staticfiles"]
)

DJANGO_APPS = [
    "django.contrib.admin.apps.SimpleAdminConfig",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
]

INSTALLED_APPS = LOCAL_APPS + THIRD_PARTY_APPS + DJANGO_APPS

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    *(["whitenoise.middleware.WhiteNoiseMiddleware"] if DEBUG else []),
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    # Framing контролирует Nginx через CSP frame-ancestors (nginx/nginx.conf);
    # XFrameOptionsMiddleware отключён: X_FRAME_OPTIONS="" в Django отдаёт пустой заголовок.
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [
            BASE_DIR / "web" / "templates",
            BASE_DIR / "backoffice" / "templates",
        ],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "HOST": config.db.host,
        "PORT": config.db.port,
        "NAME": config.db.name,
        "USER": config.db.user,
        "PASSWORD": config.db.password.get_secret_value(),
        "CONN_MAX_AGE": config.db.conn_max_age,
        "CONN_HEALTH_CHECKS": True,
    }
}

# Reverse proxy (Nginx TLS termination, ADR-008) & session/CSRF invariants
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
# HSTS и редирект 80->443 держит Nginx; SECURE_SSL_REDIRECT сломал бы /healthz/ по HTTP
SECURE_HSTS_SECONDS = 0
SECURE_SSL_REDIRECT = False
SESSION_ENGINE = "django.contrib.sessions.backends.db"
SESSION_EXPIRE_AT_BROWSER_CLOSE = False
SESSION_COOKIE_AGE = 1209600
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG
# На Этапе 1 держим Lax; пересмотр под cross-site iframe (SameSite=None) — только на Этапе 10 (MAX Mini App).
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"
if not DEBUG:
    CSRF_TRUSTED_ORIGINS = list(
        dict.fromkeys(
            origin
            for host in config.django.allowed_hosts
            if host not in ("127.0.0.1", "localhost", "*", ".")
            for origin in (
                (f"https://{host[1:]}", f"https://*{host}")
                if host.startswith(".")
                else (f"https://{host}",)
            )
        )
    )
 
AUTH_USER_MODEL = "users.User"
LOGIN_URL = "/auth/login/"
LOGIN_REDIRECT_URL = "/"
LOGOUT_REDIRECT_URL = "/"

AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.CommonPasswordValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.NumericPasswordValidator",
    },
]

LANGUAGE_CODE = "ru-RU"
TIME_ZONE = "Asia/Yekaterinburg"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"

if DEBUG:
    # plain storage in dev/tests avoids requiring collectstatic manifest before pytest runs
    STORAGES = {
        "default": {
            "BACKEND": "django.core.files.storage.FileSystemStorage",
        },
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
        },
    }
else:
    STORAGES = {
        "default": {
            "BACKEND": "django.core.files.storage.FileSystemStorage",
        },
        "staticfiles": {
            "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage",
        },
    }

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Тонкий проброс доменных границ из AppConfig (test-seam для override_settings, ADR-008)
STORAGE_CACHE_DIR = config.storage.cache_dir
PUBLIC_BASE_URL = config.django.public_base_url
PRICE_TEMPLATE_PATH = config.catalog.template_path
ORDER_TEMPLATE_PATH = config.storage.order_template_path
PRICE_XLSX_FILENAME = config.catalog.price_filename
CATALOG_XLSX_MAX_UPLOAD_BYTES = config.catalog.max_upload_bytes
CATALOG_XLSX_MAX_UNCOMPRESSED_BYTES = config.catalog.max_uncompressed_bytes
MAP_EMBED_URL = config.map.embed_url
MAP_ROUTE_URL = config.map.route_url
REDIS_URL = config.redis.url
REDIS_SOCKET_CONNECT_TIMEOUT = config.redis.socket_connect_timeout
REDIS_SOCKET_TIMEOUT = config.redis.socket_timeout
SECURITY_API_CLIENT_SECRET_PEPPER = (
    config.security.api_client_secret_pepper.get_secret_value()
)
SECURITY_API_CLIENT_SECRET_BYTES = config.security.api_client_secret_bytes
SECURITY_API_CLIENT_LAST_USED_THROTTLE_SECONDS = (
    config.security.api_client_last_used_throttle_seconds
)
SECURITY_RATE_LIMIT_PER_MINUTE = config.security.rate_limit_per_minute
SECURITY_AUTH_RATE_LIMIT_PER_MINUTE = config.security.auth_rate_limit_per_minute
SECURITY_LOGIN_MAX_FAILED_ATTEMPTS = config.security.login_max_failed_attempts
SECURITY_LOGIN_LOCKOUT_SECONDS = config.security.login_lockout_seconds
SECURITY_LOGIN_ATTEMPT_WINDOW_SECONDS = config.security.login_attempt_window_seconds
SECURITY_OTP_TTL_SECONDS = config.security.otp_ttl_seconds
SECURITY_OTP_MAX_ATTEMPTS = config.security.otp_max_attempts
SECURITY_OTP_RESEND_COOLDOWN_SECONDS = config.security.otp_resend_cooldown_seconds
SECURITY_PASSWORD_RESET_TTL_SECONDS = config.security.password_reset_ttl_seconds
SECURITY_UNVERIFIED_USER_TTL_SECONDS = config.security.unverified_user_ttl_seconds
CAPTCHA_PROVIDER = config.captcha.provider
CAPTCHA_SECRET_KEY = config.captcha.secret_key.get_secret_value()
CAPTCHA_CLIENT_KEY = config.captcha.client_key
CAPTCHA_VERIFY_URL = config.captcha.verify_url
CAPTCHA_TIMEOUT = config.captcha.timeout
CAPTCHA_CONNECT_TIMEOUT = config.captcha.connect_timeout
SMTP_HOST = config.smtp.host
SMTP_PORT = config.smtp.port
SMTP_USER = config.smtp.user
SMTP_PASSWORD = config.smtp.password.get_secret_value()
SMTP_USE_TLS = config.smtp.use_tls
SMTP_USE_SSL = config.smtp.use_ssl
SMTP_DEFAULT_FROM = config.smtp.default_from
SMTP_TIMEOUT = config.smtp.timeout
SMTP_ORDERS_NOTIFY_EMAILS = config.smtp.orders_notify_emails
SMTP_ORDERS_CONFIRMED_EMAIL_ATTACH_XLSX = (
    config.smtp.orders_confirmed_email_attach_xlsx
)
SMTP_ORDERS_NOTIFY_CLIENT_ON_NEEDS_CONFIRMATION = (
    config.smtp.orders_notify_client_on_needs_confirmation
)
SMTP_ORDERS_NOTIFY_CLIENT_ON_CONFIRMED = (
    config.smtp.orders_notify_client_on_confirmed
)
SMTP_ORDERS_NOTIFY_CLIENT_ON_READY = config.smtp.orders_notify_client_on_ready
WORKER_POLL_INTERVAL = config.worker.poll_interval
WORKER_LEASE_TIMEOUT_SECONDS = config.worker.lease_timeout_seconds
WORKER_MAX_ATTEMPTS = config.worker.max_attempts
WORKER_BACKOFF_BASE_SECONDS = config.worker.backoff_base_seconds
WORKER_BACKOFF_MAX_SECONDS = config.worker.backoff_max_seconds
WORKER_HEARTBEAT_PATH = config.worker.heartbeat_path

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "standard": {
            "format": "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "standard",
        },
    },
    "loggers": {
        "django": {
            "handlers": [],
            "level": "INFO",
            "propagate": True,
        },
    },
    "root": {
        "handlers": ["console"],
        "level": "INFO",
    },
}