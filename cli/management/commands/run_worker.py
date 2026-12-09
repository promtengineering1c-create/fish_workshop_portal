"""
Django management-команда запуска фонового воркера очереди BackgroundTask (ADR-004).
Регистрирует обработчики SIGTERM/SIGINT в главном потоке для штатного завершения
в пределах stop_grace_period и восстанавливает прежние обработчики на выходе.
"""

from __future__ import annotations

import signal
from types import FrameType
from typing import Any

from django.core.management.base import BaseCommand, CommandParser

from config.container import get_worker_runner


class Command(BaseCommand):
    help = "Запускает фоновый воркер очереди BackgroundTask."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--once",
            action="store_true",
            help="Обработать не более одной задачи, обновить heartbeat и завершиться.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        runner = get_worker_runner()

        if options["once"]:
            runner.touch_heartbeat()
            runner.run_once()
            runner.touch_heartbeat()
            return

        def _handle_stop_signal(_signum: int, _frame: FrameType | None) -> None:
            # В обработчике сигнала не вызываем logger во избежание deadlock по lock-у logging.
            runner.request_stop()

        prev_sigterm = signal.getsignal(signal.SIGTERM)
        prev_sigint = signal.getsignal(signal.SIGINT)
        signal.signal(signal.SIGTERM, _handle_stop_signal)
        signal.signal(signal.SIGINT, _handle_stop_signal)
        try:
            runner.run()
        finally:
            signal.signal(signal.SIGTERM, prev_sigterm)
            signal.signal(signal.SIGINT, prev_sigint)