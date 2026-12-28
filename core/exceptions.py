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


class AccountError(FishWorkshopError):
    """Базовое исключение сценариев управления учетной записью и B2C-модерацией."""


class EmailAlreadyExistsError(AccountError):
    """Учетная запись с таким Email уже зарегистрирована."""


class InvalidCredentialsError(AccountError):
    """Неверный Email/пароль или учетная запись деактивирована."""


class PasswordValidationError(AccountError):
    """Пароль не соответствует требованиям политики безопасности."""

    def __init__(self, messages: Sequence[str]) -> None:
        self.messages: tuple[str, ...] = tuple(messages)
        super().__init__("; ".join(self.messages) or "Недопустимый пароль.")


class EmailNotVerifiedError(AccountError):
    """Операция требует предварительного подтверждения Email."""


class InvalidPhoneError(AccountError):
    """Номер телефона не соответствует строгому формату РФ (7XXXXXXXXXX)."""


class PhoneRequiredForOrderAccessError(AccountError):
    """Запрос допуска к B2C-заявкам невозможен без номера телефона."""


class OrderAccessAlreadyRequestedError(AccountError):
    """Заявка на допуск уже находится на рассмотрении (status=pending)."""


class OrderAccessAlreadyGrantedError(AccountError):
    """Допуск к B2C-заявкам уже подтвержден (status=approved)."""


class ActionTokenError(AccountError):
    """Базовая ошибка проверки OTP-кода или одноразовой ссылки."""


class ActionTokenInvalidError(ActionTokenError):
    """Неверный OTP-код или несуществующий токен."""


class ActionTokenExpiredError(ActionTokenError):
    """Срок действия OTP-кода или одноразовой ссылки истек либо токен уже использован."""


class ActionTokenAttemptsExceededError(ActionTokenError):
    """Исчерпан лимит попыток ввода OTP-кода."""


class ResendCooldownError(AccountError):
    """Повторная отправка кода запрошена раньше истечения интервала охлаждения."""

    def __init__(self, retry_after_seconds: int) -> None:
        self.retry_after_seconds = max(1, retry_after_seconds)
        super().__init__(
            f"Повторная отправка возможна через {self.retry_after_seconds} сек."
        )


class RateLimitExceededError(FishWorkshopError):
    """Превышен лимит частоты запросов по IP или Email."""


class CaptchaValidationError(FishWorkshopError):
    """Токен капчи отсутствует или не прошел серверную проверку."""


class ExchangeError(FishWorkshopError):
    """Базовое исключение интеграционной шины 1С <-> Django."""


class ExchangePacketConflictError(ExchangeError):
    """Повторный packet_id с отличным каноническим payload_sha256 (HTTP 409)."""


class ExchangeUnsupportedEventError(ExchangeError):
    """Незарегистрированная пара (event_type, schema_version) в диспетчере обмена."""  

class OrderError(FishWorkshopError):
    """Базовое исключение контура B2C-заявок (Этап 8)."""


class OrderNotFoundError(OrderError):
    """Заявка не найдена или не принадлежит текущему пользователю."""


class OrderAccessDeniedError(OrderError):
    """У пользователя отсутствует подтвержденный допуск (OrderAccessStatus.APPROVED)."""


class OrderProductNotFoundError(OrderError):
    """Позиция каталога (category, sku) не найдена в актуальном прайсе."""


class OrderItemNotFoundError(OrderError):
    """Строка заявки с указанным line_id не найдена."""


class OrderInvalidStateError(OrderError):
    """Операция или переход статуса недопустимы в текущем состоянии заявки."""


class OrderEmptyError(OrderError):
    """Невозможно оформить заявку без позиций."""


class OrderRevisionConflictError(OrderError):
    """
    Конфликт версий заявки (expected_revision / base_revision != order.revision).
    В веб-формах и админке требует перечитать заявку; в 1С REST API маппится на HTTP 409 (revision_conflict).
    """

    def __init__(self, expected_revision: int, actual_revision: int) -> None:
        self.expected_revision = expected_revision
        self.actual_revision = actual_revision
        super().__init__(
            "Заявка была изменена другим действием "
            f"(ожидалась ревизия {expected_revision}, актуальная — {actual_revision})."
        )


class OrderValidationError(OrderError):
    """Невалидные значения полей заявки (количество, цена, дата доставки)."""


class OrderRenderError(OrderError):
    """Ошибка генерации файла заявки .xlsx (шаблон, маркеры, сбой openpyxl)."""


class OrderFactFileTooLargeError(OrderError):
    """Превышение лимита размера файла факта по заявке (сжатого или распакованного)."""


class OrderFactParseError(OrderError):
    """Ошибки формата .xlsx при обратной загрузке факта по заявке (Этап 8.3)."""

    def __init__(self, errors: Sequence[RowError]) -> None:
        self.errors: tuple[RowError, ...] = tuple(errors)
        super().__init__(
            _format_row_errors(
                self.errors,
                default_message="Ошибка разбора файла факта по заявке.",
            )
        )


class OrderFactValidationError(OrderError):
    """Нарушение доменных инвариантов при применении факта/цен (Этапы 8.1, 8.3, 8.4)."""

    def __init__(self, errors: Sequence[RowError]) -> None:
        self.errors: tuple[RowError, ...] = tuple(errors)
        super().__init__(
            _format_row_errors(
                self.errors,
                default_message="Ошибка валидации фактических данных по заявке.",
            )
        )


class ApiClientError(FishWorkshopError):
    """Базовое исключение управления и аутентификации сервисных API-клиентов."""


class ApiClientNotFoundError(ApiClientError):
    """Сервисный API-клиент с указанным идентификатором не найден."""


class ApiClientUsernameExistsError(ApiClientError):
    """Сервисный API-клиент с таким username уже существует."""


class ApiClientValidationError(ApiClientError):
    """Невалидные параметры сервисного API-клиента (username, name, scopes)."""


class InsufficientScopeError(ApiClientError):
    """Аутентифицированный API-клиент не имеет требуемого scope (HTTP 403)."""

    def __init__(self, required_scope: str) -> None:
        self.required_scope = required_scope
        super().__init__(
            f"Недостаточно прав для операции (требуется scope '{required_scope}')."
        )             