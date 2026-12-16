"""
Протоколы и ABC-интерфейсы для внешних зависимостей: IStorage (save/load/delete/exists),
ICatalogXlsxParser, IXlsxRenderer, IRateLimiter, ICaptchaProvider, IMailer, IExchangeGateway,
IChannelAdapter (задел под бот MAX в Релизе 1.2).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import BinaryIO

from core.dto import (
    CatalogItem,
    EmailMessageData,
    OrderFactUpdateData,
    OrderXlsxDocument,
    PriceDocument,
)


class IStorage(ABC):
    """
    Интерфейс абстрактного хранилища (ключ-значение).
    Изолирует бизнес-логику от конкретной реализации (локальная ФС, S3).
    """

    @abstractmethod
    def save(self, key: str, data: bytes) -> None:
        """Сохраняет бинарные данные по указанному ключу (атомарно)."""

    @abstractmethod
    def load(self, key: str) -> bytes:
        """Читает и возвращает бинарные данные по ключу."""

    @abstractmethod
    def delete(self, key: str) -> None:
        """Удаляет данные по ключу (без ошибок, если ключа нет)."""

    @abstractmethod
    def exists(self, key: str) -> bool:
        """Проверяет физическое наличие данных по ключу."""


class ICatalogXlsxParser(ABC):
    """
    Интерфейс адаптера чтения плоского каталога из бинарного потока .xlsx.
    Изолирует прикладные сервисы от реализации openpyxl и формат-специфичных проверок.
    """

    @abstractmethod
    def parse(self, stream: BinaryIO) -> list[CatalogItem]:
        """Разбирает seekable-поток .xlsx в список CatalogItem в исходном порядке строк."""


class IXlsxRenderer(ABC):
    """
    Интерфейс адаптера генерации розничного .xlsx прайс-листа из PriceDocument.
    Изолирует прикладные сервисы от openpyxl и структуры мастер-шаблона (ADR-001, ADR-006).
    """

    @abstractmethod
    def render(self, document: PriceDocument) -> bytes:
        """Рендерит PriceDocument в готовый бинарный .xlsx-файл."""


class IOrderXlsxRenderer(ABC):
    """
    Интерфейс адаптера генерации round-trip .xlsx бланка B2C-заявки из OrderXlsxDocument.
    Изолирует прикладные сервисы от openpyxl и структуры order_template.xlsx (ADR-006).
    """

    @abstractmethod
    def render(self, document: OrderXlsxDocument) -> bytes:
        """Рендерит OrderXlsxDocument в готовый бинарный .xlsx-файл в памяти."""


class IOrderFactXlsxParser(ABC):
    """
    Интерфейс адаптера обратной загрузки факта, цен и доставки по B2C-заявке из .xlsx.
    Изолирует прикладные сервисы от openpyxl и формат-специфичных проверок (ADR-006).
    """

    @abstractmethod
    def parse(self, stream: BinaryIO) -> OrderFactUpdateData:
        """Разбирает seekable-поток .xlsx в OrderFactUpdateData (строго по line_id)."""


class IRateLimiter(ABC):
    """
    Интерфейс скользящего окна Rate Limiting (ADR-007).
    Изолирует бизнес-логику от реализации на Redis.
    """

    @abstractmethod
    def allow(
        self,
        key: str,
        *,
        limit: int | None = None,
        window_seconds: int = 60,
        fail_closed: bool = False,
    ) -> bool:
        """
        Проверяет допустимость запроса в скользящем окне.
        Если limit is None — применяется лимит по умолчанию из конфигурации.
        При сбое бэкенда: True (fail_closed=False) или False (fail_closed=True).
        """


class ILoginLockout(ABC):
    """
    Интерфейс временной блокировки входа после серии неверных паролей (ADR-007).
    Изолирует контроллеры аутентификации от реализации счетчиков в Redis.
    """

    @abstractmethod
    def get_retry_after(self, key: str) -> int:
        """
        Возвращает остаток блокировки в секундах (0, если блокировка не активна
        или при сбое бэкенда в режиме fail-open).
        """

    @abstractmethod
    def record_failure(self, key: str) -> int:
        """
        Фиксирует неудачную попытку входа. Возвращает длительность блокировки в секундах,
        если достигнут порог попыток, иначе 0.
        """

    @abstractmethod
    def reset(self, key: str) -> None:
        """Сбрасывает счетчик неудачных попыток и блокировку после успешного входа."""

class ICaptchaProvider(ABC):
    """
    Интерфейс серверной проверки токенов капчи (ADR-007).
    """

    @abstractmethod
    def verify(self, token: str, client_ip: str) -> bool:
        """
        Возвращает True при валидном токене, False при пустом/невалидном.
        При сетевом сбое, таймауте или 5xx провайдера выбрасывает CaptchaProviderError.
        """


class IMailer(ABC):
    """
    Интерфейс отправки транзакционных писем с детерминированным Message-ID (ADR-004).
    """

    @abstractmethod
    def send(self, message: EmailMessageData) -> None:
        """
        Отправляет письмо с заголовком Message-ID из message.task_id.
        Таймаут сетевой операции ограничен <= 15s (укладывается в stop_grace_period=30s).
        Выбрасывает TransientDeliveryError или PermanentDeliveryError.
        """        