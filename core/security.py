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