"""
Тонкие контроллеры личного кабинета пользователя (Этап 6):
- просмотр статуса подтверждения Email и допуска к B2C-заявкам;
- подача заявки на допуск с валидацией РФ-телефона (POST-only).
"""

from __future__ import annotations

from typing import Any

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from config.container import get_account_service, get_rate_limiter
from core.exceptions import (
    AccountError,
    EmailNotVerifiedError,
    InvalidPhoneError,
    OrderAccessAlreadyGrantedError,
    OrderAccessAlreadyRequestedError,
    PhoneRequiredForOrderAccessError,
)
from db.users.models import OrderAccessStatus, User
from web.forms import OrderAccessRequestForm
from web.http import get_client_ip


def _can_request_order_access(user: User) -> bool:
    return user.is_email_verified and user.order_access_status in (
        OrderAccessStatus.NONE,
        OrderAccessStatus.REJECTED,
    )


def _build_dashboard_context(
    user: User,
    *,
    order_access_form: OrderAccessRequestForm | None = None,
) -> dict[str, Any]:
    can_request = _can_request_order_access(user)
    if order_access_form is None and can_request:
        order_access_form = OrderAccessRequestForm(initial={"phone": user.phone})

    return {
        "account_user": user,
        "can_request_order_access": can_request,
        "order_access_form": order_access_form,
        "OrderAccessStatus": OrderAccessStatus,
    }


@never_cache
@login_required
@require_GET
def account_dashboard_view(request: HttpRequest) -> HttpResponse:
    context = _build_dashboard_context(request.user)
    return render(request, "web/account/dashboard.html", context)


@never_cache
@login_required
@require_POST
def request_order_access_view(request: HttpRequest) -> HttpResponse:
    form = OrderAccessRequestForm(request.POST)

    client_ip = get_client_ip(request) or "unknown"
    rate_limit_key = f"account:order_access:{client_ip}"
    if not get_rate_limiter().is_allowed(
        rate_limit_key,
        limit=settings.SECURITY_AUTH_RATE_LIMIT_PER_MINUTE,
    ):
        form.add_error(None, "Слишком много запросов. Повторите через минуту.")
        context = _build_dashboard_context(request.user, order_access_form=form)
        return render(request, "web/account/dashboard.html", context, status=429)

    if not form.is_valid():
        context = _build_dashboard_context(request.user, order_access_form=form)
        return render(request, "web/account/dashboard.html", context)

    try:
        get_account_service().request_order_access(
            request.user.pk,
            form.cleaned_data["phone"],
        )
    except (PhoneRequiredForOrderAccessError, InvalidPhoneError) as exc:
        form.add_error("phone", str(exc))
        context = _build_dashboard_context(request.user, order_access_form=form)
        return render(request, "web/account/dashboard.html", context)
    except EmailNotVerifiedError as exc:
        messages.warning(request, str(exc))
        return redirect("web:verify_email")
    except (OrderAccessAlreadyRequestedError, OrderAccessAlreadyGrantedError) as exc:
        messages.info(request, str(exc))
        return redirect("web:account_dashboard")
    except AccountError as exc:
        messages.error(request, str(exc))
        return redirect("web:account_dashboard")

    messages.success(
        request,
        "Заявка на допуск к оформлению заказов отправлена на проверку.",
    )
    return redirect("web:account_dashboard")