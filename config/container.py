"""
Легковесный DI-контейнер для сборки сервисов с внедрением конкретных реализаций
репозиториев, хранилища, парсеров, рендерера, капчи и шлюзов из настроек AppConfig.
"""

from functools import lru_cache

from django.conf import settings
import openpyxl.xml

from cli.handlers import build_task_handlers
from cli.worker_runner import WorkerRunner
from core.interfaces import (
    ICaptchaProvider,
    ICatalogXlsxParser,
    IMailer,
    IRateLimiter,
    IStorage,
    IXlsxRenderer,
)
from db.catalog.repositories import CatalogRepository
from db.tasks.repositories import TaskRepository
from integrations.captcha.stub import StubCaptchaProvider
from integrations.captcha.yandex import YandexSmartCaptchaProvider
from integrations.mailer.smtp_client import SmtpMailer
from integrations.rate_limit.redis_limiter import RedisRateLimiter
from integrations.storage.local_fs import LocalFileSystemStorage
from integrations.xlsx.openpyxl_parser import OpenpyxlCatalogParser
from integrations.xlsx.openpyxl_renderer import OpenpyxlPriceRenderer
from services.catalog_service import CatalogService
from services.xlsx_generator import XlsxPriceGenerator


def _assert_openpyxl_security_invariant() -> None:
    if openpyxl.xml.LXML or not openpyxl.xml.DEFUSEDXML:
        raise RuntimeError(
            "Нарушен инвариант безопасности XLSX (ADR-001): "
            "требуется defusedxml без lxml "
            f"(DEFUSEDXML={openpyxl.xml.DEFUSEDXML}, LXML={openpyxl.xml.LXML})."
        )


@lru_cache(maxsize=1)
def get_storage() -> IStorage:
    return LocalFileSystemStorage(base_path=settings.STORAGE_CACHE_DIR)


@lru_cache(maxsize=1)
def get_catalog_xlsx_parser() -> ICatalogXlsxParser:
    _assert_openpyxl_security_invariant()
    return OpenpyxlCatalogParser(
        max_uncompressed_bytes=settings.CATALOG_XLSX_MAX_UNCOMPRESSED_BYTES,
    )

@lru_cache(maxsize=1)
def get_xlsx_renderer() -> IXlsxRenderer:
    _assert_openpyxl_security_invariant()
    return OpenpyxlPriceRenderer(template_path=settings.PRICE_TEMPLATE_PATH)


@lru_cache(maxsize=1)
def get_catalog_repository() -> CatalogRepository:
    return CatalogRepository()


@lru_cache(maxsize=1)
def get_xlsx_price_generator() -> XlsxPriceGenerator:
    return XlsxPriceGenerator(
        repository=get_catalog_repository(),
        renderer=get_xlsx_renderer(),
        storage=get_storage(),
        price_filename=settings.PRICE_XLSX_FILENAME,
    )


@lru_cache(maxsize=1)
def get_catalog_service() -> CatalogService:
    return CatalogService(
        repository=get_catalog_repository(),
        parser=get_catalog_xlsx_parser(),
        price_generator=get_xlsx_price_generator(),
        max_upload_bytes=settings.CATALOG_XLSX_MAX_UPLOAD_BYTES,
    )


@lru_cache(maxsize=1)
def get_rate_limiter() -> IRateLimiter:
    return RedisRateLimiter(
        redis_url=settings.REDIS_URL,
        default_limit=settings.SECURITY_RATE_LIMIT_PER_MINUTE,
        socket_connect_timeout=settings.REDIS_SOCKET_CONNECT_TIMEOUT,
        socket_timeout=settings.REDIS_SOCKET_TIMEOUT,
    )


@lru_cache(maxsize=1)
def get_captcha_provider() -> ICaptchaProvider:
    if settings.CAPTCHA_PROVIDER == "yandex":
        return YandexSmartCaptchaProvider(
            secret_key=settings.CAPTCHA_SECRET_KEY,
            verify_url=settings.CAPTCHA_VERIFY_URL,
            timeout=settings.CAPTCHA_TIMEOUT,
            connect_timeout=settings.CAPTCHA_CONNECT_TIMEOUT,
        )
    if settings.CAPTCHA_PROVIDER == "stub":
        return StubCaptchaProvider()
    raise ValueError(f"Unsupported CAPTCHA_PROVIDER: {settings.CAPTCHA_PROVIDER!r}")


@lru_cache(maxsize=1)
def get_mailer() -> IMailer:
    return SmtpMailer(
        host=settings.SMTP_HOST,
        port=settings.SMTP_PORT,
        default_from=settings.SMTP_DEFAULT_FROM,
        user=settings.SMTP_USER,
        password=settings.SMTP_PASSWORD,
        use_tls=settings.SMTP_USE_TLS,
        use_ssl=settings.SMTP_USE_SSL,
        timeout=settings.SMTP_TIMEOUT,
    )


@lru_cache(maxsize=1)
def get_task_repository() -> TaskRepository:
    return TaskRepository(default_max_attempts=settings.WORKER_MAX_ATTEMPTS)


def get_worker_runner() -> WorkerRunner:
    """Возвращает новый экземпляр раннера со свежим threading.Event (не кэшируется)."""
    return WorkerRunner(
        repository=get_task_repository(),
        handlers=build_task_handlers(),
        poll_interval=settings.WORKER_POLL_INTERVAL,
        lease_timeout_seconds=settings.WORKER_LEASE_TIMEOUT_SECONDS,
        backoff_base_seconds=settings.WORKER_BACKOFF_BASE_SECONDS,
        backoff_max_seconds=settings.WORKER_BACKOFF_MAX_SECONDS,
        heartbeat_path=settings.WORKER_HEARTBEAT_PATH,
    )


# TBD(depends: stages 6 & 10 adapters): factory functions for IExchangeGateway, IChannelAdapter