"""
Транспортно-независимые неизменяемые DTO ядра.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal, TypeAlias
from uuid import UUID


OrderActorSource: TypeAlias = Literal["client", "admin", "1c"]
OrderFactSource: TypeAlias = Literal["admin", "1c"]


@dataclass(frozen=True, slots=True)
class CatalogItem:
    """
    Строка плоского слепка прайс-листа.
    Единый контракт для ручного импорта .xlsx (Этап 2) и JSON-пакета PRICE_SYNC (Этап 12).
    """

    price_date: date
    category: str
    sku: str
    name: str
    unit: str
    price: Decimal
    source_row: int | None = None


@dataclass(frozen=True, slots=True)
class CatalogSyncResult:
    """Результат успешной транзакционной замены каталога."""

    imported_count: int
    actual_date: date
    warnings: tuple[tuple[int | None, str], ...] = ()


@dataclass(frozen=True, slots=True)
class CatalogGroup:
    """Группа позиций витрины (category=None — позиции без категории)."""

    category: str | None
    items: tuple[CatalogItem, ...]


@dataclass(frozen=True, slots=True)
class CatalogShowcase:
    """Срез витрины для отображения экранного прайса."""

    actual_date: date | None
    groups: tuple[CatalogGroup, ...]
    total_count: int
    unfiltered_count: int


@dataclass(frozen=True, slots=True)
class PriceDocument:
    """
    Неизменяемый срез данных для генерации розничного прайс-листа (.xlsx).
    Изолирует рендерер от веб-полей витрины и гарантирует наличие даты актуальности (ADR-006).
    """

    actual_date: date
    groups: tuple[CatalogGroup, ...]

@dataclass(frozen=True, slots=True)
class EmailAttachment:
    """Бинарное вложение для отправки через IMailer."""

    filename: str
    content: bytes
    maintype: str
    subtype: str


@dataclass(frozen=True, slots=True)
class EmailMessageData:
    """Транспортно-независимый контракт исходящего письма (ADR-004)."""

    task_id: int
    to_email: str
    subject: str
    body_text: str
    body_html: str | None = None
    attachments: tuple[EmailAttachment, ...] = ()
    extra_to_emails: tuple[str, ...] = ()

    @property
    def all_recipients(self) -> tuple[str, ...]:
        """Возвращает всех получателей без case-insensitive дублей с сохранением порядка."""
        seen: set[str] = set()
        result: list[str] = []
        for raw in (self.to_email, *self.extra_to_emails):
            cleaned = raw.strip()
            if not cleaned:
                continue
            key = cleaned.casefold()
            if key not in seen:
                seen.add(key)
                result.append(cleaned)
        return tuple(result)


@dataclass(frozen=True, slots=True)
class OrderNotificationConfig:
    """Актуальные настройки Email-уведомлений по B2C-заявкам (ADR-008)."""

    orders_notify_emails: tuple[str, ...] = ()
    confirmed_email_attach_xlsx: bool = False
    notify_client_on_needs_confirmation: bool = True
    notify_client_on_confirmed: bool = False
    notify_client_on_ready: bool = True


@dataclass(frozen=True, slots=True)
class TaskContext:
    """Срез фоновой задачи для обработчика без передачи ORM-модели."""

    task_id: int
    task_type: str
    schema_version: int
    payload: dict[str, Any]
    attempts: int  

@dataclass(frozen=True, slots=True)
class OrderFactLineData:
    """
    Фактическое количество и цена по одной строке заявки (идентификация строго по line_id).
    Единый контракт для формы /admin/ (8.1), парсера .xlsx (8.3) и ORDER_SYNC (8.4).
    """

    line_id: UUID
    qty_fact: Decimal
    price: Decimal
    source_row: int | None = None


@dataclass(frozen=True, slots=True)
class OrderFactUpdateData:
    """
    Транспортно-независимый пакет обновления факта, цен и времени доставки по заявке.
    """

    order_id: int
    base_revision: int
    delivery_expected_at: datetime | None
    items: tuple[OrderFactLineData, ...]

@dataclass(frozen=True, slots=True)
class OrderXlsxLine:
    """Строка B2C-заявки для рендеринга в round-trip бланк .xlsx (Этап 8.2)."""

    line_id: UUID
    category: str
    sku: str
    name: str
    unit: str
    qty_requested: Decimal
    qty_fact: Decimal | None
    price: Decimal


@dataclass(frozen=True, slots=True)
class OrderXlsxDocument:
    """
    Неизменяемый срез данных для генерации бланка B2C-заявки (.xlsx).
    Изолирует рендерер от ORM-моделей Order / OrderItem (ADR-006).
    """

    order_id: int
    base_revision: int
    status_label: str
    client_email: str
    client_phone: str
    draft_name: str
    submitted_at: datetime | None
    delivery_expected_at: datetime | None
    items: tuple[OrderXlsxLine, ...]
    prefill_fact_from_requested: bool = False          