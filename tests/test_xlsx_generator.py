"""
Тесты XlsxPriceGenerator, транзакционной атомарности CatalogService.sync_catalog(),
CLI rebuild_price_xlsx и контроллера /price/download/.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import io
from pathlib import Path
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client, override_settings
from django.urls import reverse
import openpyxl
import pytest

from config.container import (
    get_catalog_repository,
    get_catalog_service,
    get_storage,
    get_xlsx_price_generator,
)
from core.dto import CatalogItem, PriceDocument
from core.exceptions import EmptyCatalogError, PriceRenderError
from core.interfaces import IStorage, IXlsxRenderer
from db.catalog.models import Product
from db.catalog.repositories import CatalogRepository
from integrations.xlsx.openpyxl_parser import OpenpyxlCatalogParser
from services.catalog_service import CatalogService
from services.xlsx_generator import XlsxPriceGenerator


class _FailingRenderer(IXlsxRenderer):
    def render(self, document: PriceDocument) -> bytes:
        raise PriceRenderError("Сбой шаблона")


class _FailingSaveStorage(IStorage):
    def save(self, key: str, data: bytes) -> None:
        raise OSError("Диск переполнен")

    def load(self, key: str) -> bytes:
        raise FileNotFoundError(key)

    def delete(self, key: str) -> None:
        pass

    def exists(self, key: str) -> bool:
        return False


def _sample_items() -> list[CatalogItem]:
    return [
        CatalogItem(
            price_date=date(2026, 12, 7),
            category="Копчёная",
            sku="SKU-1",
            name="Скумбрия х/к",
            unit="кг",
            price=Decimal("450.00"),
        ),
        CatalogItem(
            price_date=date(2026, 12, 7),
            category="",
            sku="SKU-2",
            name="Соус",
            unit="шт",
            price=Decimal("90.00"),
        ),
    ]


@pytest.mark.django_db
def test_sync_catalog_builds_and_publishes_price_xlsx(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache"
    with override_settings(STORAGE_CACHE_DIR=cache_dir):
        service = get_catalog_service()
        storage = get_storage()
        assert storage.exists("price.xlsx") is False

        result = service.sync_catalog(_sample_items())

        assert result.imported_count == 2
        assert storage.exists("price.xlsx") is True

        raw = storage.load("price.xlsx")
        wb = openpyxl.load_workbook(io.BytesIO(raw))
        try:
            ws = wb.active
            assert ws is not None
            assert ws["A4"].value == "Актуально на 07.12.2026"
            assert ws["A7"].value == "Копчёная"
            assert ws["A8"].value == "Скумбрия х/к"
            assert ws["A9"].value == "Прочее"
            assert ws["A10"].value == "Соус"
        finally:
            wb.close()


@pytest.mark.django_db
def test_sync_catalog_rolls_back_db_when_render_or_storage_fails(
    test_storage: IStorage,
) -> None:
    Product.objects.create(
        price_date=date(2026, 12, 1),
        category="Старое",
        sku="OLD-1",
        name="Старая позиция",
        unit="кг",
        price=Decimal("100.00"),
        sort_order=1,
    )
    repo = CatalogRepository()
    parser = OpenpyxlCatalogParser(max_uncompressed_bytes=1024 * 1024)

    # 1. Ошибка рендера до транзакции — БД не затронута
    gen_bad_render = XlsxPriceGenerator(
        repository=repo,
        renderer=_FailingRenderer(),
        storage=test_storage,
        price_filename="price.xlsx",
    )
    svc_bad_render = CatalogService(
        repository=repo,
        parser=parser,
        price_generator=gen_bad_render,
        max_upload_bytes=1024 * 1024,
    )
    with pytest.raises(PriceRenderError):
        svc_bad_render.sync_catalog(_sample_items())
    assert list(Product.objects.values_list("sku", flat=True)) == ["OLD-1"]

    # 2. Ошибка записи в storage внутри транзакции — откат БД
    gen_bad_storage = XlsxPriceGenerator(
        repository=repo,
        renderer=get_xlsx_price_generator()._renderer,
        storage=_FailingSaveStorage(),
        price_filename="price.xlsx",
    )
    svc_bad_storage = CatalogService(
        repository=repo,
        parser=parser,
        price_generator=gen_bad_storage,
        max_upload_bytes=1024 * 1024,
    )
    with pytest.raises(OSError):
        svc_bad_storage.sync_catalog(_sample_items())
    assert list(Product.objects.values_list("sku", flat=True)) == ["OLD-1"]


@pytest.mark.django_db
def test_rebuild_from_db_and_stale_guard(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache"
    with override_settings(STORAGE_CACHE_DIR=cache_dir):
        generator = get_xlsx_price_generator()
        with pytest.raises(EmptyCatalogError):
            generator.rebuild_from_db()

        Product.objects.create(
            price_date=date(2026, 12, 7),
            category="Солёная",
            sku="SKU-10",
            name="Сельдь",
            unit="кг",
            price=Decimal("320.00"),
            sort_order=1,
        )

        # Имитация конкурентного обновления каталога во время рендера
        repo = get_catalog_repository()
        with patch.object(repo, "get_max_id", return_value=999_999):
            assert generator.rebuild_from_db() is False
        assert get_storage().exists("price.xlsx") is False

        # Штатная пересборка через CLI
        call_command("rebuild_price_xlsx")
        assert get_storage().exists("price.xlsx") is True


@pytest.mark.django_db
def test_rebuild_price_xlsx_command_empty_db_raises_command_error(tmp_path: Path) -> None:
    with override_settings(STORAGE_CACHE_DIR=tmp_path / "cache"):
        with pytest.raises(CommandError):
            call_command("rebuild_price_xlsx")


@pytest.mark.django_db
def test_price_download_view_headers_and_404(tmp_path: Path, client: Client) -> None:
    cache_dir = tmp_path / "cache"
    url = reverse("web:price_download")

    with override_settings(STORAGE_CACHE_DIR=cache_dir):
        resp_missing = client.get(url)
        assert resp_missing.status_code == 404

        get_catalog_service().sync_catalog(_sample_items())

        resp = client.get(url)
        assert resp.status_code == 200
        assert (
            resp["Content-Type"]
            == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        assert resp["Cache-Control"] == "no-cache"
        assert "price_list.xlsx" in resp["Content-Disposition"]
        body = b"".join(resp.streaming_content)
        assert body.startswith(b"PK\x03\x04")