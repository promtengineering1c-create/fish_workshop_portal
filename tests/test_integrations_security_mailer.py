"""Тесты адаптеров безопасности (ADR-007), SMTP-клиента (ADR-004), IP и Honeypot."""

from __future__ import annotations

from dataclasses import dataclass
import logging
import smtplib
from typing import Any

from django.test import RequestFactory
import httpx
import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from core.dto import EmailMessageData
from core.exceptions import (
    CaptchaProviderError,
    PermanentDeliveryError,
    TransientDeliveryError,
)
from integrations.captcha.stub import StubCaptchaProvider
from integrations.captcha.yandex import YandexSmartCaptchaProvider
from integrations.mailer.smtp_client import SmtpMailer
from integrations.rate_limit.redis_limiter import RedisRateLimiter
from web.forms import EmailPriceForm
from web.http import get_client_ip


# ---------------------------------------------------------------------------
# RedisRateLimiter
# ---------------------------------------------------------------------------


class _FakeSlidingWindowRedis:
    """Эмулятор Redis для проверки контракта Lua-скрипта скользящего окна."""

    def __init__(self, *, fail_with: Exception | None = None) -> None:
        self._fail_with = fail_with
        self._zsets: dict[str, dict[str, int]] = {}
        self.registered_script: str = ""
        self.last_keys: list[str] = []

    def register_script(self, script: str) -> Any:
        self.registered_script = script

        def _execute(*, keys: list[str], args: list[Any]) -> int:
            self.last_keys = list(keys)
            if self._fail_with is not None:
                raise self._fail_with

            key = keys[0]
            now_ms, window_ms, limit, member = (
                int(args[0]),
                int(args[1]),
                int(args[2]),
                str(args[3]),
            )
            cutoff = now_ms - window_ms
            bucket = self._zsets.setdefault(key, {})
            for existing_member, score in list(bucket.items()):
                if score <= cutoff:
                    del bucket[existing_member]

            if len(bucket) >= limit:
                return 0
            bucket[member] = now_ms
            return 1

        return _execute


def test_redis_rate_limiter_sliding_window_enforces_limit_and_recovers() -> None:
    clock_ms = [1_000_000]
    fake_redis = _FakeSlidingWindowRedis()
    limiter = RedisRateLimiter(
        client=fake_redis,
        default_limit=2,
        key_prefix="rl:",
        now_ms_fn=lambda: clock_ms[0],
    )

    assert "ZREMRANGEBYSCORE" in fake_redis.registered_script
    assert limiter.allow("email:1.2.3.4", window_seconds=10) is True
    assert fake_redis.last_keys == ["rl:email:1.2.3.4"]

    clock_ms[0] += 4_000
    assert limiter.allow("email:1.2.3.4", window_seconds=10) is True
    assert limiter.allow("email:1.2.3.4", window_seconds=10) is False

    # Первый запрос вышел за границу 10-секундного окна -> слот освободился
    clock_ms[0] += 6_001
    assert limiter.allow("email:1.2.3.4", window_seconds=10) is True
    assert limiter.allow("email:1.2.3.4", window_seconds=10) is False


def test_redis_rate_limiter_degrades_fail_open_and_fail_closed() -> None:
    broken = _FakeSlidingWindowRedis(fail_with=RedisConnectionError("redis down"))
    limiter = RedisRateLimiter(client=broken, default_limit=5)

    assert limiter.allow("public:1.2.3.4", fail_closed=False) is True
    assert limiter.allow("auth:1.2.3.4", fail_closed=True) is False


def test_redis_rate_limiter_validates_arguments() -> None:
    with pytest.raises(ValueError, match="default_limit"):
        RedisRateLimiter(client=_FakeSlidingWindowRedis(), default_limit=0)
    with pytest.raises(ValueError, match="redis_url"):
        RedisRateLimiter()

    limiter = RedisRateLimiter(client=_FakeSlidingWindowRedis(), default_limit=5)
    with pytest.raises(ValueError, match="key"):
        limiter.allow("   ")
    with pytest.raises(ValueError, match="limit"):
        limiter.allow("k", limit=0)
    with pytest.raises(ValueError, match="window_seconds"):
        limiter.allow("k", window_seconds=0)


# ---------------------------------------------------------------------------
# StubCaptchaProvider & YandexSmartCaptchaProvider
# ---------------------------------------------------------------------------


def test_stub_captcha_provider_modes() -> None:
    default_stub = StubCaptchaProvider()
    assert default_stub.verify("valid-token", "127.0.0.1") is True
    assert default_stub.verify("invalid", "127.0.0.1") is False
    assert default_stub.verify("   ", "127.0.0.1") is False

    assert StubCaptchaProvider(always_valid=True).verify("", "127.0.0.1") is True
    assert StubCaptchaProvider(always_valid=False).verify("any", "127.0.0.1") is False


def test_yandex_captcha_validates_init_and_rejects_empty_token_without_http() -> None:
    with pytest.raises(ValueError, match="secret_key"):
        YandexSmartCaptchaProvider(secret_key="   ")
    with pytest.raises(ValueError, match="timeout"):
        YandexSmartCaptchaProvider(secret_key="sec", timeout=1.0, connect_timeout=2.0)

    called = False

    def _handler(_request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, json={"status": "ok"})

    client = httpx.Client(transport=httpx.MockTransport(_handler))
    provider = YandexSmartCaptchaProvider(secret_key="secret", client=client)

    assert provider.verify("   ", "10.0.0.1") is False
    assert called is False


def test_yandex_captcha_handles_ok_and_failed_responses() -> None:
    captured_body: list[str] = []

    def _ok_handler(request: httpx.Request) -> httpx.Response:
        captured_body.append(request.content.decode("utf-8"))
        return httpx.Response(200, json={"status": "ok"})

    ok_provider = YandexSmartCaptchaProvider(
        secret_key="my-secret",
        client=httpx.Client(transport=httpx.MockTransport(_ok_handler)),
    )
    assert ok_provider.verify("tok-123", " 203.0.113.5 ") is True
    assert "secret=my-secret" in captured_body[0]
    assert "token=tok-123" in captured_body[0]
    assert "ip=203.0.113.5" in captured_body[0]

    fail_provider = YandexSmartCaptchaProvider(
        secret_key="my-secret",
        client=httpx.Client(
            transport=httpx.MockTransport(
                lambda _req: httpx.Response(
                    200, json={"status": "failed", "message": "invalid token"}
                )
            )
        ),
    )
    assert fail_provider.verify("bad-tok", "203.0.113.5") is False


@pytest.mark.parametrize(
    "transport_handler",
    [
        lambda _req: httpx.Response(503, text="unavailable"),
        lambda _req: httpx.Response(200, text="not-json"),
        lambda _req: httpx.Response(200, json=["unexpected-list"]),
        lambda _req: (_ for _ in ()).throw(httpx.ReadTimeout("timeout")),
    ],
)
def test_yandex_captcha_raises_provider_error_on_transport_or_protocol_failure(
    transport_handler: Any,
) -> None:
    provider = YandexSmartCaptchaProvider(
        secret_key="my-secret",
        client=httpx.Client(transport=httpx.MockTransport(transport_handler)),
    )
    with pytest.raises(CaptchaProviderError):
        provider.verify("tok-123", "203.0.113.5")


# ---------------------------------------------------------------------------
# SmtpMailer
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _AttachmentFixture:
    """Совместимо по контракту полей с DTO вложения из core.dto."""

    filename: str
    content: bytes
    maintype: str
    subtype: str


class _FakeSmtpServer:
    def __init__(
        self,
        *,
        error_on_login: Exception | None = None,
        error_on_send: Exception | None = None,
        partial_refusals: dict[str, tuple[int, bytes]] | None = None,
    ) -> None:
        self.error_on_login = error_on_login
        self.error_on_send = error_on_send
        self.partial_refusals = partial_refusals
        self.init_kwargs: dict[str, Any] = {}
        self.ehlo_count = 0
        self.starttls_called = False
        self.login_args: tuple[str, str] | None = None
        self.sent: list[tuple[Any, str, list[str]]] = []

    def __call__(self, **kwargs: Any) -> _FakeSmtpServer:
        self.init_kwargs = kwargs
        return self

    def __enter__(self) -> _FakeSmtpServer:
        return self

    def __exit__(self, _exc_type: Any, _exc: Any, _tb: Any) -> None:
        return None

    def ehlo(self) -> None:
        self.ehlo_count += 1

    def starttls(self, *, context: Any = None) -> None:
        assert context is not None
        self.starttls_called = True

    def login(self, user: str, password: str) -> None:
        self.login_args = (user, password)
        if self.error_on_login is not None:
            raise self.error_on_login

    def send_message(
        self, msg: Any, *, from_addr: str, to_addrs: list[str]
    ) -> dict[str, tuple[int, bytes]] | None:
        self.sent.append((msg, from_addr, list(to_addrs)))
        if self.error_on_send is not None:
            raise self.error_on_send
        return self.partial_refusals    


def test_smtp_mailer_validates_init_arguments() -> None:
    with pytest.raises(ValueError, match="host"):
        SmtpMailer(host="", port=465, default_from="a@b.ru")
    with pytest.raises(ValueError, match="port"):
        SmtpMailer(host="smtp.local", port=70000, default_from="a@b.ru")
    with pytest.raises(ValueError, match="mutually exclusive"):
        SmtpMailer(host="smtp.local", port=465, default_from="a@b.ru", use_tls=True, use_ssl=True)
    with pytest.raises(ValueError, match="timeout"):
        SmtpMailer(host="smtp.local", port=465, default_from="a@b.ru", timeout=20.0)
    with pytest.raises(ValueError, match="both set or both empty"):
        SmtpMailer(host="smtp.local", port=465, default_from="a@b.ru", user="u", password="")
    with pytest.raises(ValueError, match="default_from"):
        SmtpMailer(host="smtp.local", port=465, default_from="not-an-email")


def test_smtp_mailer_builds_deterministic_message_id_and_attachments() -> None:
    mailer = SmtpMailer(
        host="smtp.uralsfish.ru",
        port=465,
        default_from="Уральская рыба <noreply@uralsfish.ru>",
        use_ssl=True,
    )
    msg_data = EmailMessageData(
        task_id=42,
        to_email="client@example.com",
        subject="Прайс-лист",
        body_text="Текстовая версия",
        body_html="<p>HTML версия</p>",
        attachments=(
            _AttachmentFixture(
                filename="price.xlsx",
                content=b"PK\x03\x04test",
                maintype="application",
                subtype="vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            ),
        ),
    )

    mime = mailer.build_message(msg_data)
    assert mime["Message-ID"] == "<task-42@uralsfish.ru>"
    assert mime["To"] == "client@example.com"
    assert mime["Subject"] == "Прайс-лист"

    attachments = list(mime.iter_attachments())
    assert len(attachments) == 1
    assert attachments[0].get_filename() == "price.xlsx"
    assert attachments[0].get_payload(decode=True) == b"PK\x03\x04test"


def test_smtp_mailer_send_ssl_and_starttls_flows() -> None:
    msg_data = EmailMessageData(
        task_id=7,
        to_email="buyer@example.com",
        subject="Тест",
        body_text="Привет",
    )

    ssl_server = _FakeSmtpServer()
    ssl_mailer = SmtpMailer(
        host="smtp.uralsfish.ru",
        port=465,
        default_from="Уральская рыба <noreply@uralsfish.ru>",
        user="noreply@uralsfish.ru",
        password="secret",
        use_ssl=True,
        use_tls=False,
        timeout=8.0,
        smtp_ssl_cls=ssl_server,
    )
    ssl_mailer.send(msg_data)

    assert ssl_server.init_kwargs["host"] == "smtp.uralsfish.ru"
    assert ssl_server.init_kwargs["port"] == 465
    assert ssl_server.init_kwargs["timeout"] == 8.0
    assert ssl_server.init_kwargs["context"] is not None
    assert ssl_server.login_args == ("noreply@uralsfish.ru", "secret")
    assert len(ssl_server.sent) == 1
    assert ssl_server.sent[0][1] == "noreply@uralsfish.ru"
    assert ssl_server.sent[0][2] == ["buyer@example.com"]

    tls_server = _FakeSmtpServer()
    tls_mailer = SmtpMailer(
        host="smtp.uralsfish.ru",
        port=587,
        default_from="noreply@uralsfish.ru",
        use_ssl=False,
        use_tls=True,
        smtp_cls=tls_server,
    )
    tls_mailer.send(msg_data)

    assert tls_server.starttls_called is True
    assert tls_server.ehlo_count == 2
    assert tls_server.login_args is None


@pytest.mark.parametrize(
    ("smtp_error", "expected_exc"),
    [
        (smtplib.SMTPAuthenticationError(535, b"auth failed"), TransientDeliveryError),
        (
            smtplib.SMTPRecipientsRefused({"bad@example.com": (550, b"user unknown")}),
            PermanentDeliveryError,
        ),
        (
            smtplib.SMTPRecipientsRefused({"tmp@example.com": (450, b"try later")}),
            TransientDeliveryError,
        ),
        (smtplib.SMTPDataError(554, b"rejected as spam"), PermanentDeliveryError),
        (smtplib.SMTPDataError(451, b"local error"), TransientDeliveryError),
        (TimeoutError("socket timed out"), TransientDeliveryError),
        (OSError("connection reset"), TransientDeliveryError),
    ],
)
def test_smtp_mailer_classifies_delivery_errors(
    smtp_error: Exception,
    expected_exc: type[Exception],
) -> None:
    is_auth_error = isinstance(smtp_error, smtplib.SMTPAuthenticationError)
    server = _FakeSmtpServer(
        error_on_login=smtp_error if is_auth_error else None,
        error_on_send=None if is_auth_error else smtp_error,
    )
    mailer = SmtpMailer(
        host="smtp.uralsfish.ru",
        port=465,
        default_from="noreply@uralsfish.ru",
        user="u" if is_auth_error else "",
        password="p" if is_auth_error else "",
        use_ssl=True,
        smtp_ssl_cls=server,
    )
    msg_data = EmailMessageData(
        task_id=11,
        to_email="client@example.com",
        subject="Subject",
        body_text="Body",
    )

    with pytest.raises(expected_exc):
        mailer.send(msg_data)


def test_smtp_mailer_multiple_recipients_single_message_id() -> None:
    server = _FakeSmtpServer()
    mailer = SmtpMailer(
        host="smtp.uralsfish.ru",
        port=465,
        default_from="noreply@uralsfish.ru",
        use_ssl=True,
        smtp_ssl_cls=server,
    )
    msg_data = EmailMessageData(
        task_id=77,
        to_email=" first@uralsfish.ru ",
        extra_to_emails=("FIRST@uralsfish.ru", "second@uralsfish.ru"),
        subject="Новая заявка",
        body_text="Тело письма",
    )

    mailer.send(msg_data)

    assert len(server.sent) == 1
    mime, from_addr, to_addrs = server.sent[0]
    assert from_addr == "noreply@uralsfish.ru"
    assert to_addrs == ["first@uralsfish.ru", "second@uralsfish.ru"]
    assert mime["To"] == "first@uralsfish.ru, second@uralsfish.ru"
    assert mime["Message-ID"] == "<task-77@uralsfish.ru>"

    with pytest.raises(ValueError, match="extra_to_emails"):
        mailer.build_message(
            EmailMessageData(
                task_id=78,
                to_email="first@uralsfish.ru",
                extra_to_emails=("   ",),
                subject="S",
                body_text="B",
            )
        )


def test_smtp_mailer_logs_warning_on_partial_refusal_without_raising(
    caplog: pytest.LogCaptureFixture,
) -> None:
    server = _FakeSmtpServer(partial_refusals={"bad@uralsfish.ru": (550, b"user unknown")})
    mailer = SmtpMailer(
        host="smtp.uralsfish.ru",
        port=465,
        default_from="noreply@uralsfish.ru",
        use_ssl=True,
        smtp_ssl_cls=server,
    )
    msg_data = EmailMessageData(
        task_id=88,
        to_email="ok@uralsfish.ru",
        extra_to_emails=("bad@uralsfish.ru",),
        subject="Заявка",
        body_text="Тело",
    )

    with caplog.at_level(logging.WARNING, logger="integrations.mailer.smtp_client"):
        mailer.send(msg_data)

    assert len(server.sent) == 1
    assert "bad@uralsfish.ru" in caplog.text


# ---------------------------------------------------------------------------
# web/http.py (get_client_ip) & web/forms.py (HoneypotMixin)
# ---------------------------------------------------------------------------


def test_get_client_ip_prefers_x_real_ip_and_falls_back_to_remote_addr() -> None:
    rf = RequestFactory()

    req_with_header = rf.get("/", HTTP_X_REAL_IP=" 198.51.100.7 ", REMOTE_ADDR="172.18.0.2")
    assert get_client_ip(req_with_header) == "198.51.100.7"

    req_fallback = rf.get("/", REMOTE_ADDR="127.0.0.1")
    assert get_client_ip(req_fallback) == "127.0.0.1"

    req_empty = rf.get("/", REMOTE_ADDR="")
    assert get_client_ip(req_empty) == ""


def test_honeypot_mixin_flags_bots_and_keeps_legit_submissions_valid() -> None:
    legit_form = EmailPriceForm(data={"email": "buyer@uralsfish.ru", "website": ""})
    assert legit_form.is_valid() is True
    assert legit_form.is_honeypot_triggered is False

    widget_attrs = legit_form.fields["website"].widget.attrs
    assert widget_attrs["class"] == "hp-field"
    assert widget_attrs["tabindex"] == "-1"
    assert widget_attrs["aria-hidden"] == "true"

    bot_form = EmailPriceForm(data={"email": "buyer@uralsfish.ru", "website": "http://spam.tld"})
    assert bot_form.is_valid() is False
    assert bot_form.is_honeypot_triggered is True
    assert "website" in bot_form.errors
    assert bot_form.errors.as_data()["website"][0].code == "honeypot"