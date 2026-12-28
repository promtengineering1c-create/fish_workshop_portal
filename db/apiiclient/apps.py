"""Конфигурация Django-приложения сервисных API-клиентов (db.apiclient)."""

from __future__ import annotations

from django.apps import AppConfig


class ApiClientConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "db.apiclient"
    label = "apiclient"
    verbose_name = "API-клиенты"
