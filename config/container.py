"""
Легковесный DI-контейнер для сборки сервисов с внедрением конкретных реализаций
репозиториев, хранилища, парсеров, рендерера, капчи и шлюзов из настроек AppConfig.
"""

from functools import lru_cache

from django.conf import settings
import openpyxl.xml

from core.interfaces import ICatalogXlsxParser, IStorage, IXlsxRenderer
from db.catalog.repositories import CatalogRepository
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


# TBD(depends: stages 4-7 adapters): factory functions for IXlsxRenderer, IRateLimiter, ICaptchaProvider, IMailer, IExchangeGateway