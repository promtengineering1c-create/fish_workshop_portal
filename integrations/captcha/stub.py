"""
Детерминированная заглушка ICaptchaProvider для локальной разработки и тестов (ADR-007).
"""

from __future__ import annotations

from collections.abc import Collection

from core.interfaces import ICaptchaProvider


class StubCaptchaProvider(ICaptchaProvider):
    """
    При always_valid=None принимает любой непустой токен, кроме перечисленных в reject_tokens.
    При always_valid=True/False возвращает фиксированный результат независимо от токена.
    """

    def __init__(
        self,
        *,
        always_valid: bool | None = None,
        reject_tokens: Collection[str] = ("invalid",),
    ) -> None:
        self._always_valid = always_valid
        self._reject_tokens = frozenset(reject_tokens)

    def verify(self, token: str, client_ip: str) -> bool:
        if self._always_valid is not None:
            return self._always_valid
        cleaned = token.strip()
        if not cleaned or cleaned in self._reject_tokens:
            return False
        return True