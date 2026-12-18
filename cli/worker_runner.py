"""
Инфраструктурный раннер фоновых задач (ADR-004, ADR-009).
Опрашивает очередь BackgroundTask по поддерживаемым (task_type, schema_version),
выполняет обработчики строго вне транзакций БД, управляет backoff, heartbeat
и штатной остановкой по SIGTERM/SIGINT.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
import logging
from pathlib import Path
import threading
from typing import Any

from django.db import InterfaceError, OperationalError, close_old_connections, connections
from django.utils import timezone

from cli.handlers import TaskHandlerKey, TaskHandlerRegistry
from core.dto import TaskContext
from core.exceptions import PermanentTaskError, TransientTaskError
from db.tasks.models import BackgroundTask
from db.tasks.repositories import REDACT_ON_FINISH_KEY, TaskRepository

logger = logging.getLogger(__name__)


class WorkerRunner:
    """Цикл обработки очереди BackgroundTask с поддержкой масштабирования worker×N."""

    def __init__(
        self,
        *,
        repository: TaskRepository,
        handlers: TaskHandlerRegistry,
        poll_interval: float = 2.0,
        lease_timeout_seconds: int = 90,
        backoff_base_seconds: int = 30,
        backoff_max_seconds: int = 3600,
        heartbeat_path: Path = Path("/tmp/worker_heartbeat"),
        stop_event: threading.Event | None = None,
        now_fn: Callable[[], datetime] = timezone.now,
    ) -> None:
        if poll_interval <= 0:
            raise ValueError("poll_interval must be > 0")
        if lease_timeout_seconds <= 0:
            raise ValueError("lease_timeout_seconds must be > 0")
        if backoff_base_seconds <= 0:
            raise ValueError("backoff_base_seconds must be > 0")
        if backoff_max_seconds < backoff_base_seconds:
            raise ValueError("backoff_max_seconds must be >= backoff_base_seconds")

        self._repository = repository
        self._handlers: TaskHandlerRegistry = dict(handlers)
        self._supported_tasks: tuple[TaskHandlerKey, ...] = tuple(self._handlers.keys())
        self._poll_interval = poll_interval
        self._lease_timeout_seconds = lease_timeout_seconds
        self._backoff_base_seconds = backoff_base_seconds
        self._backoff_max_seconds = backoff_max_seconds
        self._heartbeat_path = heartbeat_path
        self._stop_event = stop_event if stop_event is not None else threading.Event()
        self._now_fn = now_fn

    @property
    def supported_tasks(self) -> tuple[TaskHandlerKey, ...]:
        return self._supported_tasks

    def request_stop(self) -> None:
        """Инициирует штатную остановку раннера после завершения текущей задачи."""
        self._stop_event.set()

    def touch_heartbeat(self) -> None:
        """Обновляет mtime файла heartbeat для Docker healthcheck."""
        self._heartbeat_path.parent.mkdir(parents=True, exist_ok=True)
        self._heartbeat_path.touch(exist_ok=True)

    def calculate_backoff_seconds(self, attempts: int) -> int:
        """Экспоненциальная задержка повтора: min(base * 2^(attempts-1), max)."""
        exponent = max(attempts - 1, 0)
        return min(self._backoff_base_seconds * (2**exponent), self._backoff_max_seconds)

    def run_once(self) -> bool:
        """
        Выполняет одну итерацию захвата и обработки задачи.
        Возвращает True, если задача была захвачена и обработана, иначе False.
        """
        close_old_connections()
        task = self._repository.fetch_and_lock(
            self._supported_tasks,
            lease_timeout_seconds=self._lease_timeout_seconds,
            now=self._now_fn(),
        )
        if task is None:
            return False

        self._execute_task(task)
        return True

    def run(self) -> None:
        """Запускает основной цикл воркера до получения сигнала остановки."""
        logger.info(
            "WorkerRunner starting (supported_tasks=%s, poll_interval=%.2fs, lease=%ss)",
            self._supported_tasks,
            self._poll_interval,
            self._lease_timeout_seconds,
        )
        # Создаём heartbeat сразу на старте, до истечения start_period=10s (ADR-009).
        self.touch_heartbeat()

        while not self._stop_event.is_set():
            try:
                processed = self.run_once()
            except (OperationalError, InterfaceError):
                logger.exception(
                    "Database error while polling BackgroundTask; resetting connections"
                )
                connections.close_all()
                if self._stop_event.wait(self._poll_interval):
                    break
                continue

            self.touch_heartbeat()
            if not processed:
                if self._stop_event.wait(self._poll_interval):
                    break
                self.touch_heartbeat()

        logger.info("WorkerRunner stopped gracefully")

    def _execute_task(self, task: BackgroundTask) -> None:
        key = (task.task_type, task.schema_version)
        payload = task.payload if isinstance(task.payload, dict) else {}
        redact_payload = bool(payload.get(REDACT_ON_FINISH_KEY))
        handler = self._handlers.get(key)
        if handler is None:
            self._persist_outcome(
                task,
                lambda: self._repository.mark_failed(
                    task.id,
                    task.attempts,
                    error_class="HandlerNotFoundError",
                    error_message=f"No handler registered for {key}",
                    redact_payload=redact_payload,
                    now=self._now_fn(),
                ),
            )
            return

        ctx = TaskContext(
            task_id=task.id,
            task_type=task.task_type,
            schema_version=task.schema_version,
            payload=payload,
            attempts=task.attempts,
        )

        # Выполнение обработчика (сетевой I/O) строго вне транзакции БД (ADR-004).
        try:
            result = handler(ctx)
        except PermanentTaskError as exc:
            logger.warning(
                "Task #%s (%s@v%s) failed permanently on attempt %s/%s: %s",
                task.id,
                task.task_type,
                task.schema_version,
                task.attempts,
                task.max_attempts,
                exc,
            )
            self._persist_outcome(
                task,
                lambda: self._repository.mark_failed(
                    task.id,
                    task.attempts,
                    error_class=type(exc).__name__,
                    error_message=str(exc),
                    redact_payload=redact_payload,
                    now=self._now_fn(),
                ),
            )
            return
        except TransientTaskError as exc:
            self._handle_retryable_error(task, exc, redact_payload=redact_payload)
            return
        except Exception as exc:
            logger.exception(
                "Unexpected error in task #%s (%s@v%s) on attempt %s/%s",
                task.id,
                task.task_type,
                task.schema_version,
                task.attempts,
                task.max_attempts,
            )
            self._handle_retryable_error(
                task,
                exc,
                redact_payload=redact_payload,
            )
            return

        self._persist_outcome(
            task,
            lambda: self._repository.mark_done(
                task.id,
                task.attempts,
                result=result,
                redact_payload=redact_payload,
                now=self._now_fn(),
            ),
        )

    def _handle_retryable_error(
        self,
        task: BackgroundTask,
        exc: Exception,
        *,
        redact_payload: bool = False,
    ) -> None:
        now = self._now_fn()
        error_class = type(exc).__name__
        error_message = str(exc)

        if task.attempts >= task.max_attempts:
            logger.error(
                "Task #%s (%s@v%s) exhausted %s/%s attempts (%s): %s",
                task.id,
                task.task_type,
                task.schema_version,
                task.attempts,
                task.max_attempts,
                error_class,
                error_message,
            )
            self._persist_outcome(
                task,
                lambda: self._repository.mark_failed(
                    task.id,
                    task.attempts,
                    error_class=error_class,
                    error_message=error_message,
                    redact_payload=redact_payload,
                    now=now,
                ),
            )
            return

        delay = self.calculate_backoff_seconds(task.attempts)
        next_run_at = now + timedelta(seconds=delay)
        logger.warning(
            "Task #%s (%s@v%s) failed transiently on attempt %s/%s (%s); retry in %ss",
            task.id,
            task.task_type,
            task.schema_version,
            task.attempts,
            task.max_attempts,
            error_class,
            delay,
        )
        self._persist_outcome(
            task,
            lambda: self._repository.mark_retry(
                task.id,
                task.attempts,
                next_run_at=next_run_at,
                error_class=error_class,
                error_message=error_message,
                now=now,
            ),
        )

    def _persist_outcome(
        self,
        task: BackgroundTask,
        persist_fn: Callable[[], bool],
    ) -> None:
        """
        Фиксирует исход задачи в БД с очисткой протухших соединений после сетевого I/O
        и одним повтором при обрыве соединения с PostgreSQL.
        """
        for attempt in range(2):
            close_old_connections()
            try:
                updated = persist_fn()
            except (OperationalError, InterfaceError):
                connections.close_all()
                if attempt == 0:
                    logger.warning(
                        "DB connection lost while saving outcome for task #%s; retrying once",
                        task.id,
                    )
                    continue
                logger.exception(
                    "Failed to persist outcome for task #%s after reconnect; "
                    "task will be recovered after lease expiration",
                    task.id,
                )
                return

            if not updated:
                logger.warning(
                    "Outcome for task #%s (attempt=%s) was not applied: "
                    "lease expired or state changed concurrently",
                    task.id,
                    task.attempts,
                )
            return