"""Явный AdminSite с DI-фабриками прикладных сервисов (без autodiscover и Service Locator)."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from django.contrib import admin

if TYPE_CHECKING:
    from services.account_service import AccountService
    from services.apiclient_service import ApiClientService
    from services.catalog_service import CatalogService
    from services.order_service import OrderService


class WorkshopAdminSite(admin.AdminSite):
    """Изолированный AdminSite с явным внедрением фабрик сервисов из Composition Root."""

    def __init__(
        self,
        *,
        catalog_service_factory: Callable[[], CatalogService] | None = None,
        account_service_factory: Callable[[], AccountService] | None = None,
        order_service_factory: Callable[[], OrderService] | None = None,
        api_client_service_factory: Callable[[], ApiClientService] | None = None,
        name: str = "admin",
    ) -> None:
        super().__init__(name=name)
        self._catalog_service_factory = catalog_service_factory
        self._account_service_factory = account_service_factory
        self._order_service_factory = order_service_factory
        self._api_client_service_factory = api_client_service_factory   

    @property
    def catalog_service(self) -> CatalogService:
        if self._catalog_service_factory is None:
            raise RuntimeError("catalog_service_factory is not configured on WorkshopAdminSite")
        return self._catalog_service_factory()

    @property
    def api_client_service(self) -> ApiClientService:
        if self._api_client_service_factory is None:
            raise RuntimeError("api_client_service_factory is not configured on WorkshopAdminSite")
        return self._api_client_service_factory()    

    @property
    def account_service(self) -> AccountService:
        if self._account_service_factory is None:
            raise RuntimeError("account_service_factory is not configured on WorkshopAdminSite")
        return self._account_service_factory()

    @property
    def order_service(self) -> OrderService:
        if self._order_service_factory is None:
            raise RuntimeError("order_service_factory is not configured on WorkshopAdminSite")
        return self._order_service_factory()