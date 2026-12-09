"""Конфигурация Django-приложения персистентной очереди фоновых задач."""

from django.apps import AppConfig


class TasksConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "db.tasks"
    label = "tasks"
    verbose_name = "Фоновые задачи"