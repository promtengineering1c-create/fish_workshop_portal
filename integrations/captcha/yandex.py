"""
Адаптер серверной валидации токенов Yandex SmartCaptcha на базе httpx.Client (ADR-007).
Отделяет отказ валидации токена (False) от сетевых сбоев/5xx провайдера (CaptchaProviderError).
"""

from __future__ import annotations

import logging

import httpx

from core.exceptions import CaptchaProviderError
from core.interfaces import ICaptchaProvider

logger = logging.getLogger(__name__)


class YandexSmartCaptchaProvider(ICaptchaProvider):
    """Синхронный клиент проверки токенов Yandex SmartCaptcha."""

    def __init__(
        self,
        *,
        secret_key: str,
        verify_url: str = "https://smartcaptcha.yandexcloud.net/validate",
        timeout: float = 3.0,
        connect_timeout: float = 2.0,
        client: httpx.Client | None = None,
    ) -> None:
        cleaned_secret = secret_key.strip()
        if not cleaned_secret:
            raise ValueError("secret_key must be a non-empty string")
        if timeout <= 0 or connect_timeout <= 0 or connect_timeout > timeout:
            raise ValueError("Invalid timeout configuration for YandexSmartCaptchaProvider")

        self._secret_key = cleaned_secret
        self._verify_url = verify_url
        self._owns_client = client is None
        self._client = (
            client
            if client is not None
            else httpx.Client(
                timeout=httpx.Timeout(timeout, connect=connect_timeout),
            )
        )

    def verify(self, token: str, client_ip: str) -> bool:
        cleaned_token = token.strip()
        if not cleaned_token:
            return False

        try:
            response = self._client.post(
                self._verify_url,
                data={
                    "secret": self._secret_key,
                    "token": cleaned_token,
                    "ip": client_ip.strip(),
                },
            )
        except httpx.HTTPError as exc:
            logger.warning("Yandex SmartCaptcha request failed: %s", exc)
            raise CaptchaProviderError(
                f"SmartCaptcha transport error: {exc}"
            ) from exc

        if response.status_code != 200:
            logger.warning(
                "Yandex SmartCaptcha unexpected HTTP status=%s",
                response.status_code,
            )
            raise CaptchaProviderError(
                f"SmartCaptcha returned HTTP {response.status_code}"
            )

        try:
            payload = response.json()
        except ValueError as exc:
            logger.warning("Yandex SmartCaptcha invalid JSON response")
            raise CaptchaProviderError("SmartCaptcha returned invalid JSON") from exc

        if not isinstance(payload, dict):
            logger.warning("Yandex SmartCaptcha non-object JSON payload")
            raise CaptchaProviderError("SmartCaptcha returned non-object JSON")

        status = payload.get("status")
        if status == "ok":
            return True

        logger.info(
            "Yandex SmartCaptcha rejected token (status=%s, message=%s)",
            status,
            payload.get("message", ""),
        )
        return False

    def close(self) -> None:
        """Закрывает внутренний пул соединений httpx, если клиент создан адаптером."""
        if self._owns_client:
            self._client.close()