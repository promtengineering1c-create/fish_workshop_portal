"""
Утилиты HTTP-слоя: извлечение клиентского IP за входным прокси Nginx (ADR-012).
"""

from __future__ import annotations

from django.http import HttpRequest


def get_client_ip(request: HttpRequest) -> str:
    """
    Возвращает реальный IPv4/IPv6 клиента для IRateLimiter и ICaptchaProvider.

    В production Nginx жёстко перезаписывает X-Real-IP значением $remote_addr (ADR-012).
    В dev/тестах без Nginx используется fallback на REMOTE_ADDR.
    """
    real_ip = request.META.get("HTTP_X_REAL_IP", "")
    if isinstance(real_ip, str) and real_ip.strip():
        return real_ip.strip()

    remote_addr = request.META.get("REMOTE_ADDR", "")
    if isinstance(remote_addr, str) and remote_addr.strip():
        return remote_addr.strip()

    return ""