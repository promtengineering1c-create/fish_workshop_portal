"""Тесты раннера WorkerRunner и management-команды run_worker (ADR-004, ADR-009)."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
import threading
from typing import Any
from unittest.mock import MagicMock

from django.core.management import call_command
from django.db import OperationalError, connection
from django.utils import timezone
import pytest

from cli.handlers import build_task_handlers
from cli.worker_runner import WorkerRunner
from core.dto import TaskContext
from core.exceptions import PermanentTaskError, TransientTaskError
from db.tasks.models import TaskStatus
from db.tasks.repositories import TaskRepository

pytestmark = pytest.mark.django_db(transaction=True)


def test_worker_runner_validates_init_arguments(tmp_path: Path) -> None:
    repo = TaskRepository()
    handlers = build_task_handlers(mailer=MagicMock())
    hb = tmp_path / "hb"

    with pytest.raises(ValueError, match="poll_interval"):
        WorkerRunner(repository=repo, handlers=handlers, poll_interval=0, heartbeat_path=hb)
    with pytest.raises(ValueError, match="lease_timeout_seconds"):
        WorkerRunner(repository=repo, handlers=handlers, lease_timeout_seconds=0, heartbeat_path=hb)
    with pytest.raises(ValueError, match="backoff_base_seconds"):
        WorkerRunner(repository=repo, handlers=handlers, backoff_base_seconds=0, heartbeat_path=hb)
    with pytest.raises(ValueError, match="backoff_max_seconds"):
        WorkerRunner(
            repository=repo,
            handlers=handlers,
            backoff_base_seconds=60,
            backoff_max_seconds=30,
            heartbeat_path=hb,
        )


def test_calculate_backoff_seconds_is_exponential_and_capped(tmp_path: Path) -> None:
    runner = WorkerRunner(
        repository=TaskRepository(),
        handlers=build_task_handlers(mailer=MagicMock()),
        backoff_base_seconds=30,
        backoff_max_seconds=100,
        heartbeat_path=tmp_path / "hb",
    )

    assert runner.calculate_backoff_seconds(1) == 30
    assert runner.calculate_backoff_seconds(2) == 60
    assert runner.calculate_backoff_seconds(3) == 100
    assert runner.calculate_backoff_seconds(5) == 100


def test_run_once_executes_handler_outside_transaction_and_marks_done(
    tmp_path: Path,
) -> None:
    repo = TaskRepository()
    now = timezone.now()
    task = repo.enqueue("ping", {"msg": "ok"}, next_run_at=now)
    observed_in_atomic: list[bool] = []

    def _handler(ctx: TaskContext) -> dict[str, Any]:
        observed_in_atomic.append(connection.in_atomic_block)
        return {"task_id": ctx.task_id, "echo": ctx.payload["msg"]}

    runner = WorkerRunner(
        repository=repo,
        handlers={("ping", 1): _handler},
        heartbeat_path=tmp_path / "hb",
        now_fn=lambda: now,
    )

    assert runner.run_once() is True
    assert runner.run_once() is False
    assert observed_in_atomic == [False]

    task.refresh_from_db()
    assert task.status == TaskStatus.DONE
    assert task.attempts == 1
    assert task.locked_until is None
    assert task.finished_at == now
    assert task.result == {"task_id": task.id, "echo": "ok"}
    assert task.last_error_class == ""
    assert task.last_error == ""


def test_permanent_task_error_fails_immediately_without_retry(tmp_path: Path) -> None:
    repo = TaskRepository()
    now = timezone.now()
    task = repo.enqueue("send_email", {"to": "bad"}, max_attempts=5, next_run_at=now)

    def _fail_permanently(_ctx: TaskContext) -> None:
        raise PermanentTaskError("550 user unknown")

    runner = WorkerRunner(
        repository=repo,
        handlers={("send_email", 1): _fail_permanently},
        heartbeat_path=tmp_path / "hb",
        now_fn=lambda: now,
    )

    assert runner.run_once() is True

    task.refresh_from_db()
    assert task.status == TaskStatus.FAILED
    assert task.attempts == 1
    assert task.finished_at == now
    assert task.locked_until is None
    assert task.last_error_class == "PermanentTaskError"
    assert "550 user unknown" in task.last_error


def test_transient_task_error_retries_with_backoff_then_fails_on_exhaustion(
    tmp_path: Path,
) -> None:
    repo = TaskRepository()
    clock = [timezone.now()]
    task = repo.enqueue("send_email", {"to": "a@b.ru"}, max_attempts=2, next_run_at=clock[0])

    def _fail_transiently(_ctx: TaskContext) -> None:
        raise TransientTaskError("421 temporary failure")

    runner = WorkerRunner(
        repository=repo,
        handlers={("send_email", 1): _fail_transiently},
        backoff_base_seconds=30,
        backoff_max_seconds=300,
        heartbeat_path=tmp_path / "hb",
        now_fn=lambda: clock[0],
    )

    # Попытка 1/2 -> PENDING + backoff 30s
    assert runner.run_once() is True
    task.refresh_from_db()
    assert task.status == TaskStatus.PENDING
    assert task.attempts == 1
    assert task.next_run_at == clock[0] + timedelta(seconds=30)
    assert task.finished_at is None
    assert task.last_error_class == "TransientTaskError"

    # До истечения backoff задача не захватывается
    assert runner.run_once() is False

    # Попытка 2/2 -> лимит исчерпан -> FAILED
    clock[0] = clock[0] + timedelta(seconds=31)
    assert runner.run_once() is True
    task.refresh_from_db()
    assert task.status == TaskStatus.FAILED
    assert task.attempts == 2
    assert task.finished_at == clock[0]
    assert task.last_error_class == "TransientTaskError"


def test_unexpected_exception_is_retried_as_transient(tmp_path: Path) -> None:
    repo = TaskRepository()
    now = timezone.now()
    task = repo.enqueue("ping", {}, max_attempts=3, next_run_at=now)

    def _boom(_ctx: TaskContext) -> None:
        raise RuntimeError("unexpected crash")

    runner = WorkerRunner(
        repository=repo,
        handlers={("ping", 1): _boom},
        backoff_base_seconds=15,
        heartbeat_path=tmp_path / "hb",
        now_fn=lambda: now,
    )

    assert runner.run_once() is True
    task.refresh_from_db()
    assert task.status == TaskStatus.PENDING
    assert task.attempts == 1
    assert task.next_run_at == now + timedelta(seconds=15)
    assert task.last_error_class == "RuntimeError"
    assert "unexpected crash" in task.last_error


def test_run_writes_heartbeat_and_stops_gracefully(tmp_path: Path) -> None:
    repo = TaskRepository()
    now = timezone.now()
    task = repo.enqueue("ping", {"v": 42}, next_run_at=now)
    hb = tmp_path / "nested" / "worker_heartbeat"
    stop_event = threading.Event()

    def _handler(ctx: TaskContext) -> dict[str, Any]:
        stop_event.set()
        return {"v": ctx.payload["v"]}

    runner = WorkerRunner(
        repository=repo,
        handlers={("ping", 1): _handler},
        poll_interval=0.05,
        heartbeat_path=hb,
        stop_event=stop_event,
        now_fn=lambda: now,
    )

    runner.run()

    assert hb.is_file()
    task.refresh_from_db()
    assert task.status == TaskStatus.DONE
    assert task.result == {"v": 42}


def test_persist_outcome_retries_once_after_db_connection_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = TaskRepository()
    now = timezone.now()
    task = repo.enqueue("ping", {"k": "v"}, next_run_at=now)

    original_mark_done = repo.mark_done
    calls = {"n": 0}

    def _flaky_mark_done(*args: Any, **kwargs: Any) -> bool:
        calls["n"] += 1
        if calls["n"] == 1:
            raise OperationalError("server closed the connection unexpectedly")
        return original_mark_done(*args, **kwargs)

    monkeypatch.setattr(repo, "mark_done", _flaky_mark_done)

    runner = WorkerRunner(
        repository=repo,
        handlers=build_task_handlers(mailer=MagicMock()),
        heartbeat_path=tmp_path / "hb",
        now_fn=lambda: now,
    )

    assert runner.run_once() is True
    assert calls["n"] == 2

    task.refresh_from_db()
    assert task.status == TaskStatus.DONE


def test_run_worker_management_command_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = TaskRepository()
    task = repo.enqueue("ping", {"source": "cli"})
    hb = tmp_path / "worker_heartbeat"

    runner = WorkerRunner(
        repository=repo,
        handlers=build_task_handlers(mailer=MagicMock()),
        heartbeat_path=hb,
    )
    monkeypatch.setattr(
        "cli.management.commands.run_worker.get_worker_runner",
        lambda: runner,
    )

    call_command("run_worker", "--once")

    assert hb.is_file()
    task.refresh_from_db()
    assert task.status == TaskStatus.DONE
    assert task.result == {
        "ok": True,
        "task_id": task.id,
        "attempt": 1,
        "echo": {"source": "cli"},
    }