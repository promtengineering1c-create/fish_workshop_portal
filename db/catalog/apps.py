"""
Конфигурация Django-приложения db.catalog.
"""

from django.apps import AppConfig


class CatalogConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "db.catalog"
    label = "catalog"
    verbose_name = "Каталог"