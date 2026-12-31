"""
Легковесный DI-контейнер для сборки сервисов с внедрением конкретных реализаций
репозиториев, хранилища, парсеров, рендерера, капчи и шлюзов из настроек AppConfig.
"""

from functools import lru_cache

from django.conf import settings
import openpyxl.xml

from cli.handlers import build_task_handlers
from cli.worker_runner import WorkerRunner
from core.dto import OrderNotificationConfig
from core.interfaces import (
    ICaptchaProvider,
    ICatalogXlsxParser,
    ILoginLockout,
    IMailer,
    IOrderFactXlsxParser,
    IOrderXlsxRenderer,
    IRateLimiter,
    IStorage,
    IXlsxRenderer,
)
from db.apiclient.repositories import ApiClientRepository
from db.catalog.repositories import CatalogRepository
from db.exchange.repositories import ExchangeRepository
from db.orders.repositories import OrderRepository
from db.tasks.repositories import TaskRepository
from db.users.repositories import ActionTokenRepository, UserRepository
from integrations.captcha.stub import StubCaptchaProvider
from integrations.captcha.yandex import YandexSmartCaptchaProvider
from integrations.mailer.smtp_client import SmtpMailer
from integrations.rate_limit.redis_limiter import RedisRateLimiter
from integrations.rate_limit.redis_login_lockout import RedisLoginLockout
from integrations.storage.local_fs import LocalFileSystemStorage
from integrations.xlsx.openpyxl_order_parser import OpenpyxlOrderFactParser
from integrations.xlsx.openpyxl_order_renderer import OpenpyxlOrderRenderer
from integrations.xlsx.openpyxl_parser import OpenpyxlCatalogParser
from integrations.xlsx.openpyxl_renderer import OpenpyxlPriceRenderer
from services.account_service import AccountService
from services.apiclient_service import ApiClientService
from services.catalog_service import CatalogService
from services.exchange.handlers import build_exchange_handlers
from services.exchange.processor import ExchangeProcessor
from services.order_service import OrderService
from services.xlsx_generator import XlsxPriceGenerator


def _assert_openpyxl_security_invariant() -> None:
    if openpyxl.xml.LXML or not openpyxl.xml.DEFUSEDXML:
        raise RuntimeError(
            "Нарушен инвариант безопасности XLSX (ADR-001): "
            "требуется defusedxml без lxml "
            f"(DEFUSEDXML={openpyxl.xml.DEFUSEDXML}, LXML={openpyxl.xml.LXML})."
        )


def _read_order_notification_config() -> OrderNotificationConfig:
    return OrderNotificationConfig(
        orders_notify_emails=tuple(settings.SMTP_ORDERS_NOTIFY_EMAILS),
        confirmed_email_attach_xlsx=bool(
            settings.SMTP_ORDERS_CONFIRMED_EMAIL_ATTACH_XLSX
        ),
        notify_client_on_needs_confirmation=bool(
            settings.SMTP_ORDERS_NOTIFY_CLIENT_ON_NEEDS_CONFIRMATION
        ),
        notify_client_on_confirmed=bool(
            settings.SMTP_ORDERS_NOTIFY_CLIENT_ON_CONFIRMED
        ),
        notify_client_on_ready=bool(settings.SMTP_ORDERS_NOTIFY_CLIENT_ON_READY),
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
def get_order_xlsx_renderer() -> IOrderXlsxRenderer:
    _assert_openpyxl_security_invariant()
    return OpenpyxlOrderRenderer(template_path=settings.ORDER_TEMPLATE_PATH)


@lru_cache(maxsize=1)
def get_order_fact_xlsx_parser() -> IOrderFactXlsxParser:
    _assert_openpyxl_security_invariant()
    return OpenpyxlOrderFactParser(
        max_uncompressed_bytes=settings.CATALOG_XLSX_MAX_UNCOMPRESSED_BYTES,
    )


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
def get_login_lockout() -> ILoginLockout:
    return RedisLoginLockout(
        redis_url=settings.REDIS_URL,
        max_failed_attempts=settings.SECURITY_LOGIN_MAX_FAILED_ATTEMPTS,
        lockout_seconds=settings.SECURITY_LOGIN_LOCKOUT_SECONDS,
        attempt_window_seconds=settings.SECURITY_LOGIN_ATTEMPT_WINDOW_SECONDS,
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


@lru_cache(maxsize=1)
def get_user_repository() -> UserRepository:
    return UserRepository()


@lru_cache(maxsize=1)
def get_action_token_repository() -> ActionTokenRepository:
    return ActionTokenRepository()


@lru_cache(maxsize=1)
def get_api_client_repository() -> ApiClientRepository:
    return ApiClientRepository()


@lru_cache(maxsize=1)
def get_api_client_service() -> ApiClientService:
    return ApiClientService(
        repository=get_api_client_repository(),
        secret_pepper=settings.SECURITY_API_CLIENT_SECRET_PEPPER,
        secret_bytes=settings.SECURITY_API_CLIENT_SECRET_BYTES,
        last_used_throttle_seconds=settings.SECURITY_API_CLIENT_LAST_USED_THROTTLE_SECONDS,
    )


@lru_cache(maxsize=1)
def get_exchange_repository() -> ExchangeRepository:
    return ExchangeRepository()


@lru_cache(maxsize=1)
def get_order_repository() -> OrderRepository:
    return OrderRepository()


@lru_cache(maxsize=1)
def get_order_service() -> OrderService:
    return OrderService(
        order_repository=get_order_repository(),
        catalog_repository=get_catalog_repository(),
        user_repository=get_user_repository(),
        xlsx_renderer=get_order_xlsx_renderer(),
        fact_xlsx_parser=get_order_fact_xlsx_parser(),
        max_upload_bytes=settings.CATALOG_XLSX_MAX_UPLOAD_BYTES,
        task_repository=get_task_repository(),
        notification_config_provider=_read_order_notification_config,
    )


@lru_cache(maxsize=1)
def get_account_service() -> AccountService:
    return AccountService(
        user_repository=get_user_repository(),
        token_repository=get_action_token_repository(),
        task_repository=get_task_repository(),
        exchange_repository=get_exchange_repository(),
        otp_secret=settings.SECRET_KEY,
        public_base_url=settings.PUBLIC_BASE_URL,
        otp_ttl_seconds=settings.SECURITY_OTP_TTL_SECONDS,
        otp_max_attempts=settings.SECURITY_OTP_MAX_ATTEMPTS,
        otp_resend_cooldown_seconds=settings.SECURITY_OTP_RESEND_COOLDOWN_SECONDS,
        password_reset_ttl_seconds=settings.SECURITY_PASSWORD_RESET_TTL_SECONDS,
        unverified_user_ttl_seconds=settings.SECURITY_UNVERIFIED_USER_TTL_SECONDS,
    )


@lru_cache(maxsize=1)
def get_exchange_processor() -> ExchangeProcessor:
    return ExchangeProcessor(
        exchange_repository=get_exchange_repository(),
        handlers=build_exchange_handlers(account_service=get_account_service()),
    )


def get_worker_runner() -> WorkerRunner:
    """Возвращает новый экземпляр раннера со свежим threading.Event (не кэшируется)."""
    return WorkerRunner(
        repository=get_task_repository(),
        handlers=build_task_handlers(
            mailer=get_mailer(),
            order_service=get_order_service(),
            public_base_url=settings.PUBLIC_BASE_URL,
            order_notification_config_provider=_read_order_notification_config,
        ),
        poll_interval=settings.WORKER_POLL_INTERVAL,
        lease_timeout_seconds=settings.WORKER_LEASE_TIMEOUT_SECONDS,
        backoff_base_seconds=settings.WORKER_BACKOFF_BASE_SECONDS,
        backoff_max_seconds=settings.WORKER_BACKOFF_MAX_SECONDS,
        heartbeat_path=settings.WORKER_HEARTBEAT_PATH,
    )


def clear_caches() -> None:
    """Сбрасывает кэш всех @lru_cache-фабрик, объявленных в этом модуле."""
    for obj in globals().values():
        if getattr(obj, "__module__", None) != __name__:
            continue
        cache_clear = getattr(obj, "cache_clear", None)
        if callable(cache_clear):
            cache_clear()

# TBD(depends: stage 12 adapters): factory functions for IChannelAdapter