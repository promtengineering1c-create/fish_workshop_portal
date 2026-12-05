"""
Легковесный DI-контейнер для сборки сервисов с внедрением конкретных реализаций
репозиториев, хранилища, парсеров, капчи и шлюзов из настроек AppConfig.
"""

from functools import lru_cache

from django.conf import settings
import openpyxl.xml

from core.interfaces import ICatalogXlsxParser, IStorage
from db.catalog.repositories import CatalogRepository
from integrations.storage.local_fs import LocalFileSystemStorage
from integrations.xlsx.openpyxl_parser import OpenpyxlCatalogParser
from services.catalog_service import CatalogService


@lru_cache(maxsize=1)
def get_storage() -> IStorage:
    return LocalFileSystemStorage(base_path=settings.STORAGE_CACHE_DIR)


@lru_cache(maxsize=1)
def get_catalog_xlsx_parser() -> ICatalogXlsxParser:
    if openpyxl.xml.LXML or not openpyxl.xml.DEFUSEDXML:
        raise RuntimeError(
            "Нарушен инвариант безопасности XLSX (ADR-001): "
            "требуется defusedxml без lxml "
            f"(DEFUSEDXML={openpyxl.xml.DEFUSEDXML}, LXML={openpyxl.xml.LXML})."
        )
    return OpenpyxlCatalogParser(
        max_uncompressed_bytes=settings.CATALOG_XLSX_MAX_UNCOMPRESSED_BYTES,
    )

@lru_cache(maxsize=1)
def get_catalog_repository() -> CatalogRepository:
    return CatalogRepository()


@lru_cache(maxsize=1)
def get_catalog_service() -> CatalogService:
    return CatalogService(
        repository=get_catalog_repository(),
        parser=get_catalog_xlsx_parser(),
        max_upload_bytes=settings.CATALOG_XLSX_MAX_UPLOAD_BYTES,
    )


@lru_cache(maxsize=1)
def get_catalog_repository() -> CatalogRepository:
    return CatalogRepository()


@lru_cache(maxsize=1)
def get_catalog_service() -> CatalogService:
    return CatalogService(
        repository=get_catalog_repository(),
        parser=get_catalog_xlsx_parser(),
        max_upload_bytes=settings.CATALOG_XLSX_MAX_UPLOAD_BYTES,
    )


# TBD(depends: stages 4-7 adapters): factory functions for IXlsxRenderer, IRateLimiter, ICaptchaProvider, IMailer, IExchangeGateway