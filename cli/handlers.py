"""
Реестр обработчиков фоновых задач по парам (task_type, schema_version) (ADR-004).
Изолирует диспетчеризацию и прикладные вызовы от слоя db/tasks/.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
import logging
from typing import Any, TypeAlias

from django.urls import reverse
from django.utils import timezone

from core.dto import (
    EmailAttachment,
    EmailMessageData,
    OrderNotificationConfig,
    TaskContext,
)
from core.exceptions import (
    OrderNotFoundError,
    OrderRenderError,
    PermanentTaskError,
)
from core.interfaces import IMailer
from db.orders.models import Order, OrderStatus
from services.order_service import OrderService

logger = logging.getLogger(__name__)

TaskHandler: TypeAlias = Callable[[TaskContext], dict[str, Any] | None]
TaskHandlerKey: TypeAlias = tuple[str, int]
TaskHandlerRegistry: TypeAlias = dict[TaskHandlerKey, TaskHandler]

SEND_EMAIL_TASK_TYPE = "send_email"
SEND_EMAIL_SCHEMA_VERSION = 1
SEND_ORDER_EMAIL_TASK_TYPE = "send_order_email"
SEND_ORDER_EMAIL_SCHEMA_VERSION = 1

_XLSX_MAINTYPE = "application"
_XLSX_SUBTYPE = "vnd.openxmlformats-officedocument.spreadsheetml.sheet"

_ALLOWED_ORDER_EMAIL_PAIRS: frozenset[tuple[str, str]] = frozenset(
    {
        ("internal", "submitted"),
        ("internal", "confirmed"),
        ("internal", "cancelled"),
        ("client", "needs_confirmation"),
        ("client", "confirmed"),
        ("client", "ready"),
    }
)
_EXPECTED_STATUS_BY_TRIGGER: dict[str, OrderStatus] = {
    "submitted": OrderStatus.SENT,
    "needs_confirmation": OrderStatus.NEEDS_CONFIRMATION,
    "confirmed": OrderStatus.IN_PROGRESS,
    "ready": OrderStatus.READY,
    "cancelled": OrderStatus.CANCELLED,
}
_ACTOR_SOURCE_LABELS: dict[str, str] = {
    "client": "клиент",
    "admin": "менеджер (админ-панель)",
    "1c": "1С",
}

def _handle_ping(ctx: TaskContext) -> dict[str, Any]:
    """Системный noop-обработчик для E2E-проверки очереди, lease и heartbeat."""
    return {
        "ok": True,
        "task_id": ctx.task_id,
        "attempt": ctx.attempts,
        "echo": ctx.payload,
    }


def _parse_send_email_payload(
    ctx: TaskContext,
    *,
    now: datetime,
) -> EmailMessageData:
    payload = ctx.payload
    to_email = payload.get("to_email")
    subject = payload.get("subject")
    body_text = payload.get("body_text")
    body_html = payload.get("body_html")
    expires_at_raw = payload.get("expires_at")

    if not isinstance(to_email, str) or not to_email.strip():
        raise PermanentTaskError("Поле payload.to_email должно быть непустой строкой.")
    if not isinstance(subject, str) or not subject.strip():
        raise PermanentTaskError("Поле payload.subject должно быть непустой строкой.")
    if not isinstance(body_text, str) or not body_text:
        raise PermanentTaskError("Поле payload.body_text должно быть непустой строкой.")
    if body_html is not None and not isinstance(body_html, str):
        raise PermanentTaskError("Поле payload.body_html должно быть строкой или None.")

    if expires_at_raw is not None:
        if not isinstance(expires_at_raw, str):
            raise PermanentTaskError("Поле payload.expires_at должно быть ISO-8601 строкой.")
        try:
            expires_at = datetime.fromisoformat(expires_at_raw)
        except ValueError as exc:
            raise PermanentTaskError(
                f"Некорректный формат payload.expires_at: {expires_at_raw!r}"
            ) from exc
        if expires_at.tzinfo is None:
            raise PermanentTaskError("Поле payload.expires_at должно содержать часовой пояс.")
        if expires_at <= now:
            raise PermanentTaskError("Срок актуальности письма (expires_at) истек.")

    return EmailMessageData(
        task_id=ctx.task_id,
        to_email=to_email.strip(),
        subject=subject.strip(),
        body_text=body_text,
        body_html=body_html,
    )


def _make_send_email_handler(
    *,
    mailer: IMailer,
    now_fn: Callable[[], datetime],
) -> TaskHandler:
    def _handle_send_email(ctx: TaskContext) -> dict[str, Any]:
        message = _parse_send_email_payload(ctx, now=now_fn())
        mailer.send(message)
        return {"sent": True}

    return _handle_send_email

def _parse_order_email_payload(
    ctx: TaskContext,
) -> tuple[int, int, str, str, str | None]:
    payload = ctx.payload
    order_id = payload.get("order_id")
    revision = payload.get("revision")
    trigger = payload.get("trigger")
    recipient_kind = payload.get("recipient_kind")
    actor_source = payload.get("actor_source")

    if isinstance(order_id, bool) or not isinstance(order_id, int) or order_id < 1:
        raise PermanentTaskError("Поле payload.order_id должно быть целым числом >= 1.")
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
        raise PermanentTaskError("Поле payload.revision должно быть целым числом >= 1.")
    if not isinstance(recipient_kind, str) or not isinstance(trigger, str):
        raise PermanentTaskError(
            "Поля payload.recipient_kind и payload.trigger должны быть строками."
        )
    if (recipient_kind, trigger) not in _ALLOWED_ORDER_EMAIL_PAIRS:
        raise PermanentTaskError(
            f"Недопустимая комбинация (recipient_kind={recipient_kind!r}, trigger={trigger!r})."
        )

    if trigger == "cancelled":
        if not isinstance(actor_source, str) or actor_source not in _ACTOR_SOURCE_LABELS:
            raise PermanentTaskError(
                "Для trigger='cancelled' поле payload.actor_source должно быть одним из: client, admin, 1c."
            )
    elif actor_source is not None:
        raise PermanentTaskError(
            f"Поле payload.actor_source не допускается для trigger={trigger!r}."
        )

    return order_id, revision, trigger, recipient_kind, actor_source


def _is_order_notification_enabled(
    cfg: OrderNotificationConfig,
    *,
    recipient_kind: str,
    trigger: str,
) -> bool:
    if recipient_kind == "internal":
        return bool(cfg.orders_notify_emails)
    if trigger == "needs_confirmation":
        return cfg.notify_client_on_needs_confirmation
    if trigger == "confirmed":
        return cfg.notify_client_on_confirmed
    if trigger == "ready":
        return cfg.notify_client_on_ready
    return False


def _build_order_email_content(
    order: Order,
    *,
    trigger: str,
    recipient_kind: str,
    actor_source: str | None,
    public_base_url: str,
) -> tuple[str, str]:
    subjects: dict[tuple[str, str], str] = {
        ("internal", "submitted"): f"Заявка #{order.pk} — новая заявка от клиента",
        ("internal", "confirmed"): f"Заявка #{order.pk} — подтверждена клиентом",
        ("internal", "cancelled"): f"Заявка #{order.pk} — отменена",
        ("client", "needs_confirmation"): f"Заявка #{order.pk} — уточнены факт и цены, требуется подтверждение",
        ("client", "confirmed"): f"Заявка #{order.pk} — принята в работу",
        ("client", "ready"): f"Заявка #{order.pk} — готова к выдаче",
    }
    subject = subjects[(recipient_kind, trigger)]

    path = (
        reverse("admin:orders_order_change", args=[order.pk])
        if recipient_kind == "internal"
        else reverse("web:order_detail", kwargs={"order_id": order.pk})
    )
    base = public_base_url.strip().rstrip("/")
    order_url = f"{base}{path}" if base else path

    lines = [
        f"Заявка #{order.pk} (ревизия {order.revision})",
        f"Статус: {order.get_status_display()}",
        f"Итоговая сумма: {order.total_amount} ₽",
    ]
    if order.delivery_expected_at is not None:
        local_delivery = timezone.localtime(order.delivery_expected_at)
        lines.append(f"Ожидаемая доставка: {local_delivery:%d.%m.%Y %H:%M}")
    if trigger == "cancelled" and actor_source is not None:
        lines.append(f"Инициатор отмены: {_ACTOR_SOURCE_LABELS[actor_source]}")
    if recipient_kind == "internal":
        client_email = getattr(order.user, "email", "") or ""
        client_phone = getattr(order.user, "phone", "") or ""
        lines.append(f"Клиент: {client_email}")
        if client_phone:
            lines.append(f"Телефон: {client_phone}")
    lines.append(f"Открыть заявку: {order_url}")

    return subject, "\n".join(lines)


def _make_send_order_email_handler(
    *,
    mailer: IMailer,
    order_service: OrderService,
    public_base_url: str,
    config_provider: Callable[[], OrderNotificationConfig],
) -> TaskHandler:
    def _handle_send_order_email(ctx: TaskContext) -> dict[str, Any]:
        order_id, payload_revision, trigger, recipient_kind, actor_source = (
            _parse_order_email_payload(ctx)
        )

        cfg = config_provider()
        if not _is_order_notification_enabled(
            cfg,
            recipient_kind=recipient_kind,
            trigger=trigger,
        ):
            logger.info(
                "Skipping task #%s (send_order_email): disabled by settings "
                "(order_id=%s, recipient_kind=%s, trigger=%s)",
                ctx.task_id,
                order_id,
                recipient_kind,
                trigger,
            )
            return {"skipped": True, "reason": "disabled"}

        try:
            order = order_service.get_order(
                order_id,
                select_user=True,
                prefetch_items=True,
            )
        except OrderNotFoundError:
            logger.info(
                "Skipping task #%s (send_order_email): order #%s not found",
                ctx.task_id,
                order_id,
            )
            return {"skipped": True, "reason": "not_found"}

        expected_status = _EXPECTED_STATUS_BY_TRIGGER[trigger]
        if order.revision != payload_revision or order.status != expected_status:
            logger.info(
                "Skipping task #%s (send_order_email): stale order #%s "
                "(expected rev=%s/status=%s, actual rev=%s/status=%s)",
                ctx.task_id,
                order.pk,
                payload_revision,
                expected_status,
                order.revision,
                order.status,
            )
            return {"skipped": True, "reason": "stale"}

        attachments: tuple[EmailAttachment, ...] = ()
        if recipient_kind == "internal" and (
            trigger == "submitted"
            or (trigger == "confirmed" and cfg.confirmed_email_attach_xlsx)
        ):
            try:
                xlsx_bytes = order_service.render_order_xlsx(
                    order,
                    prefill_fact_if_sent=(trigger == "submitted"),
                )
            except OrderRenderError as exc:
                raise PermanentTaskError(
                    f"Ошибка рендеринга .xlsx для заявки #{order.pk}: {exc}"
                ) from exc
            attachments = (
                EmailAttachment(
                    filename=f"order_{order.pk}_r{order.revision}.xlsx",
                    content=xlsx_bytes,
                    maintype=_XLSX_MAINTYPE,
                    subtype=_XLSX_SUBTYPE,
                ),
            )

        if recipient_kind == "internal":
            to_email = cfg.orders_notify_emails[0]
            extra_to_emails = cfg.orders_notify_emails[1:]
        else:
            client_email = (getattr(order.user, "email", "") or "").strip()
            if not client_email:
                raise PermanentTaskError(
                    f"У клиента заявки #{order.pk} не указан Email."
                )
            to_email = client_email
            extra_to_emails = ()

        subject, body_text = _build_order_email_content(
            order,
            trigger=trigger,
            recipient_kind=recipient_kind,
            actor_source=actor_source,
            public_base_url=public_base_url,
        )
        mailer.send(
            EmailMessageData(
                task_id=ctx.task_id,
                to_email=to_email,
                extra_to_emails=extra_to_emails,
                subject=subject,
                body_text=body_text,
                attachments=attachments,
            )
        )
        return {"sent": True}

    return _handle_send_order_email

def build_task_handlers(
    *,
    mailer: IMailer,
    now_fn: Callable[[], datetime] = timezone.now,
    order_service: OrderService | None = None,
    public_base_url: str = "",
    order_notification_config_provider: Callable[[], OrderNotificationConfig]
    | None = None,
) -> TaskHandlerRegistry:
    """
    Собирает карту поддерживаемых текущей версией воркера обработчиков.
    """
    handlers: TaskHandlerRegistry = {
        ("ping", 1): _handle_ping,
        (SEND_EMAIL_TASK_TYPE, SEND_EMAIL_SCHEMA_VERSION): _make_send_email_handler(
            mailer=mailer,
            now_fn=now_fn,
        ),
    }
    if order_service is not None:
        provider = (
            order_notification_config_provider
            if order_notification_config_provider is not None
            else OrderNotificationConfig
        )
        handlers[(SEND_ORDER_EMAIL_TASK_TYPE, SEND_ORDER_EMAIL_SCHEMA_VERSION)] = (
            _make_send_order_email_handler(
                mailer=mailer,
                order_service=order_service,
                public_base_url=public_base_url,
                config_provider=provider,
            )
        )
    return handlers