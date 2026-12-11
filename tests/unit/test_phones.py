"""Unit-тесты нормализации РФ-телефонов (core.phones.normalize_ru_phone)."""

from __future__ import annotations

import pytest

from core.exceptions import InvalidPhoneError
from core.phones import normalize_ru_phone


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("+79991234567", "+79991234567"),
        ("89991234567", "+79991234567"),
        ("79991234567", "+79991234567"),
        ("+7 (999) 123-45-67", "+79991234567"),
        ("8 (3435) 12-34-56", "+73435123456"),
        ("  +7-912-345-67-89  ", "+79123456789"),
        ("8 900 000 00 00", "+79000000000"),
    ],
)
def test_normalize_ru_phone_valid(raw: str, expected: str) -> None:
    assert normalize_ru_phone(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "9991234567",          # 10 цифр без кода страны
        "+7999123456",         # 10 цифр
        "+799912345678",       # 12 цифр
        "+19991234567",        # не РФ-префикс
        "+380991234567",       # не РФ-префикс
        "99991234567",         # начинается с 9
        "+7 (999) 123-45-ab",  # посторонние буквы
        "++79991234567",       # двойной плюс
        "8+9991234567",        # плюс в середине
    ],
)
def test_normalize_ru_phone_invalid(raw: str) -> None:
    with pytest.raises(InvalidPhoneError):
        normalize_ru_phone(raw)