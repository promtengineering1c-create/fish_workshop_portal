"""
Чистая валидация и нормализация номеров телефонов РФ в канонический формат +7XXXXXXXXXX.
"""

from __future__ import annotations

import re

from core.exceptions import InvalidPhoneError

_ALLOWED_PHONE_RE = re.compile(r"^\+?[0-9 \t\u00a0()-]+$")
_RU_PHONE_DIGITS_LEN = 11


def normalize_ru_phone(raw: str) -> str:
    """
    Приводит номер РФ (префиксы 8, 7, +7) к каноническому виду '+7XXXXXXXXXX'.
    Отклоняет мусорные символы, '+8', иные коды стран и неверную длину.
    """
    if not isinstance(raw, str):
        raise InvalidPhoneError("Номер телефона должен быть строкой.")

    stripped = raw.strip()
    if not stripped or not _ALLOWED_PHONE_RE.fullmatch(stripped):
        raise InvalidPhoneError(
            "Введите российский номер телефона в формате +7 (999) 123-45-67."
        )

    digits = "".join(ch for ch in stripped if "0" <= ch <= "9")
    if len(digits) != _RU_PHONE_DIGITS_LEN:
        raise InvalidPhoneError(
            "Российский номер телефона должен содержать 11 цифр (начиная с +7, 7 или 8)."
        )

    if stripped.startswith("+"):
        if digits[0] != "7":
            raise InvalidPhoneError(
                "Международный формат для РФ должен начинаться с +7."
            )
    elif digits[0] not in ("7", "8"):
        raise InvalidPhoneError(
            "Российский номер телефона должен начинаться с +7, 7 или 8."
        )

    return f"+7{digits[1:]}"