"""Модель персистентной очереди фоновых задач BackgroundTask (ADR-004)."""

from __future__ import annotations

from django.db import models
from django.utils import timezone

from core.models import TimeStampedModel


class TaskStatus(models.TextChoices):
    PENDING = "PENDING", "Ожидает"
    PROCESSING = "PROCESSING", "В обработке"
    DONE = "DONE", "Выполнена"
    FAILED = "FAILED", "Ошибка"


class BackgroundTask(TimeStampedModel):
    """
    Задача фоновой очереди в PostgreSQL с механизмом аренды (locked_until),
    версией контракта полезной нагрузки (schema_version) и контролем попыток.
    """

    task_type = models.CharField(max_length=64)
    schema_version = models.PositiveSmallIntegerField(default=1)
    status = models.CharField(
        max_length=16,
        choices=TaskStatus.choices,
        default=TaskStatus.PENDING,
    )
    payload = models.JSONField(default=dict)
    result = models.JSONField(null=True, blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    max_attempts = models.PositiveSmallIntegerField(default=5)
    next_run_at = models.DateTimeField(default=timezone.now)
    locked_until = models.DateTimeField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    last_error_class = models.CharField(max_length=64, blank=True, default="")
    last_error = models.TextField(blank=True, default="")

    class Meta:
        verbose_name = "Фоновая задача"
        verbose_name_plural = "Фоновые задачи"
        indexes = [
            models.Index(
                fields=["next_run_at", "id"],
                condition=models.Q(status=TaskStatus.PENDING),
                name="idx_bgtask_pending_poll",
            ),
            models.Index(
                fields=["locked_until", "id"],
                condition=models.Q(status=TaskStatus.PROCESSING),
                name="idx_bgtask_lease_reap",
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(attempts__lte=models.F("max_attempts")),
                name="chk_bgtask_attempts_lte_max",
            ),
            models.CheckConstraint(
                condition=models.Q(max_attempts__gte=1),
                name="chk_bgtask_max_attempts_gte_1",
            ),
            models.CheckConstraint(
                condition=models.Q(schema_version__gte=1),
                name="chk_bgtask_schema_ver_gte_1",
            ),
        ]

    def __str__(self) -> str:
        return f"#{self.pk} {self.task_type}@v{self.schema_version} [{self.status}]"