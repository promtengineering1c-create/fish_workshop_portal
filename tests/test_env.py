from pathlib import Path

import pytest
from pydantic import ValidationError

from config.env import (
    AppConfig,
    CaptchaSettings,
    CatalogSettings,
    DatabaseSettings,
    DjangoSettings,
    ExchangeSettings,
    RedisSettings,
    SecuritySettings,
    SmtpSettings,
    StorageSettings,
    _env_files,
)


def test_env_files_cascade_resolution(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    base_env = tmp_path / ".env"
    dev_env = tmp_path / ".env.development"
    base_env.write_text("DJANGO__DEBUG=False\n", encoding="utf-8")
    dev_env.write_text("DJANGO__DEBUG=True\n", encoding="utf-8")

    monkeypatch.setenv("APP_ENV", "development")
    files = _env_files(base_dir=tmp_path)

    assert files == (base_env, dev_env)


def test_env_files_path_traversal_protection(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "../etc/passwd")

    with pytest.raises(ValueError, match="APP_ENV must contain only ASCII letters"):
        _env_files()


def test_django_settings_whitespace_secret_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DJANGO__SECRET_KEY", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text(
        "DJANGO__SECRET_KEY=   \nDJANGO__ALLOWED_HOSTS=localhost\n"
        "DJANGO__PUBLIC_BASE_URL=https://uralsfish.ru\n",
        encoding="utf-8",
    )

    with pytest.raises(ValidationError):
        DjangoSettings(_env_file=(env_file,))


def test_django_settings_requires_allowed_hosts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DJANGO__ALLOWED_HOSTS", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text(
        "DJANGO__SECRET_KEY=test-secret\n"
        "DJANGO__PUBLIC_BASE_URL=https://uralsfish.ru\n",
        encoding="utf-8",
    )

    with pytest.raises(ValidationError):
        DjangoSettings(_env_file=(env_file,))

def test_django_settings_public_base_url_validation() -> None:
    prod = DjangoSettings(
        secret_key="test-secret",
        debug=False,
        allowed_hosts=["uralsfish.ru"],
        public_base_url="https://uralsfish.ru/",
        _env_file=(),
    )
    assert prod.public_base_url == "https://uralsfish.ru"

    dev = DjangoSettings(
        secret_key="test-secret",
        debug=True,
        allowed_hosts=["127.0.0.1"],
        public_base_url="http://127.0.0.1:8000/",
        _env_file=(),
    )
    assert dev.public_base_url == "http://127.0.0.1:8000"

    with pytest.raises(ValidationError, match="must use https://"):
        DjangoSettings(
            secret_key="test-secret",
            debug=False,
            allowed_hosts=["uralsfish.ru"],
            public_base_url="http://uralsfish.ru",
            _env_file=(),
        )

    for bad_url in (
        "https://uralsfish.ru/path",
        "https://uralsfish.ru?x=1",
        "https://user:pass@uralsfish.ru",
        "ftp://uralsfish.ru",
        "uralsfish.ru",
    ):
        with pytest.raises(ValidationError, match="DJANGO__PUBLIC_BASE_URL"):
            DjangoSettings(
                secret_key="test-secret",
                debug=True,
                allowed_hosts=["uralsfish.ru"],
                public_base_url=bad_url,
                _env_file=(),
            )


def test_security_settings_api_client_params_and_otp_timings() -> None:
    for bad_pepper in ("", "   ", "short-pepper", "   " + "a" * 31 + "   "):
        with pytest.raises(ValidationError):
            SecuritySettings(api_client_secret_pepper=bad_pepper, _env_file=())

    valid = SecuritySettings(api_client_secret_pepper="a" * 32, _env_file=())
    assert valid.api_client_secret_pepper.get_secret_value() == "a" * 32
    assert valid.api_client_secret_bytes == 32
    assert valid.api_client_last_used_throttle_seconds == 300
    assert valid.otp_ttl_seconds == 600
    assert valid.otp_max_attempts == 5
    assert valid.otp_resend_cooldown_seconds == 60
    assert valid.password_reset_ttl_seconds == 86400
    assert valid.unverified_user_ttl_seconds == 86400

    for bad_secret_bytes in (15, 129):
        with pytest.raises(ValidationError):
            SecuritySettings(
                api_client_secret_pepper="a" * 32,
                api_client_secret_bytes=bad_secret_bytes,
                _env_file=(),
            )

    for bad_throttle in (-1, 3601):
        with pytest.raises(ValidationError):
            SecuritySettings(
                api_client_secret_pepper="a" * 32,
                api_client_last_used_throttle_seconds=bad_throttle,
                _env_file=(),
            )

    no_throttle = SecuritySettings(
        api_client_secret_pepper="a" * 32,
        api_client_last_used_throttle_seconds=0,
        _env_file=(),
    )
    assert no_throttle.api_client_last_used_throttle_seconds == 0

    with pytest.raises(
        ValidationError,
        match="SECURITY_OTP_RESEND_COOLDOWN_SECONDS must be < SECURITY_OTP_TTL_SECONDS",
    ):
        SecuritySettings(
            api_client_secret_pepper="a" * 32,
            otp_ttl_seconds=60,
            otp_resend_cooldown_seconds=60,
            _env_file=(),
        )

    with pytest.raises(
        ValidationError,
        match="SECURITY_UNVERIFIED_USER_TTL_SECONDS must be > SECURITY_OTP_TTL_SECONDS",
    ):
        SecuritySettings(
            api_client_secret_pepper="a" * 32,
            otp_ttl_seconds=3600,
            unverified_user_ttl_seconds=3600,
            _env_file=(),
        )            

def test_database_settings_invalid_port(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for var in ("DB_HOST", "DB_PORT", "DB_NAME", "DB_USER", "DB_PASSWORD"):
        monkeypatch.delenv(var, raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text(
        "DB_HOST=localhost\nDB_PORT=70000\nDB_NAME=test\nDB_USER=test\nDB_PASSWORD=secret\n",
        encoding="utf-8",
    )

    with pytest.raises(ValidationError):
        DatabaseSettings(_env_file=(env_file,))


def test_redis_settings_valid_and_invalid_urls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("REDIS_URL", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text("REDIS_URL=http://localhost:6379\n", encoding="utf-8")

    with pytest.raises(ValidationError):
        RedisSettings(_env_file=(env_file,))

    valid_settings = RedisSettings(url="redis://localhost:6379/0", _env_file=())
    assert valid_settings.url == "redis://localhost:6379/0"


def test_exchange_settings_rejects_identical_nodes(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("EXCHANGE_NODE_1C=SYNC\nEXCHANGE_NODE_WEB=sync\n", encoding="utf-8")

    with pytest.raises(ValidationError, match="Exchange nodes must have different identifiers"):
        ExchangeSettings(_env_file=(env_file,))


def test_captcha_settings_yandex_validation() -> None:
    with pytest.raises(
        ValidationError,
        match="Yandex captcha requires CAPTCHA_SECRET_KEY and CAPTCHA_CLIENT_KEY",
    ):
        CaptchaSettings(provider="yandex", _env_file=())


def test_smtp_settings_encryption_conflict() -> None:
    with pytest.raises(ValidationError, match="mutually exclusive"):
        SmtpSettings(
            host="smtp.example.com",
            port=465,
            user="user",
            password="pwd",
            use_tls=True,
            use_ssl=True,
            default_from="test@example.com",
            _env_file=(),
        )

    with pytest.raises(ValidationError, match="conflicts with selected encryption mode"):
        SmtpSettings(
            host="smtp.example.com",
            port=587,
            user="user",
            password="pwd",
            use_tls=False,
            use_ssl=True,
            default_from="test@example.com",
            _env_file=(),
        )



def test_smtp_settings_orders_notify_emails_and_flags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for var in (
        "SMTP_ORDERS_NOTIFY_EMAILS",
        "SMTP_ORDERS_CONFIRMED_EMAIL_ATTACH_XLSX",
        "SMTP_ORDERS_NOTIFY_CLIENT_ON_NEEDS_CONFIRMATION",
        "SMTP_ORDERS_NOTIFY_CLIENT_ON_CONFIRMED",
        "SMTP_ORDERS_NOTIFY_CLIENT_ON_READY",
    ):
        monkeypatch.delenv(var, raising=False)

    base_kwargs = {
        "host": "smtp.example.com",
        "port": 1025,
        "use_tls": False,
        "use_ssl": False,
        "default_from": "no-reply@example.com",
    }

    defaults = SmtpSettings(**base_kwargs, _env_file=())
    assert defaults.orders_notify_emails == ()
    assert defaults.orders_confirmed_email_attach_xlsx is False
    assert defaults.orders_notify_client_on_needs_confirmation is True
    assert defaults.orders_notify_client_on_confirmed is False
    assert defaults.orders_notify_client_on_ready is True

    env_csv = tmp_path / ".env.csv"
    env_csv.write_text(
        "SMTP_ORDERS_NOTIFY_EMAILS=  Sales@Example.com, manager@example.com , sales@example.com  \n"
        "SMTP_ORDERS_CONFIRMED_EMAIL_ATTACH_XLSX=True\n"
        "SMTP_ORDERS_NOTIFY_CLIENT_ON_NEEDS_CONFIRMATION=False\n"
        "SMTP_ORDERS_NOTIFY_CLIENT_ON_CONFIRMED=True\n"
        "SMTP_ORDERS_NOTIFY_CLIENT_ON_READY=False\n",
        encoding="utf-8",
    )
    from_csv = SmtpSettings(**base_kwargs, _env_file=(env_csv,))
    assert from_csv.orders_notify_emails == ("Sales@Example.com", "manager@example.com")
    assert from_csv.orders_confirmed_email_attach_xlsx is True
    assert from_csv.orders_notify_client_on_needs_confirmation is False
    assert from_csv.orders_notify_client_on_confirmed is True
    assert from_csv.orders_notify_client_on_ready is False

    env_empty = tmp_path / ".env.empty"
    env_empty.write_text("SMTP_ORDERS_NOTIFY_EMAILS=   \n", encoding="utf-8")
    assert SmtpSettings(**base_kwargs, _env_file=(env_empty,)).orders_notify_emails == ()

    env_json = tmp_path / ".env.json"
    env_json.write_text(
        'SMTP_ORDERS_NOTIFY_EMAILS=["a@example.com", "B@example.com", "A@example.com"]\n',
        encoding="utf-8",
    )
    assert SmtpSettings(**base_kwargs, _env_file=(env_json,)).orders_notify_emails == (
        "a@example.com",
        "B@example.com",
    )

    single = SmtpSettings(
        **base_kwargs,
        orders_notify_emails="one@example.com",
        _env_file=(),
    )
    assert single.orders_notify_emails == ("one@example.com",)

    for bad_value in (
        "Цех <a@example.com>",
        "<a@example.com>",
        "foo@bar",
        "a @example.com",
        "a@example.com\r\nBcc:evil@example.com",
        "a@example.com\n",
        "a@.example.com",
        "a@example..com",
        '["valid@example.com", ""]',
        '["not-valid-json',
        '{"a": "b"}',
    ):
        with pytest.raises(ValidationError):
            SmtpSettings(
                **base_kwargs,
                orders_notify_emails=bad_value,
                _env_file=(),
            )


def test_app_config_immutability(test_app_config: AppConfig) -> None:
    with pytest.raises(AttributeError, match="AppConfig is immutable"):
        test_app_config.django = None


def test_storage_settings_reads_storage_cache_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("STORAGE_CACHE_DIR", raising=False)
    cache_dir = tmp_path / "custom_cache"
    env_file = tmp_path / ".env"
    env_file.write_text(f"STORAGE_CACHE_DIR={cache_dir}\n", encoding="utf-8")

    storage = StorageSettings(_env_file=(env_file,))
    assert storage.cache_dir == cache_dir


def test_catalog_settings_validates_limits_and_filename() -> None:
    with pytest.raises(ValidationError, match="CATALOG_MAX_UNCOMPRESSED_BYTES"):
        CatalogSettings(
            max_upload_bytes=2048,
            max_uncompressed_bytes=1024,
            _env_file=(),
        )

    equal_limits = CatalogSettings(
        max_upload_bytes=1024,
        max_uncompressed_bytes=1024,
        _env_file=(),
    )
    assert equal_limits.max_upload_bytes == 1024

    for bad_name in ("../price.xlsx", "..", ".", "price.csv", "/abs/price.xlsx"):
        with pytest.raises(ValidationError):
            CatalogSettings(price_filename=bad_name, _env_file=())


def test_app_config_base_dir_isolation_preserves_env_override(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    test_app_config: AppConfig,
) -> None:
    for var in ("STORAGE_CACHE_DIR", "EXCHANGE_BASE_DIR", "CATALOG_TEMPLATE_PATH"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("APP_ENV", "development")

    isolated = AppConfig(
        base_dir=tmp_path,
        django=test_app_config.django,
        db=test_app_config.db,
        redis=test_app_config.redis,
        security=test_app_config.security,
        captcha=test_app_config.captcha,
        smtp=test_app_config.smtp,
    )
    assert isolated.storage.cache_dir == tmp_path / "cache"
    assert isolated.exchange.base_dir == tmp_path / "exchange"
    assert (
        isolated.catalog.template_path
        == tmp_path / "assets" / "templates_xlsx" / "price_master_template.xlsx"
    )

    custom_cache = tmp_path / "env_cache"
    (tmp_path / ".env").write_text(
        f"STORAGE_CACHE_DIR={custom_cache}\n", encoding="utf-8"
    )
    overridden = AppConfig(
        base_dir=tmp_path,
        django=test_app_config.django,
        db=test_app_config.db,
        redis=test_app_config.redis,
        security=test_app_config.security,
        captcha=test_app_config.captcha,
        smtp=test_app_config.smtp,
    )
    assert overridden.storage.cache_dir == custom_cache