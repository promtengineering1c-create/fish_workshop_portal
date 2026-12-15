"""
Конфигурация Django-приложения db.orders (модели B2C-заявок).
"""

from __future__ import annotations

from django.apps import AppConfig


class OrdersConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "db.orders"
    label = "orders"
    verbose_name = "Заявки B2C"