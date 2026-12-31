"""
Чистые криптографические примитивы ядра: генерация и хеширование одноразовых токенов
без инфраструктурных зависимостей (ADR-007).
"""

from __future__ import annotations

import hashlib
import hmac
import secrets

DEFAULT_TOKEN_BYTES = 32
MIN_TOKEN_BYTES = 16
DEFAULT_OTP_DIGITS = 6
MIN_OTP_DIGITS = 4
MAX_OTP_DIGITS = 10


def generate_token(nbytes: int = DEFAULT_TOKEN_BYTES) -> str:
    """Генерирует криптостойкий URL-безопасный токен заданной энтропии в байтах."""
    if nbytes < MIN_TOKEN_BYTES:
        raise ValueError(
            f"nbytes must be >= {MIN_TOKEN_BYTES} for cryptographic tokens, got {nbytes}"
        )
    return secrets.token_urlsafe(nbytes)


def hash_token(raw_token: str) -> str:
    """Возвращает SHA-256 hex-дайджест токена для хранения в БД."""
    if not raw_token:
        raise ValueError("raw_token must be a non-empty string")
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def verify_token_hash(raw_token: str, stored_hash: str) -> bool:
    """Сравнивает SHA-256 хеш переданного токена с сохранённым за постоянное время."""
    if not raw_token or not stored_hash:
        return False
    return hmac.compare_digest(hash_token(raw_token), stored_hash)


def generate_otp_code(digits: int = DEFAULT_OTP_DIGITS) -> str:
    """Генерирует криптостойкий цифровой OTP-код фиксированной длины с ведущими нулями."""
    if isinstance(digits, bool) or not MIN_OTP_DIGITS <= digits <= MAX_OTP_DIGITS:
        raise ValueError(
            f"digits must be between {MIN_OTP_DIGITS} and {MAX_OTP_DIGITS}, got {digits!r}"
        )
    return f"{secrets.randbelow(10**digits):0{digits}d}"


def hash_otp_code(
    user_id: int,
    purpose: str,
    code: str,
    *,
    secret: str,
) -> str:
    """Возвращает HMAC-SHA256 hex-дайджест OTP-кода с доменной привязкой к user_id и purpose."""
    if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id <= 0:
        raise ValueError("user_id must be a positive integer")
    if not purpose or not code or not secret:
        raise ValueError("purpose, code and secret must be non-empty strings")
    message = f"otp:{user_id}:{purpose}:{code}".encode("utf-8")
    return hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()


def verify_otp_hash(
    user_id: int,
    purpose: str,
    code: str,
    stored_hash: str,
    *,
    secret: str,
) -> bool:
    """Сравнивает HMAC-SHA256 хеш OTP-кода с сохранённым за постоянное время."""
    if not code or not stored_hash or not purpose or not secret:
        return False
    if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id <= 0:
        return False
    return hmac.compare_digest(
        hash_otp_code(user_id, purpose, code, secret=secret),
        stored_hash,
    )


_API_SECRET_HASH_ALGORITHM = "hmac-sha256"
_API_SECRET_HASH_PREFIX = f"{_API_SECRET_HASH_ALGORITHM}:"
_API_SECRET_DUMMY_HASH = f"{_API_SECRET_HASH_PREFIX}{'0' * 64}"


def generate_api_secret(nbytes: int) -> str:
    """Генерирует криптостойкий секрет API-клиента заданной энтропии в байтах."""
    return generate_token(nbytes)


def hash_api_secret(raw_secret: str, *, pepper: str) -> str:
    """Возвращает префиксированный HMAC-SHA256 хеш секрета API-клиента ('hmac-sha256:<64 hex>')."""
    if not raw_secret or not pepper:
        raise ValueError("raw_secret and pepper must be non-empty strings")
    digest = hmac.new(
        pepper.encode("utf-8"),
        raw_secret.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"{_API_SECRET_HASH_PREFIX}{digest}"


def verify_api_secret(
    raw_secret: str,
    stored_hash: str | None,
    *,
    pepper: str,
) -> bool:
    """
    Парсит префикс алгоритма и сравнивает хеш секрета за постоянное время.
    При пустом stored_hash выполняет фиктивную проверку (anti-enumeration) и возвращает False.
    """
    if not raw_secret or not pepper:
        return False
    if not stored_hash:
        expected = hash_api_secret(raw_secret, pepper=pepper)
        hmac.compare_digest(expected, _API_SECRET_DUMMY_HASH)
        return False    
    algorithm, sep, _digest = stored_hash.partition(":")
    if not sep:
        return False
    if algorithm == _API_SECRET_HASH_ALGORITHM:
        expected = hash_api_secret(raw_secret, pepper=pepper)
        return hmac.compare_digest(expected, stored_hash)
    return False