"""
Тонкие контроллеры аутентификации и верификации (Этап 6):
- регистрация с паролем и опциональным запросом B2C-допуска;
- вход/выход (POST-only logout с CSRF);
- подтверждение Email по 6-значному OTP и повторная отправка с cooldown;
- сброс пароля по одноразовой ссылке через session-PRG (без утечки токена в Referer).
"""

from __future__ import annotations

import hashlib
import logging
import math
from typing import Any

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login, logout
from django.contrib.auth.password_validation import password_validators_help_texts
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_POST, require_http_methods

from config.container import (
    get_account_service,
    get_captcha_provider,
    get_login_lockout,
    get_rate_limiter,
)
from core.exceptions import (
    AccountError,
    ActionTokenAttemptsExceededError,
    ActionTokenExpiredError,
    ActionTokenInvalidError,
    CaptchaProviderError,
    EmailAlreadyExistsError,
    InvalidCredentialsError,
    InvalidPhoneError,
    PasswordValidationError,
    PhoneRequiredForOrderAccessError,
    ResendCooldownError,
)
from db.users.models import UserManager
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
PENDING_VERIFY_SESSION_KEY = "_pending_verify_user_id"


def _captcha_context() -> dict[str, Any]:
    return {
        "captcha_enabled": settings.CAPTCHA_PROVIDER == "yandex",
        "captcha_client_key": settings.CAPTCHA_CLIENT_KEY,
    }


def _register_context(form: RegisterForm) -> dict[str, Any]:
    return {
        "form": form,
        "password_help_texts": password_validators_help_texts(),
        **_captcha_context(),
    }

def _check_auth_rate_limit(request: HttpRequest, *, action: str) -> bool:
    client_ip = get_client_ip(request) or "unknown"
    key = f"auth:{action}:{client_ip}"
    return get_rate_limiter().allow(
        key,
        limit=settings.SECURITY_AUTH_RATE_LIMIT_PER_MINUTE,
    )


def _login_lockout_key(request: HttpRequest, email: str) -> str:
    client_ip = get_client_ip(request) or "unknown"
    normalized_email = UserManager.normalize_email(email)
    raw = f"{client_ip}:{normalized_email}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _format_lockout_wait(seconds: int) -> str:
    minutes = max(1, math.ceil(seconds / 60))
    return f"{minutes} мин."

def _verify_captcha(request: HttpRequest) -> bool:
    token = (request.POST.get("smart-token") or "").strip()
    client_ip = get_client_ip(request)
    try:
        return get_captcha_provider().verify(token, client_ip)
    except CaptchaProviderError:
        logger.exception("Captcha provider error for ip=%s", client_ip or "unknown")
        return False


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


def _resolve_pending_verify_user(
    request: HttpRequest,
    *,
    login_hint: str,
) -> tuple[Any | None, HttpResponse | None]:
    if request.user.is_authenticated:
        if request.user.is_email_verified:
            request.session.pop(PENDING_VERIFY_SESSION_KEY, None)
            return None, redirect("web:account_dashboard")
        return request.user, None

    pending_id = request.session.get(PENDING_VERIFY_SESSION_KEY)
    if isinstance(pending_id, bool) or not isinstance(pending_id, int):
        request.session.pop(PENDING_VERIFY_SESSION_KEY, None)
        messages.info(request, login_hint)
        return None, redirect("web:login")

    user = get_account_service().get_pending_verification_user(pending_id)
    if user is None:
        request.session.pop(PENDING_VERIFY_SESSION_KEY, None)
        messages.info(request, login_hint)
        return None, redirect("web:login")

    return user, None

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
            _register_context(RegisterForm()),
        )

    form = RegisterForm(request.POST)
    if not _check_auth_rate_limit(request, action="register"):
        form.add_error(None, "Слишком много попыток. Повторите через минуту.")
        return render(
            request,
            "web/auth/register.html",
            _register_context(form),
            status=429,
        )

    if not form.is_valid():
        if form.is_honeypot_triggered:
            _log_honeypot(request, action="register")
            return render(
                request,
                "web/auth/register.html",
                _register_context(form),
                status=400,
            )
        return render(
            request,
            "web/auth/register.html",
            _register_context(form),
        )

    if not _verify_captcha(request):
        form.add_error(None, "Проверка капчи не пройдена. Попробуйте еще раз.")
        return render(
            request,
            "web/auth/register.html",
            _register_context(form),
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
        request.session[PENDING_VERIFY_SESSION_KEY] = user.pk
        messages.info(
            request,
            "Мы отправили 6-значный код подтверждения на ваш Email.",
        )
        return redirect("web:verify_email")

    return render(
        request,
        "web/auth/register.html",
        _register_context(form),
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
            {"form": LoginForm(), "next": next_url or ""},
        )

    form = LoginForm(request.POST)
    if not _check_auth_rate_limit(request, action="login"):
        form.add_error(None, "Слишком много попыток входа. Повторите через минуту.")
        return render(
            request,
            "web/auth/login.html",
            {"form": form, "next": next_url or ""},
            status=429,
        )

    if not form.is_valid():
        if form.is_honeypot_triggered:
            _log_honeypot(request, action="login")
            return render(
                request,
                "web/auth/login.html",
                {"form": form, "next": next_url or ""},
                status=400,
            )
        return render(
            request,
            "web/auth/login.html",
            {"form": form, "next": next_url or ""},
        )

    lockout = get_login_lockout()
    lockout_key = _login_lockout_key(request, form.cleaned_data["email"])
    retry_after = lockout.get_retry_after(lockout_key)
    if retry_after > 0:
        form.add_error(
                None,
            f"Слишком много неверных попыток входа. Повторите через {_format_lockout_wait(retry_after)}.",
        )
        return render(
            request,
            "web/auth/login.html",
            {"form": form, "next": next_url or ""},
            status=429,
        )

    try:
        user = get_account_service().authenticate_credentials(
            email=form.cleaned_data["email"],
            password=form.cleaned_data["password"],
        )
    except InvalidCredentialsError as exc:
        lockout_seconds = lockout.record_failure(lockout_key)
        if lockout_seconds > 0:
            form.add_error(
                None,
                f"Слишком много неверных попыток входа. Повторите через {_format_lockout_wait(lockout_seconds)}.",
            )
            return render(
                request,
                "web/auth/login.html",
                {"form": form, "next": next_url or ""},
                status=429,
            )
        form.add_error(None, str(exc))
        return render(
            request,
            "web/auth/login.html",
            {"form": form, "next": next_url or ""},
        )

    lockout.reset(lockout_key)
    if not user.is_email_verified:
        request.session[PENDING_VERIFY_SESSION_KEY] = user.pk
        messages.info(
            request,
            "Подтвердите Email, чтобы завершить регистрацию. При необходимости запросите новый код.",
        )
        return redirect("web:verify_email")
    request.session.pop(PENDING_VERIFY_SESSION_KEY, None)
    login(request, user, backend=_AUTH_BACKEND)
    request.session.set_expiry(None if form.cleaned_data["remember_me"] else 0)
    return redirect(next_url or settings.LOGIN_REDIRECT_URL)


@require_POST
def logout_view(request: HttpRequest) -> HttpResponse:
    logout(request)
    return redirect(settings.LOGOUT_REDIRECT_URL)


@never_cache
@require_http_methods(["GET", "POST"])
def verify_email_view(request: HttpRequest) -> HttpResponse:
    pending_user, redirect_resp = _resolve_pending_verify_user(
        request,
        login_hint="Войдите с Email и паролем, чтобы подтвердить почту или запросить новый код.",
    )
    if redirect_resp is not None or pending_user is None:
        return redirect_resp or redirect("web:login")

    if request.method == "GET":
        return render(
            request,
            "web/auth/verify_email.html",
            {"form": VerifyEmailOtpForm(), "pending_email": pending_user.email},
        )

    form = VerifyEmailOtpForm(request.POST)
    if not _check_auth_rate_limit(request, action="verify_email"):
        form.add_error(None, "Слишком много попыток. Повторите через минуту.")
        return render(
            request,
            "web/auth/verify_email.html",
            {"form": form, "pending_email": pending_user.email},
            status=429,
        )

    if not form.is_valid():
        return render(
            request,
            "web/auth/verify_email.html",
            {"form": form, "pending_email": pending_user.email},
        )

    try:
        verified_user = get_account_service().verify_email_otp(
            pending_user.pk,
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
        request.session.pop(PENDING_VERIFY_SESSION_KEY, None)
        login(request, verified_user, backend=_AUTH_BACKEND)
        messages.success(request, "Email успешно подтвержден.")
        return redirect("web:account_dashboard")

    return render(
        request,
        "web/auth/verify_email.html",
        {"form": form, "pending_email": pending_user.email},
    )


@never_cache
@require_POST
def resend_email_otp_view(request: HttpRequest) -> HttpResponse:
    pending_user, redirect_resp = _resolve_pending_verify_user(
        request,
        login_hint="Войдите с Email и паролем, чтобы запросить новый код подтверждения.",
    )
    if redirect_resp is not None or pending_user is None:
        return redirect_resp or redirect("web:login")

    if not _check_auth_rate_limit(request, action="resend_email_otp"):
        messages.error(request, "Слишком много запросов. Повторите через минуту.")
        return redirect("web:verify_email")

    try:
        get_account_service().resend_email_otp(pending_user.pk)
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
    request.session.pop(PENDING_VERIFY_SESSION_KEY, None)
    if request.user.is_authenticated:
        logout(request)
    messages.success(request, "Пароль успешно изменен. Войдите с новым паролем.")
    response = redirect("web:login")
    response["Referrer-Policy"] = "no-referrer"
    return response