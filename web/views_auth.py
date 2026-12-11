"""
Тонкие контроллеры аутентификации и верификации (Этап 6):
- регистрация с паролем и опциональным запросом B2C-допуска;
- вход/выход (POST-only logout с CSRF);
- подтверждение Email по 6-значному OTP и повторная отправка с cooldown;
- сброс пароля по одноразовой ссылке через session-PRG (без утечки токена в Referer).
"""

from __future__ import annotations

import logging
from typing import Any

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login, logout
from django.contrib.auth.decorators import login_required
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_POST, require_http_methods

from config.container import (
    get_account_service,
    get_captcha_provider,
    get_rate_limiter,
)
from core.exceptions import (
    AccountError,
    ActionTokenAttemptsExceededError,
    ActionTokenExpiredError,
    ActionTokenInvalidError,
    EmailAlreadyExistsError,
    InvalidCredentialsError,
    InvalidPhoneError,
    PasswordValidationError,
    PhoneRequiredForOrderAccessError,
    ResendCooldownError,
)
from web.forms import (
    LoginForm,
    PasswordResetConfirmForm,
    PasswordResetRequestForm,
    RegisterForm,
    VerifyEmailOtpForm,
)
from web.http import get_client_ip

logger = logging.getLogger(__name__)

_AUTH_BACKEND = "django.contrib.auth.backends.ModelBackend"
_PASSWORD_RESET_SESSION_KEY = "_password_reset_token"


def _captcha_context() -> dict[str, Any]:
    return {
        "captcha_enabled": settings.CAPTCHA_PROVIDER == "yandex",
        "captcha_client_key": settings.CAPTCHA_CLIENT_KEY,
    }


def _check_auth_rate_limit(request: HttpRequest, *, action: str) -> bool:
    client_ip = get_client_ip(request) or "unknown"
    key = f"auth:{action}:{client_ip}"
    return get_rate_limiter().is_allowed(
        key,
        limit=settings.SECURITY_AUTH_RATE_LIMIT_PER_MINUTE,
    )


def _verify_captcha(request: HttpRequest) -> bool:
    token = (request.POST.get("smart-token") or "").strip()
    client_ip = get_client_ip(request)
    return get_captcha_provider().verify(token, client_ip)


def _log_honeypot(request: HttpRequest, *, action: str) -> None:
    logger.warning(
        "Honeypot triggered on auth action=%s ip=%s",
        action,
        get_client_ip(request) or "unknown",
    )


def _extract_password_errors(exc: PasswordValidationError) -> list[str]:
    messages_attr = getattr(exc, "messages", None)
    if isinstance(messages_attr, (list, tuple)):
        return [str(item) for item in messages_attr]
    if exc.args and isinstance(exc.args[0], (list, tuple)):
        return [str(item) for item in exc.args[0]]
    return [str(exc)]


def _get_safe_next_url(request: HttpRequest) -> str | None:
    candidate = (
        request.POST.get("next") or request.GET.get("next") or ""
    ).strip()
    if candidate and url_has_allowed_host_and_scheme(
        url=candidate,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return candidate
    return None


@sensitive_post_parameters("password1", "password2")
@never_cache
@require_http_methods(["GET", "POST"])
def register_view(request: HttpRequest) -> HttpResponse:
    if request.user.is_authenticated:
        return redirect("web:account_dashboard")

    if request.method == "GET":
        return render(
            request,
            "web/auth/register.html",
            {"form": RegisterForm(), **_captcha_context()},
        )

    form = RegisterForm(request.POST)
    if not _check_auth_rate_limit(request, action="register"):
        form.add_error(None, "Слишком много попыток. Повторите через минуту.")
        return render(
            request,
            "web/auth/register.html",
            {"form": form, **_captcha_context()},
            status=429,
        )

    if not form.is_valid():
        if form.is_honeypot_triggered:
            _log_honeypot(request, action="register")
            return render(
                request,
                "web/auth/register.html",
                {"form": form, **_captcha_context()},
                status=400,
            )
        return render(
            request,
            "web/auth/register.html",
            {"form": form, **_captcha_context()},
        )

    if not _verify_captcha(request):
        form.add_error(None, "Проверка капчи не пройдена. Попробуйте еще раз.")
        return render(
            request,
            "web/auth/register.html",
            {"form": form, **_captcha_context()},
        )

    try:
        user = get_account_service().register(
            email=form.cleaned_data["email"],
            password=form.cleaned_data["password1"],
            request_order_access=bool(form.cleaned_data["request_order_access"]),
            phone=form.cleaned_data["phone"],
        )
    except EmailAlreadyExistsError as exc:
        form.add_error("email", str(exc))
    except PasswordValidationError as exc:
        for err in _extract_password_errors(exc):
            form.add_error("password1", err)
    except (PhoneRequiredForOrderAccessError, InvalidPhoneError) as exc:
        form.add_error("phone", str(exc))
    except AccountError as exc:
        form.add_error(None, str(exc))
    else:
        login(request, user, backend=_AUTH_BACKEND)
        messages.info(
            request,
            "Мы отправили 6-значный код подтверждения на ваш Email.",
        )
        return redirect("web:verify_email")

    return render(
        request,
        "web/auth/register.html",
        {"form": form, **_captcha_context()},
    )


@sensitive_post_parameters("password")
@never_cache
@require_http_methods(["GET", "POST"])
def login_view(request: HttpRequest) -> HttpResponse:
    next_url = _get_safe_next_url(request)
    if request.user.is_authenticated:
        return redirect(next_url or settings.LOGIN_REDIRECT_URL)

    if request.method == "GET":
        return render(
            request,
            "web/auth/login.html",
            {"form": LoginForm(), "next": next_url or "", **_captcha_context()},
        )

    form = LoginForm(request.POST)
    if not _check_auth_rate_limit(request, action="login"):
        form.add_error(None, "Слишком много попыток входа. Повторите через минуту.")
        return render(
            request,
            "web/auth/login.html",
            {"form": form, "next": next_url or "", **_captcha_context()},
            status=429,
        )

    if not form.is_valid():
        if form.is_honeypot_triggered:
            _log_honeypot(request, action="login")
            return render(
                request,
                "web/auth/login.html",
                {"form": form, "next": next_url or "", **_captcha_context()},
                status=400,
            )
        return render(
            request,
            "web/auth/login.html",
            {"form": form, "next": next_url or "", **_captcha_context()},
        )

    if not _verify_captcha(request):
        form.add_error(None, "Проверка капчи не пройдена. Попробуйте еще раз.")
        return render(
            request,
            "web/auth/login.html",
            {"form": form, "next": next_url or "", **_captcha_context()},
        )

    try:
        user = get_account_service().authenticate_credentials(
            email=form.cleaned_data["email"],
            password=form.cleaned_data["password"],
        )
    except InvalidCredentialsError as exc:
        form.add_error(None, str(exc))
        return render(
            request,
            "web/auth/login.html",
            {"form": form, "next": next_url or "", **_captcha_context()},
        )

    login(request, user, backend=_AUTH_BACKEND)
    if not user.is_email_verified:
        messages.info(request, "Подтвердите Email, чтобы завершить настройку аккаунта.")
        return redirect("web:verify_email")
    return redirect(next_url or settings.LOGIN_REDIRECT_URL)


@require_POST
def logout_view(request: HttpRequest) -> HttpResponse:
    logout(request)
    return redirect(settings.LOGOUT_REDIRECT_URL)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def verify_email_view(request: HttpRequest) -> HttpResponse:
    if request.user.is_email_verified:
        return redirect("web:account_dashboard")

    if request.method == "GET":
        return render(
            request,
            "web/auth/verify_email.html",
            {"form": VerifyEmailOtpForm()},
        )

    form = VerifyEmailOtpForm(request.POST)
    if not _check_auth_rate_limit(request, action="verify_email"):
        form.add_error(None, "Слишком много попыток. Повторите через минуту.")
        return render(
            request,
            "web/auth/verify_email.html",
            {"form": form},
            status=429,
        )

    if not form.is_valid():
        return render(request, "web/auth/verify_email.html", {"form": form})

    try:
        get_account_service().verify_email_otp(
            request.user.pk,
            form.cleaned_data["code"],
        )
    except (
        ActionTokenInvalidError,
        ActionTokenExpiredError,
        ActionTokenAttemptsExceededError,
    ) as exc:
        form.add_error("code", str(exc))
    except AccountError as exc:
        form.add_error(None, str(exc))
    else:
        messages.success(request, "Email успешно подтвержден.")
        return redirect("web:account_dashboard")

    return render(request, "web/auth/verify_email.html", {"form": form})


@never_cache
@login_required
@require_POST
def resend_email_otp_view(request: HttpRequest) -> HttpResponse:
    if request.user.is_email_verified:
        return redirect("web:account_dashboard")

    if not _check_auth_rate_limit(request, action="resend_email_otp"):
        messages.error(request, "Слишком много запросов. Повторите через минуту.")
        return redirect("web:verify_email")

    try:
        get_account_service().resend_email_otp(request.user.pk)
    except ResendCooldownError as exc:
        messages.warning(request, str(exc))
    except AccountError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Новый код подтверждения отправлен на ваш Email.")

    return redirect("web:verify_email")


@never_cache
@require_http_methods(["GET", "POST"])
def password_reset_request_view(request: HttpRequest) -> HttpResponse:
    if request.method == "GET":
        return render(
            request,
            "web/auth/password_reset_request.html",
            {"form": PasswordResetRequestForm(), **_captcha_context()},
        )

    form = PasswordResetRequestForm(request.POST)
    if not _check_auth_rate_limit(request, action="password_reset_request"):
        form.add_error(None, "Слишком много запросов. Повторите через минуту.")
        return render(
            request,
            "web/auth/password_reset_request.html",
            {"form": form, **_captcha_context()},
            status=429,
        )

    if not form.is_valid():
        if form.is_honeypot_triggered:
            _log_honeypot(request, action="password_reset_request")
            return render(
                request,
                "web/auth/password_reset_request.html",
                {"form": form, **_captcha_context()},
                status=400,
            )
        return render(
            request,
            "web/auth/password_reset_request.html",
            {"form": form, **_captcha_context()},
        )

    if not _verify_captcha(request):
        form.add_error(None, "Проверка капчи не пройдена. Попробуйте еще раз.")
        return render(
            request,
            "web/auth/password_reset_request.html",
            {"form": form, **_captcha_context()},
        )

    get_account_service().request_password_reset(form.cleaned_data["email"])
    messages.success(
        request,
        "Если аккаунт с таким Email зарегистрирован, мы отправили письмо со ссылкой для сброса пароля.",
    )
    return redirect("web:password_reset_request")


@sensitive_post_parameters("new_password1", "new_password2")
@never_cache
@require_http_methods(["GET", "POST"])
def password_reset_confirm_view(request: HttpRequest) -> HttpResponse:
    account_service = get_account_service()

    if request.method == "GET":
        query_token = (request.GET.get("token") or "").strip()
        if query_token:
            if account_service.validate_password_reset_token(query_token):
                request.session[_PASSWORD_RESET_SESSION_KEY] = query_token
                response = redirect("web:password_reset_confirm")
                response["Referrer-Policy"] = "no-referrer"
                return response

            request.session.pop(_PASSWORD_RESET_SESSION_KEY, None)
            response = render(
                request,
                "web/auth/password_reset_confirm.html",
                {"token_valid": False, "form": None},
            )
            response["Referrer-Policy"] = "no-referrer"
            return response

        session_token = request.session.get(_PASSWORD_RESET_SESSION_KEY, "")
        if not account_service.validate_password_reset_token(session_token):
            request.session.pop(_PASSWORD_RESET_SESSION_KEY, None)
            response = render(
                request,
                "web/auth/password_reset_confirm.html",
                {"token_valid": False, "form": None},
            )
            response["Referrer-Policy"] = "no-referrer"
            return response

        response = render(
            request,
            "web/auth/password_reset_confirm.html",
            {"token_valid": True, "form": PasswordResetConfirmForm()},
        )
        response["Referrer-Policy"] = "no-referrer"
        return response

    form = PasswordResetConfirmForm(request.POST)
    if not _check_auth_rate_limit(request, action="password_reset_confirm"):
        form.add_error(None, "Слишком много попыток. Повторите через минуту.")
        response = render(
            request,
            "web/auth/password_reset_confirm.html",
            {"token_valid": True, "form": form},
            status=429,
        )
        response["Referrer-Policy"] = "no-referrer"
        return response

    session_token = request.session.get(_PASSWORD_RESET_SESSION_KEY, "")
    if not session_token:
        response = render(
            request,
            "web/auth/password_reset_confirm.html",
            {"token_valid": False, "form": None},
        )
        response["Referrer-Policy"] = "no-referrer"
        return response

    if not form.is_valid():
        response = render(
            request,
            "web/auth/password_reset_confirm.html",
            {"token_valid": True, "form": form},
        )
        response["Referrer-Policy"] = "no-referrer"
        return response

    try:
        account_service.confirm_password_reset(
            session_token,
            form.cleaned_data["new_password1"],
        )
    except PasswordValidationError as exc:
        for err in _extract_password_errors(exc):
            form.add_error("new_password1", err)
        response = render(
            request,
            "web/auth/password_reset_confirm.html",
            {"token_valid": True, "form": form},
        )
        response["Referrer-Policy"] = "no-referrer"
        return response
    except (ActionTokenExpiredError, ActionTokenInvalidError):
        request.session.pop(_PASSWORD_RESET_SESSION_KEY, None)
        response = render(
            request,
            "web/auth/password_reset_confirm.html",
            {"token_valid": False, "form": None},
        )
        response["Referrer-Policy"] = "no-referrer"
        return response

    request.session.pop(_PASSWORD_RESET_SESSION_KEY, None)
    if request.user.is_authenticated:
        logout(request)
    messages.success(request, "Пароль успешно изменен. Войдите с новым паролем.")
    response = redirect("web:login")
    response["Referrer-Policy"] = "no-referrer"
    return response