"""
Иерархия прикладных исключений: ошибки импорта и валидации каталога, ошибки пакетов обмена,
нарушение контрольных сумм SHA256, пустой пакет ассортимента, невалидные токены
верификации/сброса пароля, превышение Rate Limit и ошибки капчи.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TypeAlias

RowError: TypeAlias = tuple[int | None, str]


def _format_row_errors(
    errors: Sequence[RowError],
    *,
    default_message: str,
    max_items: int = 3,
) -> str:
    if not errors:
        return default_message

    parts = [
        f"Строка {row}: {msg}" if row is not None else msg
        for row, msg in errors[:max_items]
    ]
    summary = "; ".join(parts)
    remaining = len(errors) - max_items
    if remaining > 0:
        summary = f"{summary} (+{remaining})"
    return summary


class FishWorkshopError(Exception):
    """Базовое исключение доменной логики приложения."""


class PriceNotAvailableError(FishWorkshopError):
    """Возбуждается при попытке отдачи или скачивания отсутствующего кэша прайса."""


class PriceRenderError(FishWorkshopError):
    """Ошибка генерации файла прайс-листа .xlsx (отсутствующий/поврежденный шаблон, маркеры, сбой openpyxl)."""


class CatalogImportError(FishWorkshopError):
    """Базовое исключение ошибок загрузки, разбора и валидации каталога."""


class CatalogFileTooLargeError(CatalogImportError):
    """
    Превышение лимита размера загружаемого файла каталога (сжатого в сервисе
    или суммарного распакованного объема архива в адаптере).
    """


class EmptyCatalogError(CatalogImportError):
    """Пустой слепок каталога (0 товарных строк); блокирует затирание таблицы Product."""


class CatalogParseError(CatalogImportError):
    """
    Ошибки уровня формата и адаптера: битый ZIP/XLSX, неверная сигнатура PK\\x03\\x04,
    отсутствующие колонки заголовка, невалидный формат даты или числа в ячейке.

    Атрибут `errors` содержит кортеж `(row_number, message)`, где `row_number=None`
    означает ошибку уровня файла или заголовка, а `int` — 1-based номер строки листа.
    """

    def __init__(self, errors: Sequence[RowError]) -> None:
        self.errors: tuple[RowError, ...] = tuple(errors)
        super().__init__(
            _format_row_errors(
                self.errors,
                default_message="Ошибка разбора файла каталога.",
            )
        )


class CatalogValidationError(CatalogImportError):
    """
    Нарушение доменных инвариантов каталога в прикладном сервисе (единообразно для
    ручного импорта .xlsx на Этапе 2 и пакета PRICE_SYNC на Этапе 12): дубликаты sku,
    отрицательная цена, пустые обязательные поля (sku, name, unit), превышение длин полей.

    Атрибут `errors` содержит кортеж `(row_number, message)` для построчной диагностики
    в админке и в ответе для 1С.
    """

    def __init__(self, errors: Sequence[RowError]) -> None:
        self.errors: tuple[RowError, ...] = tuple(errors)
        super().__init__(
            _format_row_errors(
                self.errors,
                default_message="Ошибка валидации данных каталога.",
            )
        )


class TaskExecutionError(FishWorkshopError):
    """Базовое исключение выполнения фоновой задачи."""


class TransientTaskError(TaskExecutionError):
    """Временный сбой — задача подлежит повтору с backoff до max_attempts."""


class PermanentTaskError(TaskExecutionError):
    """Постоянный сбой — немедленный перевод задачи в FAILED без ретраев."""


class CaptchaProviderError(FishWorkshopError):
    """Сетевой сбой, таймаут или 5xx провайдера капчи (отличается от невалидного токена)."""


class EmailDeliveryError(FishWorkshopError):
    """Базовая ошибка отправки Email через IMailer."""


class TransientDeliveryError(EmailDeliveryError, TransientTaskError):
    """4xx, 535 Auth, разрыв соединения, таймаут, OSError."""


class PermanentDeliveryError(EmailDeliveryError, PermanentTaskError):
    """5xx от SMTPSenderRefused, SMTPDataError, SMTPRecipientsRefused (5xx)."""        