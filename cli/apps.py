"""Конфигурация Django-приложения CLI и фонового воркера."""

from django.apps import AppConfig


class CliConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "cli"
    label = "cli"
    verbose_name = "CLI и фоновые процессы"