"""Тесты модели BackgroundTask и репозитория TaskRepository (ADR-004)."""

from __future__ import annotations

from datetime import timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone
import pytest

from db.tasks.models import BackgroundTask, TaskStatus
from db.tasks.repositories import TaskRepository

pytestmark = pytest.mark.django_db


def test_enqueue_creates_pending_task_with_defaults() -> None:
    repo = TaskRepository(default_max_attempts=4)
    task = repo.enqueue("ping", {"hello": "world"})

    assert task.id is not None
    assert task.task_type == "ping"
    assert task.schema_version == 1
    assert task.status == TaskStatus.PENDING
    assert task.payload == {"hello": "world"}
    assert task.attempts == 0
    assert task.max_attempts == 4
    assert task.locked_until is None
    assert task.started_at is None
    assert task.finished_at is None


def test_repository_validates_bounds() -> None:
    with pytest.raises(ValueError, match="default_max_attempts"):
        TaskRepository(default_max_attempts=0)

    repo = TaskRepository()
    with pytest.raises(ValueError, match="max_attempts"):
        repo.enqueue("ping", {}, max_attempts=0)
    with pytest.raises(ValueError, match="schema_version"):
        repo.enqueue("ping", {}, schema_version=0)
    with pytest.raises(ValueError, match="lease_timeout_seconds"):
        repo.fetch_and_lock([("ping", 1)], lease_timeout_seconds=0)


def test_fetch_and_lock_filters_by_supported_type_and_schema_version() -> None:
    repo = TaskRepository()
    now = timezone.now()

    repo.enqueue("other_task", {"x": 1}, schema_version=1, next_run_at=now - timedelta(seconds=10))
    repo.enqueue("ping", {"x": 2}, schema_version=2, next_run_at=now - timedelta(seconds=5))
    expected = repo.enqueue("ping", {"x": 3}, schema_version=1, next_run_at=now)

    assert repo.fetch_and_lock([], lease_timeout_seconds=90, now=now) is None

    locked = repo.fetch_and_lock([("ping", 1)], lease_timeout_seconds=90, now=now)
    assert locked is not None
    assert locked.id == expected.id
    assert locked.status == TaskStatus.PROCESSING
    assert locked.attempts == 1
    assert locked.started_at == now
    assert locked.locked_until == now + timedelta(seconds=90)

    # Повторный захват не должен вернуть чужой тип или неподдерживаемую версию
    assert repo.fetch_and_lock([("ping", 1)], lease_timeout_seconds=90, now=now) is None


def test_fetch_and_lock_respects_next_run_at_and_order() -> None:
    repo = TaskRepository()
    now = timezone.now()

    later = repo.enqueue("ping", {"n": 2}, next_run_at=now - timedelta(seconds=5))
    earlier = repo.enqueue("ping", {"n": 1}, next_run_at=now - timedelta(seconds=20))
    repo.enqueue("ping", {"n": 3}, next_run_at=now + timedelta(seconds=60))

    first = repo.fetch_and_lock([("ping", 1)], lease_timeout_seconds=60, now=now)
    second = repo.fetch_and_lock([("ping", 1)], lease_timeout_seconds=60, now=now)
    third = repo.fetch_and_lock([("ping", 1)], lease_timeout_seconds=60, now=now)

    assert first is not None and first.id == earlier.id
    assert second is not None and second.id == later.id
    assert third is None


def test_fetch_and_lock_reaps_expired_lease_when_attempts_remain() -> None:
    repo = TaskRepository()
    t0 = timezone.now()
    task = repo.enqueue("ping", {"n": 1}, max_attempts=3, next_run_at=t0)

    first_lock = repo.fetch_and_lock([("ping", 1)], lease_timeout_seconds=30, now=t0)
    assert first_lock is not None and first_lock.attempts == 1

    # Пока lease активен, задача не перехватывается
    assert repo.fetch_and_lock([("ping", 1)], lease_timeout_seconds=30, now=t0 + timedelta(seconds=29)) is None

    # После истечения locked_until задачу забирает следующий воркер
    t1 = t0 + timedelta(seconds=31)
    reaped = repo.fetch_and_lock([("ping", 1)], lease_timeout_seconds=30, now=t1)
    assert reaped is not None
    assert reaped.id == task.id
    assert reaped.status == TaskStatus.PROCESSING
    assert reaped.attempts == 2
    assert reaped.started_at == t1
    assert reaped.locked_until == t1 + timedelta(seconds=30)


def test_fetch_and_lock_marks_exhausted_expired_lease_failed_and_returns_next() -> None:
    repo = TaskRepository()
    t0 = timezone.now()

    stuck = repo.enqueue("ping", {"n": "stuck"}, max_attempts=1, next_run_at=t0 - timedelta(seconds=10))
    healthy = repo.enqueue("ping", {"n": "ok"}, max_attempts=2, next_run_at=t0)

    first = repo.fetch_and_lock([("ping", 1)], lease_timeout_seconds=10, now=t0)
    assert first is not None and first.id == stuck.id and first.attempts == 1

    t1 = t0 + timedelta(seconds=15)
    picked = repo.fetch_and_lock([("ping", 1)], lease_timeout_seconds=10, now=t1)
    assert picked is not None
    assert picked.id == healthy.id

    stuck.refresh_from_db()
    assert stuck.status == TaskStatus.FAILED
    assert stuck.locked_until is None
    assert stuck.finished_at == t1
    assert stuck.last_error_class == "LeaseExhaustedError"
    assert stuck.last_error


def test_mark_done_optimistic_lock_and_updates_timestamp() -> None:
    repo = TaskRepository()
    t0 = timezone.now()
    task = repo.enqueue("ping", {"k": "v"}, next_run_at=t0)
    locked = repo.fetch_and_lock([("ping", 1)], lease_timeout_seconds=60, now=t0)
    assert locked is not None

    # Несовпадающий attempts не должен обновлять строку
    t1 = t0 + timedelta(seconds=5)
    assert repo.mark_done(task.id, attempts=99, result={"ok": True}, now=t1) is False

    assert repo.mark_done(task.id, attempts=locked.attempts, result={"ok": True}, now=t1) is True
    task.refresh_from_db()
    assert task.status == TaskStatus.DONE
    assert task.result == {"ok": True}
    assert task.locked_until is None
    assert task.finished_at == t1
    assert task.updated_at == t1

    # Повторный вызов по уже завершённой задаче возвращает False
    assert repo.mark_done(task.id, attempts=locked.attempts, result={"ok": False}, now=t1) is False


def test_mark_retry_reschedules_and_truncates_error_class() -> None:
    repo = TaskRepository()
    t0 = timezone.now()
    task = repo.enqueue("ping", {}, max_attempts=3, next_run_at=t0)
    locked = repo.fetch_and_lock([("ping", 1)], lease_timeout_seconds=60, now=t0)
    assert locked is not None

    t1 = t0 + timedelta(seconds=2)
    next_run = t1 + timedelta(seconds=30)
    long_error_class = "E" * 100

    ok = repo.mark_retry(
        task.id,
        locked.attempts,
        next_run_at=next_run,
        error_class=long_error_class,
        error_message="temporary failure",
        now=t1,
    )
    assert ok is True

    task.refresh_from_db()
    assert task.status == TaskStatus.PENDING
    assert task.next_run_at == next_run
    assert task.locked_until is None
    assert len(task.last_error_class) == 64
    assert task.last_error == "temporary failure"
    assert task.updated_at == t1


def test_mark_failed_prevents_stale_worker_overwrite_after_reap() -> None:
    repo = TaskRepository()
    t0 = timezone.now()
    task = repo.enqueue("ping", {}, max_attempts=3, next_run_at=t0)

    worker1 = repo.fetch_and_lock([("ping", 1)], lease_timeout_seconds=10, now=t0)
    assert worker1 is not None and worker1.attempts == 1

    t1 = t0 + timedelta(seconds=15)
    worker2 = repo.fetch_and_lock([("ping", 1)], lease_timeout_seconds=10, now=t1)
    assert worker2 is not None and worker2.attempts == 2

    # «Проснувшийся» worker1 (attempts=1) не может переписать состояние worker2 (attempts=2)
    assert (
        repo.mark_failed(
            task.id,
            worker1.attempts,
            error_class="StaleError",
            error_message="late failure",
            now=t1,
        )
        is False
    )

    assert (
        repo.mark_failed(
            task.id,
            worker2.attempts,
            error_class="PermanentTaskError",
            error_message="invalid payload",
            now=t1,
        )
        is True
    )
    task.refresh_from_db()
    assert task.status == TaskStatus.FAILED
    assert task.last_error_class == "PermanentTaskError"
    assert task.finished_at == t1


def test_db_check_constraints_enforce_invariants() -> None:
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            BackgroundTask.objects.create(
                task_type="ping",
                schema_version=1,
                attempts=6,
                max_attempts=5,
            )

    with pytest.raises(IntegrityError):
        with transaction.atomic():
            BackgroundTask.objects.create(
                task_type="ping",
                schema_version=1,
                attempts=0,
                max_attempts=0,
            )

    with pytest.raises(IntegrityError):
        with transaction.atomic():
            BackgroundTask.objects.create(
                task_type="ping",
                schema_version=0,
                attempts=0,
                max_attempts=1,
            )