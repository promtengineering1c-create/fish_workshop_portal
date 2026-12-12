"""Явный AdminSite с DI-фабриками прикладных сервисов (без autodiscover и Service Locator)."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from django.contrib import admin

if TYPE_CHECKING:
    from services.account_service import AccountService
    from services.catalog_service import CatalogService


class WorkshopAdminSite(admin.AdminSite):
    """Изолированный AdminSite с явным внедрением фабрик сервисов из Composition Root."""

    def __init__(
        self,
        *,
        catalog_service_factory: Callable[[], CatalogService] | None = None,
        account_service_factory: Callable[[], AccountService] | None = None,
        name: str = "admin",
    ) -> None:
        super().__init__(name=name)
        self._catalog_service_factory = catalog_service_factory
        self._account_service_factory = account_service_factory

    @property
    def catalog_service(self) -> CatalogService:
        if self._catalog_service_factory is None:
            raise RuntimeError("catalog_service_factory is not configured on WorkshopAdminSite")
        return self._catalog_service_factory()

    @property
    def account_service(self) -> AccountService:
        if self._account_service_factory is None:
            raise RuntimeError("account_service_factory is not configured on WorkshopAdminSite")
        return self._account_service_factory()