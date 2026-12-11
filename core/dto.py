"""
Транспортно-независимые неизменяемые DTO ядра.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any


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


@dataclass(frozen=True, slots=True)
class TaskContext:
    """Срез фоновой задачи для обработчика без передачи ORM-модели."""

    task_id: int
    task_type: str
    schema_version: int
    payload: dict[str, Any]
    attempts: int    