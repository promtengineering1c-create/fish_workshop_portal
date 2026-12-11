"""Интеграционные тесты веб-контроллеров аутентификации и личного кабинета (Этап 6)."""

from __future__ import annotations

import re
from typing import Any

from django.test import Client
from django.urls import reverse
import pytest

from db.exchange.models import ExchangeOutboxEvent
from db.tasks.models import BackgroundTask
from db.users.models import OrderAccessStatus, User
from web import views_account, views_auth


class _StubRateLimiter:
    def __init__(self, *, allowed: bool = True) -> None:
        self.allowed = allowed
        self.calls: list[tuple[str, int | None]] = []

    def is_allowed(self, key: str, *, limit: int | None = None) -> bool:
        self.calls.append((key, limit))
        return self.allowed


class _StubCaptchaProvider:
    def __init__(self, *, valid: bool = True) -> None:
        self.valid = valid
        self.calls: list[tuple[str, str]] = []

    def verify(self, token: str, client_ip: str = "") -> bool:
        self.calls.append((token, client_ip))
        return self.valid


@pytest.fixture(autouse=True)
def _stub_external_guards(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[_StubRateLimiter, _StubCaptchaProvider]:
    """Изолирует веб-тесты от внешнего Redis и Yandex SmartCaptcha."""
    limiter = _StubRateLimiter(allowed=True)
    captcha = _StubCaptchaProvider(valid=True)
    monkeypatch.setattr(views_auth, "get_rate_limiter", lambda: limiter)
    monkeypatch.setattr(views_account, "get_rate_limiter", lambda: limiter)
    monkeypatch.setattr(views_auth, "get_captcha_provider", lambda: captcha)
    return limiter, captcha


def _extract_last_otp() -> str:
    task = BackgroundTask.objects.filter(task_type="send_email").order_by("-id").first()
    assert task is not None
    match = re.search(r"\b(\d{6})\b", task.payload["body_text"])
    assert match is not None
    return match.group(1)


def _extract_last_reset_token() -> str:
    task = BackgroundTask.objects.filter(task_type="send_email").order_by("-id").first()
    assert task is not None
    match = re.search(r"\?token=([^\s]+)", task.payload["body_text"])
    assert match is not None
    return match.group(1)


@pytest.mark.django_db
def test_full_registration_verify_logout_and_safe_login_flow(
    client: Client,
    settings: Any,
) -> None:
    register_url = reverse("web:register")
    get_resp = client.get(register_url)
    assert get_resp.status_code == 200
    assert b'name="robots" content="noindex, nofollow"' in get_resp.content

    # 1. Регистрация -> редирект на ввод OTP и автоматический вход
    reg_resp = client.post(
        register_url,
        {
            "email": "webuser@example.com",
            "password1": "StrongPass123!",
            "password2": "StrongPass123!",
            "website": "",
        },
    )
    assert reg_resp.status_code == 302
    assert reg_resp["Location"] == reverse("web:verify_email")

    user = User.objects.get(email="webuser@example.com")
    assert user.is_email_verified is False

    # 2. Подтверждение OTP -> редирект в ЛК
    otp_code = _extract_last_otp()
    verify_resp = client.post(reverse("web:verify_email"), {"code": otp_code})
    assert verify_resp.status_code == 302
    assert verify_resp["Location"] == reverse("web:account_dashboard")

    user.refresh_from_db()
    assert user.is_email_verified is True

    # 3. Выход разрешен только через POST (GET -> 405)
    assert client.get(reverse("web:logout")).status_code == 405
    logout_resp = client.post(reverse("web:logout"))
    assert logout_resp.status_code == 302

    # 4. Повторный вход с небезопасным внешним next игнорирует его (защита от open redirect)
    login_resp = client.post(
        reverse("web:login"),
        {
            "email": "webuser@example.com",
            "password": "StrongPass123!",
            "next": "https://evil.example/phish",
            "website": "",
        },
    )
    assert login_resp.status_code == 302
    assert login_resp["Location"] == settings.LOGIN_REDIRECT_URL
    assert "evil.example" not in login_resp["Location"]


@pytest.mark.django_db
def test_login_unverified_user_redirects_to_verify_email(client: Client) -> None:
    User.objects.create_user(
        email="unverified@example.com",
        password="StrongPass123!",
        is_email_verified=False,
    )

    resp = client.post(
        reverse("web:login"),
        {
            "email": "unverified@example.com",
            "password": "StrongPass123!",
            "website": "",
        },
    )
    assert resp.status_code == 302
    assert resp["Location"] == reverse("web:verify_email")


@pytest.mark.django_db
def test_password_reset_session_prg_flow_and_referrer_policy(client: Client) -> None:
    user = User.objects.create_user(
        email="resetweb@example.com",
        password="OldPassword123!",
        is_email_verified=True,
    )

    # 1. Запрос сброса пароля
    req_resp = client.post(
        reverse("web:password_reset_request"),
        {"email": "resetweb@example.com", "website": ""},
    )
    assert req_resp.status_code == 302
    assert req_resp["Location"] == reverse("web:password_reset_request")

    raw_token = _extract_last_reset_token()
    confirm_url = reverse("web:password_reset_confirm")

    # 2. Переход по ссылке с ?token=... переносит токен в сессию и делает редирект без query
    step1_resp = client.get(f"{confirm_url}?token={raw_token}")
    assert step1_resp.status_code == 302
    assert step1_resp["Location"] == confirm_url
    assert step1_resp["Referrer-Policy"] == "no-referrer"
    assert client.session.get("_password_reset_token") == raw_token

    # 3. GET без query рендерит форму по токену из сессии
    step2_resp = client.get(confirm_url)
    assert step2_resp.status_code == 200
    assert step2_resp["Referrer-Policy"] == "no-referrer"
    assert step2_resp.context["token_valid"] is True

    # 4. Слабый пароль не сжигает токен и оставляет форму доступной
    weak_resp = client.post(
        confirm_url,
        {"new_password1": "123", "new_password2": "123"},
    )
    assert weak_resp.status_code == 200
    assert weak_resp["Referrer-Policy"] == "no-referrer"
    assert weak_resp.context["token_valid"] is True
    assert client.session.get("_password_reset_token") == raw_token

    # 5. Валидный новый пароль завершает сброс и очищает токен в сессии
    ok_resp = client.post(
        confirm_url,
        {
            "new_password1": "BrandNewStrongPass456!",
            "new_password2": "BrandNewStrongPass456!",
        },
    )
    assert ok_resp.status_code == 302
    assert ok_resp["Location"] == reverse("web:login")
    assert ok_resp["Referrer-Policy"] == "no-referrer"
    assert "_password_reset_token" not in client.session

    user.refresh_from_db()
    assert user.check_password("BrandNewStrongPass456!") is True

    # 6. Повторный переход по использованной ссылке показывает невалидный токен
    reused_resp = client.get(f"{confirm_url}?token={raw_token}")
    assert reused_resp.status_code == 200
    assert reused_resp.context["token_valid"] is False


@pytest.mark.django_db
def test_account_dashboard_and_order_access_request(client: Client) -> None:
    dashboard_url = reverse("web:account_dashboard")
    request_url = reverse("web:account_request_order_access")

    # Аноним перенаправляется на вход
    anon_resp = client.get(dashboard_url)
    assert anon_resp.status_code == 302
    assert reverse("web:login") in anon_resp["Location"]

    user = User.objects.create_user(
        email="dashboard@example.com",
        password="StrongPass123!",
        is_email_verified=True,
    )
    client.force_login(user)

    dash_resp = client.get(dashboard_url)
    assert dash_resp.status_code == 200
    assert dash_resp.context["can_request_order_access"] is True

    # Некорректный телефон -> форма с ошибкой, outbox пуст
    bad_resp = client.post(request_url, {"phone": "12345"})
    assert bad_resp.status_code == 200
    assert ExchangeOutboxEvent.objects.count() == 0

    # Валидный РФ-телефон -> PENDING + CLIENT_SYNC в outbox
    ok_resp = client.post(request_url, {"phone": "8 (999) 123-45-67"})
    assert ok_resp.status_code == 302
    assert ok_resp["Location"] == dashboard_url

    user.refresh_from_db()
    assert user.phone == "+79991234567"
    assert user.order_access_status == OrderAccessStatus.PENDING
    assert ExchangeOutboxEvent.objects.filter(event_type="CLIENT_SYNC").count() == 1


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("url_name", "post_data"),
    [
        (
            "web:register",
            {
                "email": "bot@example.com",
                "password1": "StrongPass123!",
                "password2": "StrongPass123!",
                "website": "https://spam.example",
            },
        ),
        (
            "web:login",
            {
                "email": "bot@example.com",
                "password": "StrongPass123!",
                "website": "https://spam.example",
            },
        ),
        (
            "web:password_reset_request",
            {
                "email": "bot@example.com",
                "website": "https://spam.example",
            },
        ),
    ],
)
def test_honeypot_triggers_400_on_auth_forms(
    client: Client,
    url_name: str,
    post_data: dict[str, str],
) -> None:
    resp = client.post(reverse(url_name), post_data)
    assert resp.status_code == 400
    assert User.objects.filter(email="bot@example.com").count() == 0
    assert BackgroundTask.objects.count() == 0


@pytest.mark.django_db
def test_rate_limit_returns_429_on_auth_and_account_endpoints(
    client: Client,
    _stub_external_guards: tuple[_StubRateLimiter, _StubCaptchaProvider],
) -> None:
    limiter, _ = _stub_external_guards
    limiter.allowed = False

    assert (
        client.post(
            reverse("web:register"),
            {
                "email": "rl@example.com",
                "password1": "StrongPass123!",
                "password2": "StrongPass123!",
            },
            HTTP_X_REAL_IP="203.0.113.10",
        ).status_code
        == 429
    )
    assert (
        client.post(
            reverse("web:login"),
            {"email": "rl@example.com", "password": "StrongPass123!"},
            HTTP_X_REAL_IP="203.0.113.10",
        ).status_code
        == 429
    )
    assert (
        client.post(
            reverse("web:password_reset_request"),
            {"email": "rl@example.com"},
            HTTP_X_REAL_IP="203.0.113.10",
        ).status_code
        == 429
    )

    user = User.objects.create_user(
        email="rl-user@example.com",
        password="StrongPass123!",
        is_email_verified=False,
    )
    client.force_login(user)

    assert (
        client.post(
            reverse("web:verify_email"),
            {"code": "123456"},
            HTTP_X_REAL_IP="203.0.113.10",
        ).status_code
        == 429
    )
    assert (
        client.post(
            reverse("web:account_request_order_access"),
            {"phone": "+79991234567"},
            HTTP_X_REAL_IP="203.0.113.10",
        ).status_code
        == 429
    )


@pytest.mark.django_db
def test_captcha_rejection_blocks_registration_and_login(
    client: Client,
    _stub_external_guards: tuple[_StubRateLimiter, _StubCaptchaProvider],
) -> None:
    _, captcha = _stub_external_guards
    captcha.valid = False

    reg_resp = client.post(
        reverse("web:register"),
        {
            "email": "nocaptcha@example.com",
            "password1": "StrongPass123!",
            "password2": "StrongPass123!",
            "smart-token": "bad-token",
            "website": "",
        },
    )
    assert reg_resp.status_code == 200
    assert User.objects.filter(email="nocaptcha@example.com").count() == 0

    User.objects.create_user(
        email="valid@example.com",
        password="StrongPass123!",
        is_email_verified=True,
    )
    login_resp = client.post(
        reverse("web:login"),
        {
            "email": "valid@example.com",
            "password": "StrongPass123!",
            "smart-token": "bad-token",
            "website": "",
        },
    )
    assert login_resp.status_code == 200
    assert "_auth_user_id" not in client.session