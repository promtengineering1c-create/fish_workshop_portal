"""Явная регистрация моделей в WorkshopAdminSite (без admin.autodiscover)."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from django.contrib.auth.admin import GroupAdmin
from django.contrib.auth.models import Group

from backoffice.apiclient import ApiClientAdmin
from backoffice.orders import OrderAdmin
from backoffice.catalog import ProductAdmin
from backoffice.exchange import (
    ExchangeInboundPacketAdmin,
    ExchangeOutboxEventAdmin,
)
from backoffice.site import WorkshopAdminSite
from backoffice.tasks import BackgroundTaskAdmin
from backoffice.users import UserAdmin
from db.apiclient.models import ApiClient
from db.catalog.models import Product
from db.exchange.models import ExchangeInboundPacket, ExchangeOutboxEvent
from db.orders.models import Order
from db.tasks.models import BackgroundTask
from db.users.models import User

if TYPE_CHECKING:
    from services.account_service import AccountService
    from services.apiclient_service import ApiClientService
    from services.catalog_service import CatalogService
    from services.order_service import OrderService


def build_admin_site(
    *,
    catalog_service_factory: Callable[[], CatalogService] | None = None,
    account_service_factory: Callable[[], AccountService] | None = None,
    order_service_factory: Callable[[], OrderService] | None = None,
    api_client_service_factory: Callable[[], ApiClientService] | None = None,
    name: str = "admin",
) -> WorkshopAdminSite:
    """Собирает новый экземпляр WorkshopAdminSite со всеми зарегистрированными моделями."""
    site = WorkshopAdminSite(
        catalog_service_factory=catalog_service_factory,
        account_service_factory=account_service_factory,
        order_service_factory=order_service_factory,
        api_client_service_factory=api_client_service_factory,
        name=name,
    )
    site.register(Group, GroupAdmin)
    site.register(User, UserAdmin)
    site.register(Product, ProductAdmin)
    site.register(Order, OrderAdmin)
    site.register(BackgroundTask, BackgroundTaskAdmin)
    site.register(ApiClient, ApiClientAdmin)
    site.register(ExchangeInboundPacket, ExchangeInboundPacketAdmin)
    site.register(ExchangeOutboxEvent, ExchangeOutboxEventAdmin)
    return site