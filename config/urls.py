"""
Корневой роутер URL: монтирование публичной витрины и контура авторизации/подписки (web), эндпоинта Django Ninja (/api/v1/exchange/) и административной панели.
"""

from django.urls import include, path

from api.routers import api
from backoffice.registry import build_admin_site
from config.container import (
    get_account_service,
    get_api_client_service,
    get_catalog_service,
    get_order_service,
)

admin_site = build_admin_site(
    catalog_service_factory=get_catalog_service,
    account_service_factory=get_account_service,
    order_service_factory=get_order_service,
    api_client_service_factory=get_api_client_service,
)

urlpatterns = [
    path("admin/", admin_site.urls),
    path("api/v1/", api.urls),
    path("", include("web.urls")),
]

