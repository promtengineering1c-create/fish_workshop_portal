"""
SMTP-адаптер отправки транзакционных писем на базе stdlib smtplib + EmailMessage (ADR-004).
Формирует детерминированный заголовок Message-ID из BackgroundTask.id и транслирует
сетевые/протокольные сбои в TransientDeliveryError / PermanentDeliveryError.
"""

from __future__ import annotations

from collections.abc import Callable
from email.message import EmailMessage
from email.utils import formatdate, parseaddr
import logging
import smtplib
import ssl
from typing import Any

from core.dto import EmailMessageData
from core.exceptions import PermanentDeliveryError, TransientDeliveryError
from core.interfaces import IMailer

logger = logging.getLogger(__name__)

_MAX_SMTP_TIMEOUT_SECONDS = 15.0


def _extract_from_address_and_domain(default_from: str) -> tuple[str, str]:
    _, addr = parseaddr(default_from)
    if not addr or any(ch.isspace() for ch in addr):
        raise ValueError("default_from must contain a valid email address")
    local, sep, domain = addr.partition("@")
    if not sep or not local or not domain or "@" in domain:
        raise ValueError("default_from must contain a valid email address with domain")
    return addr, domain


class SmtpMailer(IMailer):
    """Синхронный SMTP-клиент с контролем таймаута, вложений и классификацией ошибок."""

    def __init__(
        self,
        *,
        host: str,
        port: int,
        default_from: str,
        user: str = "",
        password: str = "",
        use_tls: bool = False,
        use_ssl: bool = True,
        timeout: float = 10.0,
        smtp_cls: Callable[..., Any] = smtplib.SMTP,
        smtp_ssl_cls: Callable[..., Any] = smtplib.SMTP_SSL,
    ) -> None:
        if not host or not host.strip():
            raise ValueError("SMTP host must be a non-empty string")
        if not 1 <= port <= 65535:
            raise ValueError("SMTP port must be in range 1..65535")
        if use_tls and use_ssl:
            raise ValueError("use_tls and use_ssl are mutually exclusive")
        if timeout <= 0 or timeout > _MAX_SMTP_TIMEOUT_SECONDS:
            raise ValueError(
                f"SMTP timeout must be in (0, {_MAX_SMTP_TIMEOUT_SECONDS}] seconds"
            )

        cleaned_user = user.strip()
        cleaned_password = password.strip()
        if bool(cleaned_user) != bool(cleaned_password):
            raise ValueError("SMTP user and password must be both set or both empty")

        self._host = host.strip()
        self._port = port
        self._default_from = default_from.strip()
        self._from_addr, self._domain = _extract_from_address_and_domain(
            self._default_from
        )
        self._user = cleaned_user
        self._password = password if cleaned_user else ""
        self._use_tls = use_tls
        self._use_ssl = use_ssl
        self._timeout = timeout
        self._smtp_cls = smtp_cls
        self._smtp_ssl_cls = smtp_ssl_cls

    def build_message(self, message: EmailMessageData) -> EmailMessage:
        """Собирает MIME-сообщение с детерминированным Message-ID и вложениями."""
        if message.task_id <= 0:
            raise ValueError("message.task_id must be a positive integer")
        if not message.to_email or not message.to_email.strip():
            raise ValueError("message.to_email must be a non-empty string")
        if any(not addr or not addr.strip() for addr in message.extra_to_emails):
            raise ValueError(
                "message.extra_to_emails must contain only non-empty strings"
            )
        recipients = message.all_recipients    

        mime = EmailMessage()
        mime["From"] = self._default_from
        mime["To"] = ", ".join(recipients)
        mime["Subject"] = message.subject
        mime["Date"] = formatdate(localtime=False)
        mime["Message-ID"] = f"<task-{message.task_id}@{self._domain}>"

        mime.set_content(message.body_text)
        if message.body_html is not None:
            mime.add_alternative(message.body_html, subtype="html")

        for attachment in message.attachments:
            mime.add_attachment(
                attachment.content,
                maintype=attachment.maintype,
                subtype=attachment.subtype,
                filename=attachment.filename,
            )
        return mime

    def send(self, message: EmailMessageData) -> None:
        mime = self.build_message(message)
        to_addrs = list(message.all_recipients)
        ssl_context = (
            ssl.create_default_context() if (self._use_ssl or self._use_tls) else None
        )

        try:
            if self._use_ssl:
                client = self._smtp_ssl_cls(
                    host=self._host,
                    port=self._port,
                    timeout=self._timeout,
                    context=ssl_context,
                )
            else:
                client = self._smtp_cls(
                    host=self._host,
                    port=self._port,
                    timeout=self._timeout,
                )

            with client as server:
                if self._use_tls:
                    server.ehlo()
                    server.starttls(context=ssl_context)
                    server.ehlo()
                if self._user:
                    server.login(self._user, self._password)
                senderrs = server.send_message(
                    mime,
                    from_addr=self._from_addr,
                    to_addrs=to_addrs,
                )
                if senderrs:
                    logger.warning(
                        "SMTP partially refused recipients for task_id=%s: %s",
                        message.task_id,
                        senderrs,
                    )
        except smtplib.SMTPAuthenticationError as exc:
            # 535 считаем временной ошибкой: даёт окно backoff на исправление ротированных кредов
            logger.error("SMTP authentication failed for task_id=%s: %s", message.task_id, exc)
            raise TransientDeliveryError(f"SMTP authentication error: {exc}") from exc
        except smtplib.SMTPRecipientsRefused as exc:
            codes = [code for code, _ in exc.recipients.values()]
            if codes and all(500 <= code < 600 for code in codes):
                logger.warning(
                    "SMTP permanently refused recipient for task_id=%s: %s",
                    message.task_id,
                    exc.recipients,
                )
                raise PermanentDeliveryError(
                    f"SMTP recipients refused: {exc.recipients}"
                ) from exc
            logger.warning(
                "SMTP transiently refused recipient for task_id=%s: %s",
                message.task_id,
                exc.recipients,
            )
            raise TransientDeliveryError(
                f"SMTP recipients temporarily refused: {exc.recipients}"
            ) from exc
        except (smtplib.SMTPSenderRefused, smtplib.SMTPDataError) as exc:
            if 500 <= exc.smtp_code < 600:
                logger.warning(
                    "SMTP permanent error %s for task_id=%s: %s",
                    exc.smtp_code,
                    message.task_id,
                    exc,
                )
                raise PermanentDeliveryError(
                    f"SMTP permanent error {exc.smtp_code}: {exc.smtp_error}"
                ) from exc
            logger.warning(
                "SMTP transient error %s for task_id=%s: %s",
                exc.smtp_code,
                message.task_id,
                exc,
            )
            raise TransientDeliveryError(
                f"SMTP transient error {exc.smtp_code}: {exc.smtp_error}"
            ) from exc
        except smtplib.SMTPResponseException as exc:
            if 500 <= exc.smtp_code < 600:
                raise PermanentDeliveryError(
                    f"SMTP permanent response {exc.smtp_code}: {exc.smtp_error}"
                ) from exc
            raise TransientDeliveryError(
                f"SMTP transient response {exc.smtp_code}: {exc.smtp_error}"
            ) from exc
        except (smtplib.SMTPException, TimeoutError, OSError) as exc:
            logger.warning(
                "SMTP transport failure for task_id=%s: %s",
                message.task_id,
                exc,
            )
            raise TransientDeliveryError(f"SMTP transport error: {exc}") from exc