"""
Регистрация плоского каталога Product в Django Admin:
- read-only просмотр списка и карточек (ручные правки запрещены, т.к. replace_all()
  перезаписывает таблицу целиком);
- кастомный маршрут import-xlsx/ для ручной загрузки слепка .xlsx (основной канал
  на Этапах 2–11, аварийный admin-fallback с Этапа 12, ADR-001).
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from django import forms
from django.conf import settings
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import UploadedFile
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.urls import URLPattern, path

from backoffice.site import WorkshopAdminSite
from core.exceptions import (
    CatalogFileTooLargeError,
    CatalogParseError,
    CatalogValidationError,
    EmptyCatalogError,
    PriceRenderError,
    RowError,
)
from db.catalog.models import Product

logger = logging.getLogger(__name__)

_MAX_DISPLAY_ERRORS = 50
_MAX_DISPLAY_WARNINGS = 10


def _format_row_error(row: int | None, message: str) -> str:
    return f"Строка {row}: {message}" if row is not None else message


def _format_limit_mb(limit_bytes: int) -> str:
    mb = limit_bytes / (1024 * 1024)
    return f"{mb:g} МБ"


class CatalogImportForm(forms.Form):
    """Форма загрузки слепка прайс-листа .xlsx в Django Admin."""

    file = forms.FileField(
        label="Файл прайс-листа (.xlsx)",
        widget=forms.FileInput(
            attrs={
                "accept": ".xlsx,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            }
        ),
    )

    def clean_file(self) -> UploadedFile:
        uploaded: UploadedFile = self.cleaned_data["file"]

        if Path(uploaded.name).suffix.lower() != ".xlsx":
            raise forms.ValidationError(
                "Допускаются только файлы с расширением .xlsx."
            )

        # Ранняя UX-проверка размера до вызова сервиса; независимый инвариант
        # по seek/tell сохраняется в CatalogService.import_from_xlsx() для не-админских вызовов.
        max_bytes: int = settings.CATALOG_XLSX_MAX_UPLOAD_BYTES
        if uploaded.size is not None and uploaded.size > max_bytes:
            raise forms.ValidationError(
                f"Размер файла превышает допустимый лимит ({_format_limit_mb(max_bytes)})."
            )

        return uploaded


class ProductAdmin(admin.ModelAdmin):
    admin_site: WorkshopAdminSite

    list_display = (
        "sort_order",
        "category",
        "sku",
        "name",
        "unit",
        "price",
        "price_date",
    )
    list_filter = ("category", "price_date", "unit")
    search_fields = ("sku", "name", "category")
    ordering = ("sort_order", "id")
    readonly_fields = ("created_at", "updated_at")
    change_list_template = "admin/catalog/product/change_list.html"

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(
        self, request: HttpRequest, obj: Product | None = None
    ) -> bool:
        return False

    def has_delete_permission(
        self, request: HttpRequest, obj: Product | None = None
    ) -> bool:
        return False

    def has_import_permission(self, request: HttpRequest) -> bool:
        return request.user.has_perm("catalog.import_product")

    def changelist_view(
        self,
        request: HttpRequest,
        extra_context: dict[str, Any] | None = None,
    ) -> HttpResponse:
        context = dict(extra_context or {})
        context["has_import_permission"] = self.has_import_permission(request)
        return super().changelist_view(request, extra_context=context)

    def get_urls(self) -> list[URLPattern]:
        custom_urls = [
            path(
                "import-xlsx/",
                self.admin_site.admin_view(self.import_xlsx_view),
                name="catalog_product_import_xlsx",
            ),
        ]
        return custom_urls + super().get_urls()

    def import_xlsx_view(self, request: HttpRequest) -> HttpResponse:
        if not self.has_import_permission(request):
            raise PermissionDenied

        row_errors: tuple[RowError, ...] = ()
        remaining_errors = 0
        actor = getattr(request.user, "email", "") or request.user.get_username()

        if request.method == "POST":
            form = CatalogImportForm(request.POST, request.FILES)
            if form.is_valid():
                uploaded: UploadedFile = form.cleaned_data["file"]
                try:
                    result = self.admin_site.catalog_service.import_from_xlsx(uploaded.file)
                except (CatalogFileTooLargeError, EmptyCatalogError) as exc:
                    logger.warning(
                        "Admin XLSX import rejected (%s) by %s: %s",
                        type(exc).__name__,
                        actor,
                        exc,
                    )
                    form.add_error("file", str(exc))
                except (PriceRenderError, OSError) as exc:
                    logger.exception(
                        "Admin XLSX import aborted during price.xlsx generation/save by %s",
                        actor,
                    )
                    form.add_error(
                        None,
                        "Не удалось сформировать или сохранить файл прайс-листа (.xlsx); "
                        f"изменения каталога отменены. Детали: {exc}",
                    )    
                except (CatalogParseError, CatalogValidationError) as exc:
                    logger.warning(
                        "Admin XLSX import failed (%s, %d error(s)) by %s: %s",
                        type(exc).__name__,
                        len(exc.errors),
                        actor,
                        "; ".join(
                            _format_row_error(row, msg) for row, msg in exc.errors
                        ),
                    )
                    row_errors = exc.errors[:_MAX_DISPLAY_ERRORS]
                    remaining_errors = max(
                        0, len(exc.errors) - _MAX_DISPLAY_ERRORS
                    )
                else:
                    logger.info(
                        "Admin XLSX import succeeded by %s: imported=%d, "
                        "actual_date=%s, warnings=%d",
                        actor,
                        result.imported_count,
                        result.actual_date.isoformat(),
                        len(result.warnings),
                    )
                    messages.success(
                        request,
                        f"Импортировано позиций: {result.imported_count}. "
                        "Файл прайс-листа (.xlsx) обновлён. "
                        f"Дата актуальности прайса: {result.actual_date.isoformat()}.",
                    )

                    if result.warnings:
                        logger.warning(
                            "Admin XLSX import warnings (%d) by %s: %s",
                            len(result.warnings),
                            actor,
                            "; ".join(
                                _format_row_error(row, msg)
                                for row, msg in result.warnings
                            ),
                        )
                        displayed = [
                            _format_row_error(row, msg)
                            for row, msg in result.warnings[:_MAX_DISPLAY_WARNINGS]
                        ]
                        extra = len(result.warnings) - _MAX_DISPLAY_WARNINGS
                        suffix = (
                            f" (и ещё {extra}; полный список в логах сервера)"
                            if extra > 0
                            else ""
                        )
                        messages.warning(
                            request,
                            "Предупреждения при импорте: "
                            + "; ".join(displayed)
                            + suffix,
                        )

                    if self.has_view_permission(request):
                        return redirect("admin:catalog_product_changelist")
                    return redirect("admin:catalog_product_import_xlsx")
        else:
            form = CatalogImportForm()

        context = {
            **self.admin_site.each_context(request),
            "title": "Импорт прайс-листа из .xlsx",
            "opts": self.model._meta,
            "form": form,
            "row_errors": row_errors,
            "remaining_errors": remaining_errors,
            "max_upload_limit": _format_limit_mb(
                settings.CATALOG_XLSX_MAX_UPLOAD_BYTES
            ),
            "has_view_permission": self.has_view_permission(request),
        }
        return render(
            request,
            "admin/catalog/product/import_xlsx.html",
            context,
        )