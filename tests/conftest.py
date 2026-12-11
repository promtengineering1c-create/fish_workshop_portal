"""
Фикстуры pytest: тестовый контейнер зависимостей со StubCaptchaProvider, временным хранилищем и тестовой БД.
"""

from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr

from config.container import (
    get_captcha_provider,
    get_catalog_repository,
    get_catalog_service,
    get_catalog_xlsx_parser,
    get_exchange_processor,
    get_exchange_repository,
    get_mailer,
    get_rate_limiter,
    get_storage,
    get_task_repository,
    get_user_repository,
    get_xlsx_price_generator,
    get_xlsx_renderer,
)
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
)
from core.interfaces import IStorage
from integrations.storage.local_fs import LocalFileSystemStorage


@pytest.fixture(autouse=True)
def reset_container_cache(settings: Any, tmp_path: Path) -> Generator[None, None, None]:
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    settings.STORAGE_CACHE_DIR = cache_dir
    static_dir = tmp_path / "staticfiles"
    static_dir.mkdir(parents=True, exist_ok=True)
    settings.STATIC_ROOT = static_dir

    factories = (
        get_storage,
        get_catalog_xlsx_parser,
        get_xlsx_renderer,
        get_catalog_repository,
        get_catalog_service,
        get_xlsx_price_generator,
        get_rate_limiter,
        get_captcha_provider,
        get_mailer,
        get_task_repository,
        get_user_repository,
        get_action_token_repository,
        get_exchange_repository,
        get_account_service,
        get_exchange_processor,
   )
    for factory in factories:
        factory.cache_clear()
    yield
    for factory in factories:
        factory.cache_clear()


@pytest.fixture
def isolated_storage_dir(tmp_path: Path) -> Path:
    storage_path = tmp_path / "storage"
    storage_path.mkdir(parents=True, exist_ok=True)
    return storage_path


@pytest.fixture
def test_storage(isolated_storage_dir: Path) -> IStorage:
    return LocalFileSystemStorage(base_path=isolated_storage_dir)


@pytest.fixture
def test_app_config(tmp_path: Path) -> AppConfig:
    return AppConfig(
        base_dir=tmp_path,
        django=DjangoSettings(
            secret_key=SecretStr("test-secret-key-for-testing-only-12345"),
            debug=True,
            allowed_hosts=["testserver", "localhost"],
            public_base_url="http://testserver",
            _env_file=(),
        ),
        db=DatabaseSettings(
            host="localhost",
            port=5432,
            name="test_db",
            user="test_user",
            password=SecretStr("test_password"),
            _env_file=(),
        ),
        redis=RedisSettings(
            url="redis://localhost:6379/0",
            _env_file=(),
        ),
        security=SecuritySettings(
            api_token=SecretStr("test-bearer-token-for-testing-only-1234567890"),
            rate_limit_per_minute=100,
            _env_file=(),
        ),
        exchange=ExchangeSettings(
            base_dir=tmp_path / "exchange",
            node_1c="1C",
            node_web="WEB",
            poll_interval=1,
            _env_file=(),
        ),
        captcha=CaptchaSettings(
            provider="stub",
            _env_file=(),
        ),
        smtp=SmtpSettings(
            host="localhost",
            port=1025,
            user="test_mailer",
            password=SecretStr("test_smtp_password"),
            use_tls=False,
            use_ssl=False,
            default_from="noreply@test.local",
            _env_file=(),
        ),
        storage=StorageSettings(
            cache_dir=tmp_path / "cache",
            _env_file=(),
        ),
        catalog=CatalogSettings(
            template_path=tmp_path
            / "assets"
            / "templates_xlsx"
            / "price_master_template.xlsx",
            _env_file=(),
        ),
    )

