"""
Реестр обработчиков фоновых задач по парам (task_type, schema_version) (ADR-004).
Изолирует диспетчеризацию и прикладные вызовы от слоя db/tasks/.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeAlias

from core.dto import TaskContext

TaskHandler: TypeAlias = Callable[[TaskContext], dict[str, Any] | None]
TaskHandlerKey: TypeAlias = tuple[str, int]
TaskHandlerRegistry: TypeAlias = dict[TaskHandlerKey, TaskHandler]


def _handle_ping(ctx: TaskContext) -> dict[str, Any]:
    """Системный noop-обработчик для E2E-проверки очереди, lease и heartbeat."""
    return {
        "ok": True,
        "task_id": ctx.task_id,
        "attempt": ctx.attempts,
        "echo": ctx.payload,
    }


def build_task_handlers() -> TaskHandlerRegistry:
    """
    Собирает карту поддерживаемых текущей версией воркера обработчиков.
    На Этапе 6+ сюда внедряются зависимости (IMailer, IStorage и др.) из config/container.py
    и регистрируется ('send_email', 1).
    """
    return {
        ("ping", 1): _handle_ping,
    }