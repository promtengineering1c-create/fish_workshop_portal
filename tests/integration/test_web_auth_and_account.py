"""Интеграционные тесты веб-контроллеров аутентификации и личного кабинета (Этап 6)."""

from __future__ import annotations

import re
from typing import Any

from django.test import Client
from django.urls import reverse
import pytest

from core.exceptions import CaptchaProviderError
from core.interfaces import ICaptchaProvider, ILoginLockout, IRateLimiter
from db.exchange.models import ExchangeOutboxEvent
from db.tasks.models import BackgroundTask
from db.users.models import OrderAccessStatus, User
from web import views_account, views_auth


class _StubRateLimiter(IRateLimiter):
    def __init__(self, *, allowed: bool = True) -> None:
        self.allowed = allowed
        self.calls: list[tuple[str, int | None, int, bool]] = []

    def allow(
        self,
        key: str,
        *,
        limit: int | None = None,
        window_seconds: int = 60,
        fail_closed: bool = False,
    ) -> bool:
        self.calls.append((key, limit, window_seconds, fail_closed))
        return self.allowed


class _StubCaptchaProvider(ICaptchaProvider):
    def __init__(self, *, valid: bool = True, raise_error: bool = False) -> None:
        self.valid = valid
        self.raise_error = raise_error
        self.calls: list[tuple[str, str]] = []

    def verify(self, token: str, client_ip: str) -> bool:
        self.calls.append((token, client_ip))
        if self.raise_error:
            raise CaptchaProviderError("provider unavailable")
        return self.valid


class _StubLoginLockout(ILoginLockout):
    def __init__(
        self,
        *,
        max_failures: int = 5,
        lockout_seconds: int = 900,
    ) -> None:
        self.max_failures = max_failures
        self.lockout_seconds = lockout_seconds
        self.failures: dict[str, int] = {}
        self.blocked: dict[str, int] = {}
        self.resets: list[str] = []

    def get_retry_after(self, key: str) -> int:
        return self.blocked.get(key, 0)

    def record_failure(self, key: str) -> int:
        count = self.failures.get(key, 0) + 1
        if count >= self.max_failures:
            self.failures.pop(key, None)
            self.blocked[key] = self.lockout_seconds
            return self.lockout_seconds
        self.failures[key] = count
        return 0

    def reset(self, key: str) -> None:
        self.resets.append(key)
        self.failures.pop(key, None)
        self.blocked.pop(key, None)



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


@pytest.fixture(autouse=True)
def _stub_login_lockout(
    monkeypatch: pytest.MonkeyPatch,
) -> _StubLoginLockout:
    """Изолирует login_view от Redis-счетчика неудачных попыток входа."""
    lockout = _StubLoginLockout()
    monkeypatch.setattr(views_auth, "get_login_lockout", lambda: lockout)
    return lockout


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

    # 1. Регистрация -> pending-сессия без авторизации и редирект на ввод OTP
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
    assert "_auth_user_id" not in client.session
    assert client.session.get(views_auth.PENDING_VERIFY_SESSION_KEY) == user.pk
    # До подтверждения Email доступ в ЛК закрыт
    assert client.get(reverse("web:account_dashboard")).status_code == 302

    # 2. Подтверждение OTP -> авторизация и редирект в ЛК
    otp_code = _extract_last_otp()
    verify_resp = client.post(reverse("web:verify_email"), {"code": otp_code})
    assert verify_resp.status_code == 302
    assert verify_resp["Location"] == reverse("web:account_dashboard")
    assert "_auth_user_id" in client.session
    assert views_auth.PENDING_VERIFY_SESSION_KEY not in client.session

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
def test_login_unverified_user_recovers_pending_state_and_resends_otp(
    client: Client,
) -> None:
    user = User.objects.create_user(
        email="unverified@example.com",
        password="StrongPass123!",
        is_email_verified=False,
    )

    # Без pending-сессии переход на verify-email отправляет на вход
    lost_resp = client.get(reverse("web:verify_email"))
    assert lost_resp.status_code == 302
    assert lost_resp["Location"] == reverse("web:login")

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
    assert "_auth_user_id" not in client.session
    assert client.session.get(views_auth.PENDING_VERIFY_SESSION_KEY) == user.pk

    # Resend OTP работает в pending-сессии и позволяет завершить регистрацию
    resend_resp = client.post(reverse("web:resend_email_otp"))
    assert resend_resp.status_code == 302
    assert resend_resp["Location"] == reverse("web:verify_email")

    otp_code = _extract_last_otp()
    verify_resp = client.post(reverse("web:verify_email"), {"code": otp_code})
    assert verify_resp.status_code == 302
    assert verify_resp["Location"] == reverse("web:account_dashboard")
    assert "_auth_user_id" in client.session
    user.refresh_from_db()
    assert user.is_email_verified is True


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

    # 2. Переход по ссылке с ?token=... переносит токен в сессию и делает редирект с no-referrer
    step1_resp = client.get(f"{confirm_url}?token={raw_token}")
    assert step1_resp.status_code == 302
    assert step1_resp["Location"] == confirm_url
    assert step1_resp["Referrer-Policy"] == "no-referrer"
    assert client.session.get("_password_reset_token") == raw_token

    # 3. GET без query рендерит форму с same-origin (без no-referrer, чтобы браузер не слал Origin: null)
    step2_resp = client.get(confirm_url)
    assert step2_resp.status_code == 200
    assert step2_resp["Referrer-Policy"] == "same-origin"
    assert step2_resp.context["token_valid"] is True

    # 4. Слабый пароль не сжигает токен и оставляет same-origin для повторного POST
    weak_resp = client.post(
        confirm_url,
        {"new_password1": "123", "new_password2": "123"},
    )
    assert weak_resp.status_code == 200
    assert weak_resp["Referrer-Policy"] == "same-origin"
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
    assert ok_resp["Referrer-Policy"] == "same-origin"
    assert "_password_reset_token" not in client.session

    user.refresh_from_db()
    assert user.check_password("BrandNewStrongPass456!") is True

    # 6. Повторный переход по использованной ссылке также идет через PRG-редирект с no-referrer
    reused_redirect = client.get(f"{confirm_url}?token={raw_token}")
    assert reused_redirect.status_code == 302
    assert reused_redirect["Location"] == confirm_url
    assert reused_redirect["Referrer-Policy"] == "no-referrer"

    reused_page = client.get(confirm_url)
    assert reused_page.status_code == 200
    assert reused_page["Referrer-Policy"] == "same-origin"
    assert reused_page.context["token_valid"] is False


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

    # Валидный телефон без чекбокса -> сохраняется только телефон, статус NONE, outbox пуст
    phone_only_resp = client.post(request_url, {"phone": "8 (999) 123-45-67"})
    assert phone_only_resp.status_code == 302
    assert phone_only_resp["Location"] == dashboard_url
    user.refresh_from_db()
    assert user.phone == "+79991234567"
    assert user.order_access_status == OrderAccessStatus.NONE
    assert ExchangeOutboxEvent.objects.count() == 0

    # Чекбокс без телефона -> ошибка валидации
    missing_phone_resp = client.post(
        request_url,
        {"phone": "", "request_order_access": "on"},
    )
    assert missing_phone_resp.status_code == 200
    assert ExchangeOutboxEvent.objects.count() == 0

    # Валидный РФ-телефон  чекбокс -> PENDING + CLIENT_SYNC в outbox
    ok_resp = client.post(
        request_url,
        {"phone": "8 (999) 123-45-67", "request_order_access": "on"},
    )
    assert ok_resp.status_code == 302
    assert ok_resp["Location"] == dashboard_url

    user.refresh_from_db()
    assert user.phone == "+79991234567"
    assert user.order_access_status == OrderAccessStatus.PENDING
    assert user.order_status_changed_at is not None
    assert ExchangeOutboxEvent.objects.filter(event_type="CLIENT_SYNC").count() == 1

    # При статусе PENDING изменение телефона запрещено
    blocked_resp = client.post(request_url, {"phone": "79990001122"})
    assert blocked_resp.status_code == 302
    user.refresh_from_db()
    assert user.phone == "+79991234567"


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

    pending_user = User.objects.create_user(
        email="rl-user@example.com",
        password="StrongPass123!",
        is_email_verified=False,
    )
    session = client.session
    session[views_auth.PENDING_VERIFY_SESSION_KEY] = pending_user.pk
    session.save()

    assert (
        client.post(
            reverse("web:verify_email"),
            {"code": "123456"},
            HTTP_X_REAL_IP="203.0.113.10",
        ).status_code
        == 429
    )

    verified_user = User.objects.create_user(
        email="rl-verified@example.com",
        password="StrongPass123!",
        is_email_verified=True,
    )
    client.force_login(verified_user)
    assert (
        client.post(
            reverse("web:account_request_order_access"),
            {"phone": "+79991234567"},
            HTTP_X_REAL_IP="203.0.113.10",
        ).status_code
        == 429
    )


@pytest.mark.django_db
def test_captcha_rejection_blocks_registration_but_not_login(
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
    assert len(captcha.calls) == 1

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
    # Вход защищен Redis-блокировкой вместо SmartCaptcha и не вызывает провайдера капчи
    assert login_resp.status_code == 302
    assert "_auth_user_id" in client.session
    assert len(captcha.calls) == 1

@pytest.mark.django_db
def test_captcha_provider_error_fails_closed_without_500(
    client: Client,
    _stub_external_guards: tuple[_StubRateLimiter, _StubCaptchaProvider],
) -> None:
    _, captcha = _stub_external_guards
    captcha.raise_error = True

    resp = client.post(
        reverse("web:register"),
        {
            "email": "captchaerr@example.com",
            "password1": "StrongPass123!",
            "password2": "StrongPass123!",
            "smart-token": "any-token",
            "website": "",
        },
    )
    assert resp.status_code == 200
    assert User.objects.filter(email="captchaerr@example.com").count() == 0


@pytest.mark.django_db
def test_login_lockout_triggers_429_and_resets_on_success(
    client: Client,
    _stub_login_lockout: _StubLoginLockout,
) -> None:
    _stub_login_lockout.max_failures = 3
    User.objects.create_user(
        email="locked@example.com",
        password="StrongPass123!",
        is_email_verified=True,
    )
    login_url = reverse("web:login")

    # Попытки 1 и 2 с неверным паролем -> 200 с ошибкой формы
    for _ in range(2):
        resp = client.post(
            login_url,
            {"email": "locked@example.com", "password": "WrongPassword!", "website": ""},
            HTTP_X_REAL_IP="203.0.113.20",
        )
        assert resp.status_code == 200
        assert "_auth_user_id" not in client.session

    # 3-я неудачная попытка достигает порога -> 429
    resp_locked = client.post(
        login_url,
        {"email": "locked@example.com", "password": "WrongPassword!", "website": ""},
        HTTP_X_REAL_IP="203.0.113.20",
    )
    assert resp_locked.status_code == 429
    assert "_auth_user_id" not in client.session

    # Во время активной блокировки даже верный пароль (и с другим регистром email) дает 429
    resp_still_locked = client.post(
        login_url,
        {"email": "LOCKED@example.com", "password": "StrongPass123!", "website": ""},
        HTTP_X_REAL_IP="203.0.113.20",
    )
    assert resp_still_locked.status_code == 429
    assert "_auth_user_id" not in client.session

    # Другой IP независим: после 1 ошибки успешный вход сбрасывает счетчик
    resp_other_fail = client.post(
        login_url,
        {"email": "locked@example.com", "password": "WrongPassword!", "website": ""},
        HTTP_X_REAL_IP="203.0.113.21",
    )
    assert resp_other_fail.status_code == 200

    resp_other_ok = client.post(
        login_url,
        {"email": "locked@example.com", "password": "StrongPass123!", "website": ""},
        HTTP_X_REAL_IP="203.0.113.21",
    )
    assert resp_other_ok.status_code == 302
    assert "_auth_user_id" in client.session
    assert len(_stub_login_lockout.resets) == 1
    assert _stub_login_lockout.failures == {}


@pytest.mark.django_db
def test_login_remember_me_controls_session_expiry(client: Client) -> None:
    User.objects.create_user(
        email="remember@example.com",
        password="StrongPass123!",
        is_email_verified=True,
    )
    login_url = reverse("web:login")

    # Без чекбокса remember_me сессия закрывается вместе с браузером
    resp_short = client.post(
        login_url,
        {"email": "remember@example.com", "password": "StrongPass123!", "website": ""},
    )
    assert resp_short.status_code == 302
    assert client.session.get_expire_at_browser_close() is True

    client.post(reverse("web:logout"))

    # С чекбоксом remember_me выставляется постоянная сессия
    resp_long = client.post(
        login_url,
        {
            "email": "remember@example.com",
            "password": "StrongPass123!",
            "remember_me": "on",
            "website": "",
        },
    )
    assert resp_long.status_code == 302
    assert client.session.get_expire_at_browser_close() is False
    assert client.session.get_expiry_age() > 0


@pytest.mark.django_db
def test_password_reset_confirm_passes_csrf_with_same_origin() -> None:
    user = User.objects.create_user(
        email="csrfreset@example.com",
        password="OldPassword123!",
        is_email_verified=True,
    )
    # enforce_csrf_checks=True включает CsrfViewMiddleware в тестовом клиенте
    csrf_client = Client(enforce_csrf_checks=True)
    confirm_url = reverse("web:password_reset_confirm")

    # Инициируем сброс через сервис, чтобы не зависеть от CSRF на форме запроса
    views_auth.get_account_service().request_password_reset(user.email)
    raw_token = _extract_last_reset_token()

    csrf_client.get(f"{confirm_url}?token={raw_token}")
    form_resp = csrf_client.get(confirm_url)
    assert form_resp["Referrer-Policy"] == "same-origin"

    # Берем CSRF-токен, который Django записал в cookie ответа формы
    csrf_token = csrf_client.cookies["csrftoken"].value
    # http://testserver — хост по умолчанию для django.test.Client
    post_resp = csrf_client.post(
        confirm_url,
        {
            "csrfmiddlewaretoken": csrf_token,
            "new_password1": "BrandNewStrongPass456!",
            "new_password2": "BrandNewStrongPass456!",
        },
        HTTP_ORIGIN="http://testserver",
    )
    assert post_resp.status_code == 302
    assert post_resp["Location"] == reverse("web:login")
