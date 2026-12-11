"""
Конфигурация Django-приложения db.exchange.
"""

from django.apps import AppConfig


class ExchangeConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "db.exchange"
    label = "exchange"
    verbose_name = "Обмен с 1С"

