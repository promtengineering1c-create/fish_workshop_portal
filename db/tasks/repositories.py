"""
Репозиторий персистентной очереди фоновых задач (ADR-004).
Изолирует SQL-механику конкурентного захвата (SELECT FOR UPDATE SKIP LOCKED),
перехвата зависших задач по locked_until и оптимистичной фиксации результатов.
"""

from __future__ import annotations

from collections.abc import Collection
from datetime import datetime, timedelta
from functools import reduce
from operator import or_
from typing import Any

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from db.tasks.models import BackgroundTask, TaskStatus

_MAX_ERROR_CLASS_LEN = 64
REDACTED_PAYLOAD_KEY = "redacted"
REDACT_ON_FINISH_KEY = "redact_on_finish"


def _should_redact_payload(payload: Any) -> bool:
    return isinstance(payload, dict) and bool(payload.get(REDACT_ON_FINISH_KEY))


class TaskRepository:
    """Операции постановки, конкурентного захвата и фиксации состояния BackgroundTask."""

    def __init__(self, *, default_max_attempts: int = 5) -> None:
        if default_max_attempts < 1:
            raise ValueError("default_max_attempts must be >= 1")
        self._default_max_attempts = default_max_attempts

    def enqueue(
        self,
        task_type: str,
        payload: dict[str, Any],
        *,
        schema_version: int = 1,
        max_attempts: int | None = None,
        next_run_at: datetime | None = None,
    ) -> BackgroundTask:
        """Создаёт задачу в статусе PENDING. Может вызываться внутри внешней транзакции."""
        effective_max_attempts = (
            self._default_max_attempts if max_attempts is None else max_attempts
        )
        if effective_max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        if schema_version < 1:
            raise ValueError("schema_version must be >= 1")

        return BackgroundTask.objects.create(
            task_type=task_type,
            schema_version=schema_version,
            status=TaskStatus.PENDING,
            payload=payload,
            max_attempts=effective_max_attempts,
            next_run_at=next_run_at if next_run_at is not None else timezone.now(),
        )

    def fetch_and_lock(
        self,
        supported_tasks: Collection[tuple[str, int]],
        *,
        lease_timeout_seconds: int,
        now: datetime | None = None,
    ) -> BackgroundTask | None:
        """
        Захватывает в короткой транзакции одну доступную задачу из поддерживаемых
        пар (task_type, schema_version) через SELECT FOR UPDATE SKIP LOCKED.

        Зависшие PROCESSING-задачи с истёкшим locked_until и исчерпанными попытками
        переводит в FAILED на месте, не возвращая их воркеру.
        """
        if lease_timeout_seconds <= 0:
            raise ValueError("lease_timeout_seconds must be > 0")
        if not supported_tasks:
            return None

        current_time = now if now is not None else timezone.now()
        supported_filter = reduce(
            or_,
            (
                Q(task_type=task_type, schema_version=schema_version)
                for task_type, schema_version in supported_tasks
            ),
        )
        ready_filter = Q(
            status=TaskStatus.PENDING,
            next_run_at__lte=current_time,
        ) | Q(
            status=TaskStatus.PROCESSING,
            locked_until__lte=current_time,
        )

        with transaction.atomic():
            while True:
                task = (
                    BackgroundTask.objects.select_for_update(skip_locked=True)
                    .filter(ready_filter)
                    .filter(supported_filter)
                    .order_by("next_run_at", "id")
                    .first()
                )
                if task is None:
                    return None

                if task.attempts >= task.max_attempts:
                    task.status = TaskStatus.FAILED
                    task.locked_until = None
                    task.finished_at = current_time
                    task.last_error_class = "LeaseExhaustedError"
                    task.last_error = (
                        "Аренда задачи истекла при исчерпанном лимите попыток."
                    )
                    update_fields = [
                        "status",
                        "locked_until",
                        "finished_at",
                        "last_error_class",
                        "last_error",
                        "updated_at",
                    ]
                    if _should_redact_payload(task.payload):
                        task.payload = {REDACTED_PAYLOAD_KEY: True}
                        update_fields.append("payload")
                    task.save(update_fields=update_fields)
                    continue

                task.status = TaskStatus.PROCESSING
                task.attempts += 1
                task.started_at = current_time
                task.locked_until = current_time + timedelta(
                    seconds=lease_timeout_seconds
                )
                task.save(
                    update_fields=[
                        "status",
                        "attempts",
                        "started_at",
                        "locked_until",
                    ]
                )
                return task

    def mark_done(
        self,
        task_id: int,
        attempts: int,
        *,
        result: dict[str, Any] | None = None,
        redact_payload: bool = False,
        now: datetime | None = None,
    ) -> bool:
        """
        Фиксирует успешное выполнение задачи.
        Возвращает False, если задача уже перехвачена другим воркером (lease истёк).
        """
        current_time = now if now is not None else timezone.now()
        update_kwargs: dict[str, Any] = {
            "status": TaskStatus.DONE,
            "result": result,
            "locked_until": None,
            "finished_at": current_time,
            "last_error_class": "",
            "last_error": "",
            "updated_at": current_time,
        }
        if redact_payload:
            update_kwargs["payload"] = {REDACTED_PAYLOAD_KEY: True}
        updated = BackgroundTask.objects.filter(
            id=task_id,
            status=TaskStatus.PROCESSING,
            attempts=attempts,
        ).update(**update_kwargs)
        return updated == 1

    def mark_retry(
        self,
        task_id: int,
        attempts: int,
        *,
        next_run_at: datetime,
        error_class: str,
        error_message: str,
        now: datetime | None = None,
    ) -> bool:
        """Возвращает задачу в PENDING с отложенным next_run_at."""
        current_time = now if now is not None else timezone.now()
        updated = BackgroundTask.objects.filter(
            id=task_id,
            status=TaskStatus.PROCESSING,
            attempts=attempts,
        ).update(
            status=TaskStatus.PENDING,
            next_run_at=next_run_at,
            locked_until=None,
            last_error_class=error_class[:_MAX_ERROR_CLASS_LEN],
            last_error=error_message,
            updated_at=current_time,
        )
        return updated == 1

    def mark_failed(
        self,
        task_id: int,
        attempts: int,
        *,
        error_class: str,
        error_message: str,
        redact_payload: bool = False,
        now: datetime | None = None,
    ) -> bool:
        """Переводит задачу в терминальный статус FAILED."""
        current_time = now if now is not None else timezone.now()
        update_kwargs: dict[str, Any] = {
            "status": TaskStatus.FAILED,
            "locked_until": None,
            "finished_at": current_time,
            "last_error_class": error_class[:_MAX_ERROR_CLASS_LEN],
            "last_error": error_message,
            "updated_at": current_time,
        }
        if redact_payload:
            update_kwargs["payload"] = {REDACTED_PAYLOAD_KEY: True}
        updated = BackgroundTask.objects.filter(
            id=task_id,
            status=TaskStatus.PROCESSING,
            attempts=attempts,
        ).update(**update_kwargs)
        return updated == 1