"""
Утилиты HTTP-слоя: извлечение клиентского IP за входным прокси Nginx (ADR-012).
Реэкспорт из core.http для обратной совместимости импортов в web/ и тестах.
"""

from __future__ import annotations

from core.http import get_client_ip


__all__ = ["get_client_ip"]