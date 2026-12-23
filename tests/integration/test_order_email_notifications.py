"""Интеграционные тесты Email-уведомлений по B2C-заявкам (Этап 8.2, Итерация B)."""

from __future__ import annotations

from datetime import date, datetime, timezone as dt_timezone
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.test import override_settings
from django.utils import timezone
import pytest

from config.container import get_order_service, get_worker_runner
from core.dto import EmailMessageData, OrderFactLineData, OrderFactUpdateData
from core.exceptions import OrderInvalidStateError, OrderRevisionConflictError
from db.catalog.models import Product
from db.tasks.models import BackgroundTask, TaskStatus
from db.users.models import OrderAccessStatus, User

PRICE_DATE = date(2026, 12, 1)


class _RecordingMailer:
    def __init__(self) -> None:
        self.sent: list[EmailMessageData] = []

    def send(self, message: EmailMessageData) -> None:
        self.sent.append(message)


def _create_approved_buyer(email: str = "buyer@example.com") -> User:
    return User.objects.create_user(
        email=email,
        password="StrongPassword123!",
        is_email_verified=True,
        order_access_status=OrderAccessStatus.APPROVED,
        phone="79001112233",
    )


def _create_product() -> Product:
    return Product.objects.create(
        price_date=PRICE_DATE,
        category="Копчёная",
        sku="FISH-100",
        name="Скумбрия х/к",
        unit="кг",
        price=Decimal("450.00"),
        sort_order=0,
    )


@pytest.mark.django_db
@override_settings(
    SMTP_ORDERS_NOTIFY_EMAILS=("ops1@uralsfish.ru", "ops2@uralsfish.ru"),
    SMTP_ORDERS_CONFIRMED_EMAIL_ATTACH_XLSX=True,
    SMTP_ORDERS_NOTIFY_CLIENT_ON_NEEDS_CONFIRMATION=True,
    SMTP_ORDERS_NOTIFY_CLIENT_ON_CONFIRMED=True,
    SMTP_ORDERS_NOTIFY_CLIENT_ON_READY=True,
)
def test_order_transitions_enqueue_expected_tasks_atomically() -> None:
    buyer = _create_approved_buyer()
    product = _create_product()
    service = get_order_service()

    draft, item = service.add_item_from_catalog(
        buyer.pk,
        category=product.category,
        sku=product.sku,
        qty_requested=Decimal("2"),
    )
    assert BackgroundTask.objects.count() == 0

    # 1. submit_order -> internal submitted
    order = service.submit_order(
        buyer.pk, draft.pk, expected_revision=draft.revision
    ).order
    tasks = list(BackgroundTask.objects.order_by("id"))
    assert len(tasks) == 1
    assert tasks[0].task_type == "send_order_email"
    assert tasks[0].schema_version == 1
    assert tasks[0].payload == {
        "order_id": order.pk,
        "revision": order.revision,
        "trigger": "submitted",
        "recipient_kind": "internal",
    }

    # Ошибка конфликта ревизий откатывает транзакцию и не создает задачу
    with pytest.raises(OrderRevisionConflictError):
        service.apply_facts(
            OrderFactUpdateData(
                order_id=order.pk,
                base_revision=order.revision + 99,
                delivery_expected_at=None,
                items=(
                    OrderFactLineData(
                        line_id=item.line_id,
                        qty_fact=Decimal("2"),
                        price=Decimal("450.00"),
                    ),
                ),
            ),
            source="admin",
        )
    assert BackgroundTask.objects.count() == 1

    # 2. apply_facts -> client needs_confirmation
    order = service.apply_facts(
        OrderFactUpdateData(
            order_id=order.pk,
            base_revision=order.revision,
            delivery_expected_at=datetime(2026, 12, 20, 10, 0, tzinfo=dt_timezone.utc),
            items=(
                OrderFactLineData(
                    line_id=item.line_id,
                    qty_fact=Decimal("1.800"),
                    price=Decimal("460.00"),
                ),
            ),
        ),
        source="admin",
    )
    assert BackgroundTask.objects.order_by("id").last().payload == {  # type: ignore[union-attr]
        "order_id": order.pk,
        "revision": order.revision,
        "trigger": "needs_confirmation",
        "recipient_kind": "client",
    }

    # 3. confirm_order -> internal confirmed + client confirmed
    order = service.confirm_order(
        buyer.pk, order.pk, expected_revision=order.revision
    )
    recent_two = list(BackgroundTask.objects.order_by("id"))[-2:]
    assert [t.payload for t in recent_two] == [
        {
            "order_id": order.pk,
            "revision": order.revision,
            "trigger": "confirmed",
            "recipient_kind": "internal",
        },
        {
            "order_id": order.pk,
            "revision": order.revision,
            "trigger": "confirmed",
            "recipient_kind": "client",
        },
    ]

    # 4. apply_facts в IN_PROGRESS -> READY + client ready
    order = service.apply_facts(
        OrderFactUpdateData(
            order_id=order.pk,
            base_revision=order.revision,
            delivery_expected_at=order.delivery_expected_at,
            items=(
                OrderFactLineData(
                    line_id=item.line_id,
                    qty_fact=Decimal("1.800"),
                    price=Decimal("460.00"),
                ),
            ),
        ),
        source="admin",
    )
    assert BackgroundTask.objects.order_by("id").last().payload == {  # type: ignore[union-attr]
        "order_id": order.pk,
        "revision": order.revision,
        "trigger": "ready",
        "recipient_kind": "client",
    }

    # 5. cancel_order -> internal cancelled с actor_source
    order = service.cancel_order(
        order.pk,
        base_revision=order.revision,
        source="client",
        user_id=buyer.pk,
    )
    assert BackgroundTask.objects.order_by("id").last().payload == {  # type: ignore[union-attr]
        "order_id": order.pk,
        "revision": order.revision,
        "trigger": "cancelled",
        "recipient_kind": "internal",
        "actor_source": "client",
    }

    # Невалидный переход из CANCELLED не добавляет задач
    count_before = BackgroundTask.objects.count()
    with pytest.raises(OrderInvalidStateError):
        service.mark_in_progress(order.pk, base_revision=order.revision, source="admin")
    assert BackgroundTask.objects.count() == count_before


@pytest.mark.django_db
@override_settings(
    SMTP_ORDERS_NOTIFY_EMAILS=(),
    SMTP_ORDERS_NOTIFY_CLIENT_ON_NEEDS_CONFIRMATION=False,
    SMTP_ORDERS_NOTIFY_CLIENT_ON_CONFIRMED=False,
    SMTP_ORDERS_NOTIFY_CLIENT_ON_READY=False,
)
def test_no_tasks_enqueued_when_notifications_disabled() -> None:
    buyer = _create_approved_buyer("silent@example.com")
    product = _create_product()
    service = get_order_service()

    draft, item = service.add_item_from_catalog(
        buyer.pk,
        category=product.category,
        sku=product.sku,
        qty_requested=Decimal("1"),
    )
    order = service.submit_order(
        buyer.pk, draft.pk, expected_revision=draft.revision
    ).order
    order = service.apply_facts(
        OrderFactUpdateData(
            order_id=order.pk,
            base_revision=order.revision,
            delivery_expected_at=None,
            items=(
                OrderFactLineData(
                    line_id=item.line_id,
                    qty_fact=Decimal("1"),
                    price=Decimal("450.00"),
                ),
            ),
        ),
        source="admin",
    )
    order = service.confirm_order(
        buyer.pk, order.pk, expected_revision=order.revision
    )
    order = service.apply_facts(
        OrderFactUpdateData(
            order_id=order.pk,
            base_revision=order.revision,
            delivery_expected_at=None,
            items=(
                OrderFactLineData(
                    line_id=item.line_id,
                    qty_fact=Decimal("1"),
                    price=Decimal("450.00"),
                ),
            ),
        ),
        source="admin",
    )
    service.cancel_order(order.pk, base_revision=order.revision, source="admin")

    assert BackgroundTask.objects.count() == 0


@pytest.mark.django_db(transaction=True)
def test_worker_runner_e2e_sends_attachment_without_touching_cache_and_respects_runtime_toggle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mailer = _RecordingMailer()
    monkeypatch.setattr("config.container.get_mailer", lambda: mailer)

    buyer = _create_approved_buyer("e2e@example.com")
    product = _create_product()
    service = get_order_service()

    with override_settings(
        SMTP_ORDERS_NOTIFY_EMAILS=("ops1@uralsfish.ru", "ops2@uralsfish.ru"),
        SMTP_ORDERS_NOTIFY_CLIENT_ON_NEEDS_CONFIRMATION=True,
    ):
        draft, item = service.add_item_from_catalog(
            buyer.pk,
            category=product.category,
            sku=product.sku,
            qty_requested=Decimal("2"),
        )
        order = service.submit_order(
            buyer.pk, draft.pk, expected_revision=draft.revision
        ).order

        runner = get_worker_runner()
        assert runner.run_once() is True
        assert runner.run_once() is False

    # Внутреннее письмо отправлено с .xlsx в памяти, /app/cache остался пустым
    assert len(mailer.sent) == 1
    sent_msg = mailer.sent[0]
    assert sent_msg.all_recipients == ("ops1@uralsfish.ru", "ops2@uralsfish.ru")
    assert len(sent_msg.attachments) == 1
    assert sent_msg.attachments[0].filename == f"order_{order.pk}_r{order.revision}.xlsx"
    assert list(Path(settings.STORAGE_CACHE_DIR).iterdir()) == []

    submitted_task = BackgroundTask.objects.get()
    assert submitted_task.status == TaskStatus.DONE
    assert submitted_task.result == {"sent": True}

    # Ставим клиентскую задачу при включенном флаге, затем выключаем флаг до запуска воркера
    with override_settings(SMTP_ORDERS_NOTIFY_CLIENT_ON_NEEDS_CONFIRMATION=True):
        order = service.apply_facts(
            OrderFactUpdateData(
                order_id=order.pk,
                base_revision=order.revision,
                delivery_expected_at=None,
                items=(
                    OrderFactLineData(
                        line_id=item.line_id,
                        qty_fact=Decimal("1.500"),
                        price=Decimal("450.00"),
                    ),
                ),
            ),
            source="admin",
        )

    with override_settings(SMTP_ORDERS_NOTIFY_CLIENT_ON_NEEDS_CONFIRMATION=False):
        runner = get_worker_runner()
        assert runner.run_once() is True

    skipped_task = BackgroundTask.objects.order_by("id").last()
    assert skipped_task is not None
    assert skipped_task.status == TaskStatus.DONE
    assert skipped_task.result == {"skipped": True, "reason": "disabled"}
    assert len(mailer.sent) == 1
    assert list(Path(settings.STORAGE_CACHE_DIR).iterdir()) == []


@pytest.mark.django_db(transaction=True)
def test_ready_and_delivery_update_e2e_worker_delivery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mailer = _RecordingMailer()
    monkeypatch.setattr("config.container.get_mailer", lambda: mailer)

    buyer = _create_approved_buyer("ready-e2e@example.com")
    product = _create_product()
    service = get_order_service()
    tz = timezone.get_current_timezone()

    with override_settings(
        SMTP_ORDERS_NOTIFY_EMAILS=(),
        SMTP_ORDERS_NOTIFY_CLIENT_ON_NEEDS_CONFIRMATION=False,
        SMTP_ORDERS_NOTIFY_CLIENT_ON_CONFIRMED=False,
        SMTP_ORDERS_NOTIFY_CLIENT_ON_READY=True,
    ):
        draft, item = service.add_item_from_catalog(
            buyer.pk,
            category=product.category,
            sku=product.sku,
            qty_requested=Decimal("1"),
        )
        order = service.submit_order(
            buyer.pk, draft.pk, expected_revision=draft.revision
        ).order

        # Смена даты в SENT не ставит задачу отправки письма
        order = service.set_delivery_expected_at(
            order.pk,
            base_revision=order.revision,
            delivery_expected_at=timezone.make_aware(datetime(2026, 12, 24, 10, 0), tz),
            source="admin",
        )
        assert BackgroundTask.objects.count() == 0

        order = service.apply_facts(
            OrderFactUpdateData(
                order_id=order.pk,
                base_revision=order.revision,
                delivery_expected_at=order.delivery_expected_at,
                items=(
                    OrderFactLineData(
                        line_id=item.line_id,
                        qty_fact=Decimal("1"),
                        price=Decimal("450.00"),
                    ),
                ),
            ),
            source="admin",
        )
        order = service.confirm_order(
            buyer.pk, order.pk, expected_revision=order.revision
        )

        # Смена даты в IN_PROGRESS также не ставит задачу
        order = service.set_delivery_expected_at(
            order.pk,
            base_revision=order.revision,
            delivery_expected_at=timezone.make_aware(datetime(2026, 12, 25, 11, 0), tz),
            source="admin",
        )
        assert BackgroundTask.objects.count() == 0

        # apply_facts() в IN_PROGRESS -> READY ставит первую задачу (устареет после смены даты в READY)
        order = service.apply_facts(
            OrderFactUpdateData(
                order_id=order.pk,
                base_revision=order.revision,
                delivery_expected_at=order.delivery_expected_at,
                items=(
                    OrderFactLineData(
                        line_id=item.line_id,
                        qty_fact=Decimal("1"),
                        price=Decimal("450.00"),
                    ),
                ),
            ),
            source="admin",
        )
        assert BackgroundTask.objects.count() == 1

        # Смена даты в READY (source="admin") ставит актуальную задачу
        updated_delivery = timezone.make_aware(datetime(2026, 12, 28, 16, 45), tz)
        order = service.set_delivery_expected_at(
            order.pk,
            base_revision=order.revision,
            delivery_expected_at=updated_delivery,
            source="admin",
        )
        assert BackgroundTask.objects.count() == 2

        # Воркер: первая задача (старая ревизия) -> stale skip, вторая -> отправка письма
        runner = get_worker_runner()
        assert runner.run_once() is True
        assert runner.run_once() is True
        assert runner.run_once() is False

        tasks = list(BackgroundTask.objects.order_by("id"))
        assert tasks[0].status == TaskStatus.DONE
        assert tasks[0].result == {"skipped": True, "reason": "stale"}
        assert tasks[1].status == TaskStatus.DONE
        assert tasks[1].result == {"sent": True}

        assert len(mailer.sent) == 1
        assert mailer.sent[0].to_email == buyer.email
        assert "готова к выдаче" in mailer.sent[0].subject
        assert "28.12.2026 16:45" in mailer.sent[0].body_text

        # Смена даты в READY с source="1c" не создает дополнительную задачу
        service.set_delivery_expected_at(
            order.pk,
            base_revision=order.revision,
            delivery_expected_at=timezone.make_aware(datetime(2026, 12, 29, 12, 0), tz),
            source="1c",
        )
        assert BackgroundTask.objects.count() == 2
