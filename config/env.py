"""
Каскадная загрузка окружения (.env.development / .env) и изолированные классы BaseSettings по инфраструктурным границам (Django, Database, Redis, Security, Exchange, Captcha, Smtp, Storage, Catalog, Map, Worker), объединенные в агрегатор AppConfig.
"""

from email.utils import parseaddr
from functools import lru_cache
import json
import logging
import os
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import (
    BeforeValidator,
    Field,
    SecretStr,
    StringConstraints,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent.parent
_ALLOWED_ENV_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"
)
_ALLOWED_YANDEX_HOSTS = frozenset({"yandex.ru", "yandex.com"})

NonEmptyStr = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1),
]
NonEmptySecretStr = Annotated[
    SecretStr,
    # strip before SecretStr wraps value so Field(min_length=1) catches whitespace-only secrets
    BeforeValidator(
        lambda v: v.get_secret_value().strip()
        if isinstance(v, SecretStr)
        else (v.strip() if isinstance(v, str) else v)
    ),
    Field(min_length=1),
]
ApiTokenSecretStr = Annotated[
    SecretStr,
    BeforeValidator(
        lambda v: v.get_secret_value().strip()
        if isinstance(v, SecretStr)
        else (v.strip() if isinstance(v, str) else v)
    ),
    Field(min_length=32),
]
Port = Annotated[int, Field(ge=1, le=65535)]
OptionalStrippedStr = Annotated[
    str | None,
    BeforeValidator(
        lambda v: None
        if isinstance(v, str) and not v.strip()
        else (v.strip() if isinstance(v, str) else v)
    ),
]

class _BaseDomainSettings(BaseSettings):
    """Базовый неизменяемый класс доменных настроек с динамическим подключением .env."""

    model_config = SettingsConfigDict(
        env_file_encoding="utf-8",
        extra="ignore",
        validate_default=True,
        frozen=True,
    )

    def __init__(self, **values: Any) -> None:
        if "_env_file" not in values:
            values["_env_file"] = _env_files()
        super().__init__(**values)


class DjangoSettings(_BaseDomainSettings):
    model_config = SettingsConfigDict(env_prefix="DJANGO__")

    secret_key: NonEmptySecretStr
    debug: bool = False
    allowed_hosts: Annotated[list[NonEmptyStr], NoDecode] = Field(min_length=1)
    public_base_url: NonEmptyStr

    @field_validator("allowed_hosts", mode="before")
    @classmethod
    def parse_allowed_hosts(cls, value: Any) -> Any:
        if isinstance(value, str):
            stripped = value.strip()
            if stripped.startswith("["):
                return json.loads(stripped)
            return [item.strip() for item in stripped.split(",") if item.strip()]
        return value

    @field_validator("public_base_url")
    @classmethod
    def validate_public_base_url(cls, value: str) -> str:
        normalized = value.rstrip("/")
        try:
            parsed = urlsplit(normalized)
            _ = parsed.port
            if (
                parsed.scheme not in {"http", "https"}
                or not parsed.hostname
                or parsed.username is not None
                or parsed.password is not None
                or parsed.path
                or parsed.query
                or parsed.fragment
            ):
                raise ValueError
        except ValueError:
            raise ValueError(
                "DJANGO__PUBLIC_BASE_URL must be an origin URL without path/query "
                "(e.g. https://uralsfish.ru)"
            ) from None
        return normalized

    @model_validator(mode="after")
    def validate_public_base_url_scheme(self) -> "DjangoSettings":
        if not self.debug and not self.public_base_url.startswith("https://"):
            raise ValueError(
                "DJANGO__PUBLIC_BASE_URL must use https:// when DJANGO__DEBUG=False"
            )
        return self    

class DatabaseSettings(_BaseDomainSettings):
    model_config = SettingsConfigDict(env_prefix="DB_")

    host: NonEmptyStr
    port: Port = 5432
    name: NonEmptyStr
    user: NonEmptyStr
    password: NonEmptySecretStr
    conn_max_age: Annotated[int, Field(ge=0)] | None = 60


class RedisSettings(_BaseDomainSettings):
    model_config = SettingsConfigDict(env_prefix="REDIS_")

    url: NonEmptyStr = Field(repr=False)
    socket_connect_timeout: Annotated[float, Field(gt=0, le=10.0)] = 1.0
    socket_timeout: Annotated[float, Field(gt=0, le=10.0)] = 1.0

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        try:
            parsed = urlsplit(value)
            port = parsed.port
            if parsed.scheme not in {"redis", "rediss"} or not parsed.hostname:
                raise ValueError
            if port is not None and not 1 <= port <= 65535:
                raise ValueError
        except ValueError:
            raise ValueError(
                "REDIS_URL must be a redis:// or rediss:// URL with a valid host and port"
            ) from None
        return value


class SecuritySettings(_BaseDomainSettings):
    model_config = SettingsConfigDict(env_prefix="SECURITY_")

    api_token: ApiTokenSecretStr
    rate_limit_per_minute: Annotated[int, Field(gt=0)] = 60
    auth_rate_limit_per_minute: Annotated[int, Field(gt=0)] = 10
    login_max_failed_attempts: Annotated[int, Field(ge=1, le=20)] = 5
    login_lockout_seconds: Annotated[int, Field(ge=60, le=3600)] = 300
    login_attempt_window_seconds: Annotated[int, Field(ge=60, le=3600)] = 900
    otp_ttl_seconds: Annotated[int, Field(ge=60, le=3600)] = 600
    otp_max_attempts: Annotated[int, Field(ge=1, le=10)] = 5
    otp_resend_cooldown_seconds: Annotated[int, Field(ge=10, le=600)] = 60
    password_reset_ttl_seconds: Annotated[int, Field(ge=300, le=172800)] = 86400
    unverified_user_ttl_seconds: Annotated[int, Field(ge=3600, le=604800)] = 86400

    @model_validator(mode="after")
    def validate_otp_timings(self) -> "SecuritySettings":
        if self.otp_resend_cooldown_seconds >= self.otp_ttl_seconds:
            raise ValueError(
                "SECURITY_OTP_RESEND_COOLDOWN_SECONDS must be < SECURITY_OTP_TTL_SECONDS"
            )
        if self.unverified_user_ttl_seconds <= self.otp_ttl_seconds:
            raise ValueError(
                "SECURITY_UNVERIFIED_USER_TTL_SECONDS must be > SECURITY_OTP_TTL_SECONDS"
            )
        return self


class ExchangeSettings(_BaseDomainSettings):
    model_config = SettingsConfigDict(env_prefix="EXCHANGE_")

    base_dir: Path = BASE_DIR / "exchange"
    node_1c: NonEmptyStr = "1C"
    node_web: NonEmptyStr = "WEB"
    poll_interval: Annotated[int, Field(gt=0)] = 5

    @model_validator(mode="after")
    def validate_nodes(self) -> "ExchangeSettings":
        # casefold prevents collisions on case-insensitive filesystems in /exchange/
        if self.node_1c.casefold() == self.node_web.casefold():
            raise ValueError("Exchange nodes must have different identifiers")
        return self


class CaptchaSettings(_BaseDomainSettings):
    model_config = SettingsConfigDict(env_prefix="CAPTCHA_")

    provider: Literal["stub", "yandex"] = "stub"
    secret_key: SecretStr = SecretStr("")
    client_key: str = ""
    verify_url: str = "https://smartcaptcha.yandexcloud.net/validate"
    timeout: Annotated[float, Field(gt=0, le=10.0)] = 3.0
    connect_timeout: Annotated[float, Field(gt=0, le=5.0)] = 2.0

    @model_validator(mode="after")
    def validate_yandex(self) -> "CaptchaSettings":
        if self.connect_timeout > self.timeout:
            raise ValueError(
                "CAPTCHA_CONNECT_TIMEOUT must be <= CAPTCHA_TIMEOUT"
            )
        if self.provider == "yandex":
            if (
                not self.secret_key.get_secret_value().strip()
                or not self.client_key.strip()
            ):
                raise ValueError(
                    "Yandex captcha requires CAPTCHA_SECRET_KEY and CAPTCHA_CLIENT_KEY"
                )
            try:
                parsed = urlsplit(self.verify_url)
                if parsed.scheme != "https" or not parsed.hostname:
                    raise ValueError
                _ = parsed.port
            except ValueError:
                raise ValueError("CAPTCHA_VERIFY_URL must be a valid HTTPS URL") from None
        return self


def _validate_plain_email(value: Any, *, env_var: str) -> str:
    """Проверяет чистый addr-spec без display-name, управляющих символов и домена без точки."""
    if not isinstance(value, str):
        raise ValueError(f"{env_var} entries must be strings")
    if "\r" in value or "\n" in value:
        raise ValueError(f"{env_var} contains forbidden control characters")
    cleaned = value.strip()
    if not cleaned or any(ch.isspace() or ord(ch) < 32 for ch in cleaned):
        raise ValueError(f"{env_var} contains an invalid email address: {value!r}")
    name, addr = parseaddr(cleaned)
    if name or addr != cleaned:
        raise ValueError(
            f"{env_var} must contain plain email addresses without display names: {value!r}"
        )
    local, sep, domain = addr.partition("@")
    if (
        not sep
        or not local
        or not domain
        or "@" in domain
        or local.startswith(".")
        or local.endswith(".")
        or ".." in local
        or "." not in domain
        or domain.startswith(".")
        or domain.endswith(".")
        or ".." in domain
    ):
        raise ValueError(f"{env_var} contains an invalid email address: {value!r}")
    return cleaned


class SmtpSettings(_BaseDomainSettings):
    model_config = SettingsConfigDict(env_prefix="SMTP_")

    host: NonEmptyStr
    port: Port = 465
    user: str = ""
    password: SecretStr = SecretStr("")
    use_tls: bool = False
    use_ssl: bool = True
    default_from: NonEmptyStr
    timeout: Annotated[float, Field(gt=0, le=15.0)] = 10.0
    orders_notify_emails: Annotated[tuple[str, ...], NoDecode] = ()
    orders_confirmed_email_attach_xlsx: bool = False
    orders_notify_client_on_needs_confirmation: bool = True
    orders_notify_client_on_confirmed: bool = False
    orders_notify_client_on_ready: bool = True

    @field_validator("default_from")
    @classmethod
    def validate_default_from(cls, value: str) -> str:
        _, addr = parseaddr(value)
        if not addr or any(ch.isspace() for ch in addr):
            raise ValueError(
                "SMTP_DEFAULT_FROM must contain a valid email address"
            )
        local, sep, domain = addr.partition("@")
        if not sep or not local or not domain or "@" in domain:
            raise ValueError(
                "SMTP_DEFAULT_FROM must contain a valid email address with domain"
            )
        return value

    @field_validator("orders_notify_emails", mode="before")
    @classmethod
    def parse_orders_notify_emails(cls, value: Any) -> tuple[str, ...]:
        if value is None:
            return ()
        raw_items: list[Any]
        if isinstance(value, str):
            if "\r" in value or "\n" in value:
                raise ValueError(
                    "SMTP_ORDERS_NOTIFY_EMAILS contains forbidden control characters"
                )
            stripped = value.strip()
            if not stripped:
                return ()
            if stripped.startswith("["):
                try:
                    parsed = json.loads(stripped)
                except json.JSONDecodeError:
                    raise ValueError(
                        "SMTP_ORDERS_NOTIFY_EMAILS must be a valid JSON array or CSV list"
                    ) from None
                if not isinstance(parsed, list):
                    raise ValueError(
                        "SMTP_ORDERS_NOTIFY_EMAILS JSON value must be an array"
                    )
                raw_items = parsed
            else:
                raw_items = [item for item in stripped.split(",") if item.strip()]
        elif isinstance(value, (list, tuple)):
            raw_items = list(value)
        else:
            raise ValueError(
                "SMTP_ORDERS_NOTIFY_EMAILS must be a CSV string, JSON array, or sequence"
            )

        seen: set[str] = set()
        result: list[str] = []
        for raw in raw_items:
            logger.warning("before _validate_plain_email: raw=%r", raw)
            addr = _validate_plain_email(raw, env_var="SMTP_ORDERS_NOTIFY_EMAILS")
            logger.warning("after _validate_plain_email: addr=%r", addr)
            key = addr.casefold()
            if key not in seen:
                seen.add(key)
                result.append(addr)
        return tuple(result)
    
    @model_validator(mode="after")
    def validate_encryption(self) -> "SmtpSettings":
        if self.use_tls and self.use_ssl:
            raise ValueError("SMTP_USE_TLS and SMTP_USE_SSL are mutually exclusive")
        # guard only swapped standard ports; allow custom ports (e.g. 1025/2525)
        if (self.use_ssl and self.port == 587) or (self.use_tls and self.port == 465):
            raise ValueError(
                f"Port {self.port} conflicts with selected encryption mode (SSL/TLS)"
            )

        has_user = bool(self.user.strip())
        has_password = bool(self.password.get_secret_value().strip())
        if has_user != has_password:
            raise ValueError(
                "SMTP_USER and SMTP_PASSWORD must be either both set or both empty"
            )
        return self

class StorageSettings(_BaseDomainSettings):
    model_config = SettingsConfigDict(env_prefix="STORAGE_")

    cache_dir: Path = BASE_DIR / "cache"
    order_template_path: Path = (
        BASE_DIR / "assets" / "templates_xlsx" / "order_template.xlsx"
    )


class CatalogSettings(_BaseDomainSettings):
    model_config = SettingsConfigDict(env_prefix="CATALOG_")

    template_path: Path = (
        BASE_DIR / "assets" / "templates_xlsx" / "price_master_template.xlsx"
    )
    price_filename: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True,
            pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*\.xlsx$",
        ),
    ] = "price.xlsx"
    # Ограничено client_max_body_size (10m) в nginx/nginx.conf (ADR-012)
    max_upload_bytes: Annotated[int, Field(gt=0)] = 5 * 1024 * 1024
    max_uncompressed_bytes: Annotated[int, Field(gt=0)] = 50 * 1024 * 1024

    @model_validator(mode="after")
    def validate_xlsx_limits(self) -> "CatalogSettings":
        if self.max_uncompressed_bytes < self.max_upload_bytes:
            raise ValueError(
                "CATALOG_MAX_UNCOMPRESSED_BYTES must be >= CATALOG_MAX_UPLOAD_BYTES"
            )
        return self


class MapSettings(_BaseDomainSettings):
    model_config = SettingsConfigDict(env_prefix="MAP_")

    embed_url: OptionalStrippedStr = None
    route_url: OptionalStrippedStr = None

    @staticmethod
    def _validate_yandex_url(value: str | None, *, path_prefix: str, env_var: str) -> str | None:
        if value is None:
            return None
        try:
            parsed = urlsplit(value)
            _ = parsed.port
            if (
                parsed.scheme != "https"
                or parsed.hostname not in _ALLOWED_YANDEX_HOSTS
                or parsed.username is not None
                or parsed.password is not None
                or not parsed.path.startswith(path_prefix)
            ):
                raise ValueError
        except ValueError:
            raise ValueError(
                f"{env_var} must be a valid https://yandex.ru{path_prefix}... URL"
            ) from None
        return value

    @field_validator("embed_url")
    @classmethod
    def validate_embed_url(cls, value: str | None) -> str | None:
        return cls._validate_yandex_url(value, path_prefix="/map-widget/", env_var="MAP_EMBED_URL")

    @field_validator("route_url")
    @classmethod
    def validate_route_url(cls, value: str | None) -> str | None:
        return cls._validate_yandex_url(value, path_prefix="/maps", env_var="MAP_ROUTE_URL")


class WorkerSettings(_BaseDomainSettings):
    model_config = SettingsConfigDict(env_prefix="WORKER_")

    poll_interval: Annotated[float, Field(gt=0, le=60.0)] = 2.0
    lease_timeout_seconds: Annotated[int, Field(ge=30, le=3600)] = 90
    max_attempts: Annotated[int, Field(ge=1, le=20)] = 5
    backoff_base_seconds: Annotated[int, Field(ge=1, le=300)] = 30
    backoff_max_seconds: Annotated[int, Field(ge=60, le=86400)] = 3600
    heartbeat_path: Path = Path("/tmp/worker_heartbeat")

    @model_validator(mode="after")
    def validate_backoff(self) -> "WorkerSettings":
        if self.backoff_max_seconds < self.backoff_base_seconds:
            raise ValueError(
                "WORKER_BACKOFF_MAX_SECONDS must be >= WORKER_BACKOFF_BASE_SECONDS"
            )
        return self


class AppConfig:
    """Неизменяемый агрегатор доменных конфигураций с однократным разрешением каскада .env."""

    __slots__ = (
        "django",
        "db",
        "redis",
        "security",
        "exchange",
        "captcha",
        "smtp",
        "storage",
        "catalog",
        "map",
        "worker",
    )

    def __init__(
        self,
        *,
        base_dir: Path = BASE_DIR,
        django: DjangoSettings | None = None,
        db: DatabaseSettings | None = None,
        redis: RedisSettings | None = None,
        security: SecuritySettings | None = None,
        exchange: ExchangeSettings | None = None,
        captcha: CaptchaSettings | None = None,
        smtp: SmtpSettings | None = None,
        storage: StorageSettings | None = None,
        catalog: CatalogSettings | None = None,
        map: MapSettings | None = None,
        worker: WorkerSettings | None = None,
    ) -> None:
        env_files = _env_files(base_dir)
        object.__setattr__(
            self,
            "django",
            django if django is not None else DjangoSettings(_env_file=env_files),
        )
        object.__setattr__(
            self,
            "db",
            db if db is not None else DatabaseSettings(_env_file=env_files),
        )
        object.__setattr__(
            self,
            "redis",
            redis if redis is not None else RedisSettings(_env_file=env_files),
        )
        object.__setattr__(
            self,
            "security",
            security if security is not None else SecuritySettings(_env_file=env_files),
        )
        resolved_exchange = (
            exchange if exchange is not None else ExchangeSettings(_env_file=env_files)
        )
        if (
            exchange is None
            and base_dir != BASE_DIR
            and "base_dir" not in resolved_exchange.model_fields_set
        ):
            resolved_exchange = resolved_exchange.model_copy(
                update={"base_dir": base_dir / "exchange"}
            )
        object.__setattr__(self, "exchange", resolved_exchange)
        object.__setattr__(
            self,
            "captcha",
            captcha if captcha is not None else CaptchaSettings(_env_file=env_files),
        )
        object.__setattr__(
            self,
            "smtp",
            smtp if smtp is not None else SmtpSettings(_env_file=env_files),
        )
        resolved_storage = (
            storage if storage is not None else StorageSettings(_env_file=env_files)
        )
        if storage is None and base_dir != BASE_DIR:
            storage_updates: dict[str, Path] = {}
            if "cache_dir" not in resolved_storage.model_fields_set:
                storage_updates["cache_dir"] = base_dir / "cache"
            if "order_template_path" not in resolved_storage.model_fields_set:
                storage_updates["order_template_path"] = (
                    base_dir / "assets" / "templates_xlsx" / "order_template.xlsx"
                )
            if storage_updates:
                resolved_storage = resolved_storage.model_copy(
                    update=storage_updates
                )
        object.__setattr__(self, "storage", resolved_storage)
        resolved_catalog = (
            catalog if catalog is not None else CatalogSettings(_env_file=env_files)
        )
        if (
            catalog is None
            and base_dir != BASE_DIR
            and "template_path" not in resolved_catalog.model_fields_set
        ):
            resolved_catalog = resolved_catalog.model_copy(
                update={
                    "template_path": base_dir
                    / "assets"
                    / "templates_xlsx"
                    / "price_master_template.xlsx"
                }
            )
        object.__setattr__(self, "catalog", resolved_catalog)
        object.__setattr__(
            self,
            "map",
            map if map is not None else MapSettings(_env_file=env_files),
        )
        object.__setattr__(
            self,
            "worker",
            worker if worker is not None else WorkerSettings(_env_file=env_files),
        )

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("AppConfig is immutable")


def _env_files(base_dir: Path = BASE_DIR) -> tuple[Path, ...]:
    """Возвращает существующие файлы каскада (.env, .env.{APP_ENV}) с защитой от Path Traversal."""
    app_env = os.getenv("APP_ENV", "development")
    if not app_env or any(c not in _ALLOWED_ENV_CHARS for c in app_env):
        raise ValueError("APP_ENV must contain only ASCII letters, digits, '_' or '-'")
    return tuple(
        path
        for path in (base_dir / ".env", base_dir / f".env.{app_env}")
        if path.is_file()
    )


@lru_cache(maxsize=1)
def get_settings() -> AppConfig:
    """Возвращает кэшированный синглтон конфигурации процесса."""
    return AppConfig()