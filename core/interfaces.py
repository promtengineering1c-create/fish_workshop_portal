"""
Протоколы и ABC-интерфейсы для внешних зависимостей: IStorage (save/load/delete/exists),
ICatalogXlsxParser, IXlsxRenderer, ICaptchaProvider, IMailer, IExchangeGateway, IChannelAdapter
(задел под бот MAX в Релизе 1.2).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import BinaryIO

from core.dto import CatalogItem, PriceDocument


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