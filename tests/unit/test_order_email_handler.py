"""Unit-тесты обработчика send_order_email@v1 (Этап 8.2, Итерация B)."""

from __future__ import annotations

from datetime import datetime, timezone as dt_timezone
from decimal import Decimal
import io
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock
import uuid

from django.conf import settings
import openpyxl
import pytest

from cli.handlers import (
    SEND_ORDER_EMAIL_SCHEMA_VERSION,
    SEND_ORDER_EMAIL_TASK_TYPE,
    build_task_handlers,
)
from core.dto import EmailMessageData, OrderNotificationConfig, TaskContext
from core.exceptions import OrderNotFoundError, OrderRenderError, PermanentTaskError
from db.orders.models import OrderStatus
from integrations.xlsx.openpyxl_order_renderer import OpenpyxlOrderRenderer
from services.order_service import OrderService


class _StubMailer:
    def __init__(self) -> None:
        self.sent: list[EmailMessageData] = []

    def send(self, message: EmailMessageData) -> None:
        self.sent.append(message)


class _FakeItemsManager:
    def __init__(self, items: list[Any]) -> None:
        self._items = items

    def all(self) -> list[Any]:
        return list(self._items)


def _make_fake_order(
    *,
    order_id: int = 15,
    revision: int = 2,
    status: OrderStatus = OrderStatus.SENT,
    total_amount: Decimal = Decimal("900.00"),
    delivery_expected_at: datetime | None = None,
    client_email: str = "buyer@example.com",
    client_phone: str = "79001234567",
    items: list[Any] | None = None,
) -> Any:
    if items is None:
        items = [
            SimpleNamespace(
                line_id=uuid.uuid4(),
                category="Копчёная",
                sku="SKU-1",
                name="Скумбрия х/к",
                unit="кг",
                qty_requested=Decimal("2.000"),
                qty_fact=None,
                price=Decimal("450.00"),
            )
        ]
    return SimpleNamespace(
        pk=order_id,
        id=order_id,
        revision=revision,
        status=status,
        draft_name="На пятницу",
        total_amount=total_amount,
        submitted_at=datetime(2026, 12, 10, 8, 0, tzinfo=dt_timezone.utc),
        delivery_expected_at=delivery_expected_at,
        user=SimpleNamespace(email=client_email, phone=client_phone),
        items=_FakeItemsManager(items),
        get_status_display=lambda: OrderStatus(status).label,
    )


def _make_ctx(payload: dict[str, Any], *, task_id: int = 101) -> TaskContext:
    return TaskContext(
        task_id=task_id,
        task_type=SEND_ORDER_EMAIL_TASK_TYPE,
        schema_version=SEND_ORDER_EMAIL_SCHEMA_VERSION,
        payload=payload,
        attempts=1,
    )


def _read_xlsx_fact_by_line_id(xlsx_bytes: bytes) -> dict[str, Any]:
    wb = openpyxl.load_workbook(
        io.BytesIO(xlsx_bytes),
        read_only=True,
        data_only=False,
    )
    try:
        ws = wb.active
        assert ws is not None
        rows = list(ws.iter_rows(values_only=True))
    finally:
        wb.close()

    col_map = {
        str(val).strip(): idx
        for idx, val in enumerate(rows[0])
        if val is not None
    }
    qty_fact_idx = col_map["qty_fact"]
    line_id_idx = col_map["line_id"]
    facts: dict[str, Any] = {}
    for row in rows[1:]:
        raw_key = row[line_id_idx] if line_id_idx < len(row) else None
        if isinstance(raw_key, str) and not raw_key.startswith("meta:"):
            facts[raw_key] = row[qty_fact_idx] if qty_fact_idx < len(row) else None
    return facts


def _build_handler(
    *,
    mailer: _StubMailer,
    order_service: Any,
    cfg: OrderNotificationConfig,
    public_base_url: str = "https://uralsfish.ru",
) -> Any:
    handlers = build_task_handlers(
        mailer=mailer,
        order_service=order_service,
        public_base_url=public_base_url,
        order_notification_config_provider=lambda: cfg,
    )
    return handlers[(SEND_ORDER_EMAIL_TASK_TYPE, SEND_ORDER_EMAIL_SCHEMA_VERSION)]


@pytest.mark.parametrize(
    "bad_payload",
    [
        {"order_id": 0, "revision": 1, "trigger": "submitted", "recipient_kind": "internal"},
        {"order_id": True, "revision": 1, "trigger": "submitted", "recipient_kind": "internal"},
        {"order_id": 1, "revision": False, "trigger": "submitted", "recipient_kind": "internal"},
        {"order_id": 1, "revision": 0, "trigger": "submitted", "recipient_kind": "internal"},
        {"order_id": "1", "revision": 1, "trigger": "submitted", "recipient_kind": "internal"},
        {"order_id": 1, "revision": 1, "trigger": "submitted", "recipient_kind": "client"},
        {"order_id": 1, "revision": 1, "trigger": "ready", "recipient_kind": "internal"},
        {"order_id": 1, "revision": 1, "trigger": "cancelled", "recipient_kind": "client"},
        {"order_id": 1, "revision": 1, "trigger": "unknown", "recipient_kind": "internal"},
        {"order_id": 1, "revision": 1, "trigger": "cancelled", "recipient_kind": "internal"},
        {
            "order_id": 1,
            "revision": 1,
            "trigger": "cancelled",
            "recipient_kind": "internal",
            "actor_source": "robot",
        },
        {
            "order_id": 1,
            "revision": 1,
            "trigger": "submitted",
            "recipient_kind": "internal",
            "actor_source": "client",
        },
    ],
)
def test_order_email_handler_rejects_invalid_payload(bad_payload: dict[str, Any]) -> None:
    mailer = _StubMailer()
    service = MagicMock(spec=OrderService)
    handler = _build_handler(
        mailer=mailer,
        order_service=service,
        cfg=OrderNotificationConfig(orders_notify_emails=("ops@uralsfish.ru",)),
    )

    with pytest.raises(PermanentTaskError):
        handler(_make_ctx(bad_payload))
    assert mailer.sent == []


def test_order_email_handler_staleness_guard_and_not_found() -> None:
    mailer = _StubMailer()
    service = MagicMock(spec=OrderService)
    cfg = OrderNotificationConfig(orders_notify_emails=("ops@uralsfish.ru",))
    handler = _build_handler(mailer=mailer, order_service=service, cfg=cfg)

    # 1. Заявка не найдена
    service.get_order.side_effect = OrderNotFoundError("not found")
    res_missing = handler(
        _make_ctx(
            {"order_id": 10, "revision": 2, "trigger": "submitted", "recipient_kind": "internal"}
        )
    )
    assert res_missing == {"skipped": True, "reason": "not_found"}

    # 2. Устаревшая ревизия
    service.get_order.side_effect = None
    service.get_order.return_value = _make_fake_order(
        order_id=10, revision=3, status=OrderStatus.SENT
    )
    res_stale_rev = handler(
        _make_ctx(
            {"order_id": 10, "revision": 2, "trigger": "submitted", "recipient_kind": "internal"}
        )
    )
    assert res_stale_rev == {"skipped": True, "reason": "stale"}

    # 3. Другой статус при совпадении ревизии
    service.get_order.return_value = _make_fake_order(
        order_id=10, revision=2, status=OrderStatus.CANCELLED
    )
    res_stale_status = handler(
        _make_ctx(
            {"order_id": 10, "revision": 2, "trigger": "submitted", "recipient_kind": "internal"}
        )
    )
    assert res_stale_status == {"skipped": True, "reason": "stale"}
    assert mailer.sent == []


def test_order_email_handler_skips_when_disabled_at_runtime() -> None:
    mailer = _StubMailer()
    service = MagicMock(spec=OrderService)

    handler_empty_internal = _build_handler(
        mailer=mailer,
        order_service=service,
        cfg=OrderNotificationConfig(orders_notify_emails=()),
    )
    assert handler_empty_internal(
        _make_ctx(
            {"order_id": 10, "revision": 2, "trigger": "submitted", "recipient_kind": "internal"}
        )
    ) == {"skipped": True, "reason": "disabled"}

    handler_disabled_client = _build_handler(
        mailer=mailer,
        order_service=service,
        cfg=OrderNotificationConfig(notify_client_on_ready=False),
    )
    assert handler_disabled_client(
        _make_ctx(
            {"order_id": 10, "revision": 4, "trigger": "ready", "recipient_kind": "client"}
        )
    ) == {"skipped": True, "reason": "disabled"}

    service.get_order.assert_not_called()
    assert mailer.sent == []


def test_internal_submitted_attaches_prefilled_xlsx_and_uses_single_send_for_multiple_emails() -> None:
    mailer = _StubMailer()
    line_id = uuid.uuid4()
    fake_order = _make_fake_order(
        order_id=21,
        revision=2,
        status=OrderStatus.SENT,
        items=[
            SimpleNamespace(
                line_id=line_id,
                category="Копчёная",
                sku="SKU-7",
                name="Горбуша х/к",
                unit="кг",
                qty_requested=Decimal("2.500"),
                qty_fact=None,
                price=Decimal("420.00"),
            )
        ],
    )
    real_renderer = OpenpyxlOrderRenderer(template_path=settings.ORDER_TEMPLATE_PATH)
    order_service = OrderService(
        order_repository=MagicMock(),
        catalog_repository=MagicMock(),
        user_repository=MagicMock(),
        xlsx_renderer=real_renderer,
    )
    order_service.get_order = MagicMock(return_value=fake_order)  # type: ignore[method-assign]

    handler = _build_handler(
        mailer=mailer,
        order_service=order_service,
        cfg=OrderNotificationConfig(
            orders_notify_emails=("mgr1@uralsfish.ru", "mgr2@uralsfish.ru")
        ),
        public_base_url="https://uralsfish.ru/",
    )

    result = handler(
        _make_ctx(
            {"order_id": 21, "revision": 2, "trigger": "submitted", "recipient_kind": "internal"},
            task_id=555,
        )
    )

    assert result == {"sent": True}
    assert len(mailer.sent) == 1
    msg = mailer.sent[0]
    assert msg.task_id == 555
    assert msg.to_email == "mgr1@uralsfish.ru"
    assert msg.extra_to_emails == ("mgr2@uralsfish.ru",)
    assert "https://uralsfish.ru/admin/orders/order/21/change/" in msg.body_text
    assert "//admin" not in msg.body_text
    assert "buyer@example.com" in msg.body_text
    assert "79001234567" in msg.body_text

    assert len(msg.attachments) == 1
    att = msg.attachments[0]
    assert att.filename == "order_21_r2.xlsx"
    assert att.maintype == "application"
    assert att.subtype == "vnd.openxmlformats-officedocument.spreadsheetml.sheet"

    fact_by_line = _read_xlsx_fact_by_line_id(att.content)
    assert Decimal(str(fact_by_line[str(line_id)])) == Decimal("2.5")


def test_internal_confirmed_respects_attach_xlsx_flag_without_prefill() -> None:
    line_filled = uuid.uuid4()
    line_empty = uuid.uuid4()
    fake_order = _make_fake_order(
        order_id=30,
        revision=4,
        status=OrderStatus.IN_PROGRESS,
        items=[
            SimpleNamespace(
                line_id=line_filled,
                category="Солёная",
                sku="S-1",
                name="Сельдь",
                unit="кг",
                qty_requested=Decimal("3.000"),
                qty_fact=Decimal("2.250"),
                price=Decimal("250.00"),
            ),
            SimpleNamespace(
                line_id=line_empty,
                category="Солёная",
                sku="S-2",
                name="Форель",
                unit="кг",
                qty_requested=Decimal("1.000"),
                qty_fact=None,
                price=Decimal("900.00"),
            ),
        ],
    )
    real_renderer = OpenpyxlOrderRenderer(template_path=settings.ORDER_TEMPLATE_PATH)
    order_service = OrderService(
        order_repository=MagicMock(),
        catalog_repository=MagicMock(),
        user_repository=MagicMock(),
        xlsx_renderer=real_renderer,
    )
    order_service.get_order = MagicMock(return_value=fake_order)  # type: ignore[method-assign]

    # attach_xlsx=False -> без вложений
    mailer_no_att = _StubMailer()
    handler_no_att = _build_handler(
        mailer=mailer_no_att,
        order_service=order_service,
        cfg=OrderNotificationConfig(
            orders_notify_emails=("ops@uralsfish.ru",),
            confirmed_email_attach_xlsx=False,
        ),
    )
    handler_no_att(
        _make_ctx(
            {"order_id": 30, "revision": 4, "trigger": "confirmed", "recipient_kind": "internal"}
        )
    )
    assert mailer_no_att.sent[0].attachments == ()

    # attach_xlsx=True -> есть вложение, без предзаполнения из qty_requested
    mailer_with_att = _StubMailer()
    handler_with_att = _build_handler(
        mailer=mailer_with_att,
        order_service=order_service,
        cfg=OrderNotificationConfig(
            orders_notify_emails=("ops@uralsfish.ru",),
            confirmed_email_attach_xlsx=True,
        ),
    )
    handler_with_att(
        _make_ctx(
            {"order_id": 30, "revision": 4, "trigger": "confirmed", "recipient_kind": "internal"}
        )
    )
    assert len(mailer_with_att.sent[0].attachments) == 1
    fact_by_line = _read_xlsx_fact_by_line_id(mailer_with_att.sent[0].attachments[0].content)
    assert Decimal(str(fact_by_line[str(line_filled)])) == Decimal("2.25")
    assert fact_by_line[str(line_empty)] is None


def test_cancelled_and_client_triggers_have_no_attachments_and_format_delivery_and_actor() -> None:
    mailer = _StubMailer()
    service = MagicMock(spec=OrderService)
    cfg = OrderNotificationConfig(
        orders_notify_emails=("ops@uralsfish.ru",),
        notify_client_on_needs_confirmation=True,
        notify_client_on_confirmed=True,
        notify_client_on_ready=True,
    )
    handler = _build_handler(
        mailer=mailer,
        order_service=service,
        cfg=cfg,
        public_base_url="https://uralsfish.ru/",
    )

    # 1. internal cancelled с actor_source="client" и delivery_expected_at=None
    service.get_order.return_value = _make_fake_order(
        order_id=40,
        revision=5,
        status=OrderStatus.CANCELLED,
        delivery_expected_at=None,
    )
    handler(
        _make_ctx(
            {
                "order_id": 40,
                "revision": 5,
                "trigger": "cancelled",
                "recipient_kind": "internal",
                "actor_source": "client",
            }
        )
    )
    assert mailer.sent[-1].attachments == ()
    assert "Инициатор отмены: клиент" in mailer.sent[-1].body_text
    assert "Ожидаемая доставка:" not in mailer.sent[-1].body_text

    # 2. client needs_confirmation с UTC-временем -> Asia/Yekaterinburg (+05:00)
    service.get_order.return_value = _make_fake_order(
        order_id=41,
        revision=3,
        status=OrderStatus.NEEDS_CONFIRMATION,
        delivery_expected_at=datetime(2026, 12, 20, 10, 30, tzinfo=dt_timezone.utc),
    )
    handler(
        _make_ctx(
            {
                "order_id": 41,
                "revision": 3,
                "trigger": "needs_confirmation",
                "recipient_kind": "client",
            }
        )
    )
    client_msg = mailer.sent[-1]
    assert client_msg.to_email == "buyer@example.com"
    assert client_msg.extra_to_emails == ()
    assert client_msg.attachments == ()
    assert "Ожидаемая доставка: 20.12.2026 15:30" in client_msg.body_text
    assert "https://uralsfish.ru/account/orders/41/" in client_msg.body_text
    assert "//account" not in client_msg.body_text

    # 3. client confirmed и ready — также без вложений
    for trigger, status in (
        ("confirmed", OrderStatus.IN_PROGRESS),
        ("ready", OrderStatus.READY),
    ):
        service.get_order.return_value = _make_fake_order(
            order_id=42, revision=4, status=status
        )
        handler(
            _make_ctx(
                {
                    "order_id": 42,
                    "revision": 4,
                    "trigger": trigger,
                    "recipient_kind": "client",
                }
            )
        )
        assert mailer.sent[-1].attachments == ()


def test_order_render_error_maps_to_permanent_task_error() -> None:
    mailer = _StubMailer()
    service = MagicMock(spec=OrderService)
    service.get_order.return_value = _make_fake_order(
        order_id=50, revision=2, status=OrderStatus.SENT
    )
    service.render_order_xlsx.side_effect = OrderRenderError("broken template")
    handler = _build_handler(
        mailer=mailer,
        order_service=service,
        cfg=OrderNotificationConfig(orders_notify_emails=("ops@uralsfish.ru",)),
    )

    with pytest.raises(PermanentTaskError, match="broken template"):
        handler(
            _make_ctx(
                {"order_id": 50, "revision": 2, "trigger": "submitted", "recipient_kind": "internal"}
            )
        )
    assert mailer.sent == []
