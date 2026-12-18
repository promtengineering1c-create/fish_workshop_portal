"""
Тонкие контроллеры клиентского контура B2C-заявок (Этап 8.1):
- список заявок и ведение нескольких черновиков DRAFT;
- добавление позиций с витрины, копирование прошлой заявки в новый черновик;
- правка количества, дублирование/удаление строк, оформление (SENT),
  подтверждение условий (IN_PROGRESS) и отмена (CANCELLED) на plain POST-формах.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
import io
import logging
from uuid import UUID

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import FileResponse, Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from config.container import get_order_service
from core.exceptions import (
    OrderAccessDeniedError,
    OrderEmptyError,
    OrderInvalidStateError,
    OrderItemNotFoundError,
    OrderNotFoundError,
    OrderProductNotFoundError,
    OrderRenderError,
    OrderRevisionConflictError,
    OrderValidationError,
)
from db.orders.models import OrderStatus
from db.users.models import OrderAccessStatus, User
from services.order_service import CANCELLABLE_STATUSES, ZERO_DECIMAL
from web.forms import (
    OrderAddItemsForm,
    OrderRevisionActionForm,
    OrderSaveDraftForm,
    OrderSelectDraftForm,
)
from web.views_account import ensure_verified_user

logger = logging.getLogger(__name__)

ACTIVE_ORDER_DRAFT_SESSION_KEY = "active_order_draft_id"
_XLSX_CONTENT_TYPE = (
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
)

ACTIVE_ORDER_DRAFT_SESSION_KEY = "active_order_draft_id"


def _has_order_access(user: User) -> bool:
    return (
        user.is_authenticated
        and user.is_email_verified
        and user.order_access_status == OrderAccessStatus.APPROVED
    )


def _safe_next_url(request: HttpRequest, raw_next: str | None, fallback: str) -> str:
    candidate = (raw_next or "").strip()
    if candidate and url_has_allowed_host_and_scheme(
        url=candidate,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return candidate
    return fallback


def _clear_active_draft_if_matches(request: HttpRequest, order_id: int) -> None:
    if request.session.get(ACTIVE_ORDER_DRAFT_SESSION_KEY) == order_id:
        request.session.pop(ACTIVE_ORDER_DRAFT_SESSION_KEY, None)


@never_cache
@login_required
@require_GET
def order_list_view(request: HttpRequest) -> HttpResponse:
    unverified_redirect = ensure_verified_user(request)
    if unverified_redirect is not None:
        return unverified_redirect

    orders = get_order_service().list_user_orders(
        request.user.pk,
        prefetch_items=True,
    )
    drafts = [order for order in orders if order.status == OrderStatus.DRAFT]
    submitted_orders = [order for order in orders if order.status != OrderStatus.DRAFT]

    context = {
        "can_create_order": _has_order_access(request.user),
        "drafts": drafts,
        "submitted_orders": submitted_orders,
        "active_draft_id": request.session.get(ACTIVE_ORDER_DRAFT_SESSION_KEY),
        "OrderStatus": OrderStatus,
    }
    return render(request, "web/orders/list.html", context)


@never_cache
@login_required
@require_GET
def order_detail_view(request: HttpRequest, order_id: int) -> HttpResponse:
    unverified_redirect = ensure_verified_user(request)
    if unverified_redirect is not None:
        return unverified_redirect

    try:
        order = get_order_service().get_user_order(
            request.user.pk,
            order_id,
            prefetch_items=True,
        )
    except OrderNotFoundError as exc:
        raise Http404(str(exc)) from exc

    items = list(order.items.all())
    can_create = _has_order_access(request.user)
    is_draft = order.status == OrderStatus.DRAFT

    context = {
        "order": order,
        "items": items,
        "can_create_order": can_create,
        "can_edit_draft": is_draft and can_create,
        "can_delete_draft": is_draft,
        "can_confirm": order.status == OrderStatus.NEEDS_CONFIRMATION,
        "can_cancel": order.status in CANCELLABLE_STATUSES,
        "has_zero_qty_items": is_draft and any(
            item.qty_requested == ZERO_DECIMAL for item in items
        ),
        "is_active_draft": (
            is_draft
            and request.session.get(ACTIVE_ORDER_DRAFT_SESSION_KEY) == order.pk
        ),
        "OrderStatus": OrderStatus,
    }
    return render(request, "web/orders/detail.html", context)


@never_cache
@login_required
@require_GET
def order_download_xlsx_view(request: HttpRequest, order_id: int) -> HttpResponse:
    unverified_redirect = ensure_verified_user(request)
    if unverified_redirect is not None:
        return unverified_redirect

    try:
        order, content = get_order_service().export_order_xlsx(
            order_id,
            user_id=request.user.pk,
            prefill_fact_if_sent=False,
        )
    except OrderNotFoundError as exc:
        raise Http404(str(exc)) from exc
    except OrderRenderError:
        logger.exception(
            "Failed to render order #%d xlsx for user #%d",
            order_id,
            request.user.pk,
        )
        messages.error(
            request,
            "Не удалось сформировать файл заявки (.xlsx). Попробуйте позже.",
        )
        return redirect("web:order_detail", order_id=order_id)

    response = FileResponse(
        io.BytesIO(content),
        as_attachment=True,
        filename=f"order_{order.pk}_r{order.revision}.xlsx",
        content_type=_XLSX_CONTENT_TYPE,
    )
    response["Cache-Control"] = "no-store"
    return response

@never_cache
@login_required
@require_POST
def order_create_draft_view(request: HttpRequest) -> HttpResponse:
    unverified_redirect = ensure_verified_user(request)
    if unverified_redirect is not None:
        return unverified_redirect

    try:
        draft = get_order_service().create_draft(request.user.pk)
    except OrderAccessDeniedError as exc:
        messages.error(request, str(exc))
        return redirect("web:account_dashboard")

    request.session[ACTIVE_ORDER_DRAFT_SESSION_KEY] = draft.pk
    messages.success(request, f"Создан новый черновик: {draft.draft_title}.")
    return redirect("web:order_detail", order_id=draft.pk)


@never_cache
@login_required
@require_POST
def order_select_draft_view(request: HttpRequest) -> HttpResponse:
    unverified_redirect = ensure_verified_user(request)
    if unverified_redirect is not None:
        return unverified_redirect

    form = OrderSelectDraftForm(request.POST)
    fallback = reverse("web:index") + "#price"
    if not form.is_valid():
        messages.error(request, "Некорректный идентификатор черновика.")
        return redirect(fallback)

    target_url = _safe_next_url(request, form.cleaned_data.get("next"), fallback)
    draft_id: int | None = form.cleaned_data.get("draft_id")
    if draft_id is None:
        request.session.pop(ACTIVE_ORDER_DRAFT_SESSION_KEY, None)
        messages.info(
            request,
            "Следующая добавленная позиция создаст новый черновик заявки.",
        )
        return redirect(target_url)

    try:
        order = get_order_service().get_user_order(
            request.user.pk,
            draft_id,
            prefetch_items=False,
        )
    except OrderNotFoundError:
        request.session.pop(ACTIVE_ORDER_DRAFT_SESSION_KEY, None)
        messages.warning(request, "Выбранный черновик не найден.")
        return redirect(target_url)

    if order.status != OrderStatus.DRAFT:
        _clear_active_draft_if_matches(request, order.pk)
        messages.warning(
            request,
            f"Заявка #{order.pk} уже оформлена и не может использоваться как черновик.",
        )
        return redirect(target_url)

    request.session[ACTIVE_ORDER_DRAFT_SESSION_KEY] = order.pk
    messages.info(request, f"Активный черновик для добавления: {order.draft_title}.")
    return redirect(target_url)


@never_cache
@login_required
@require_POST
def order_add_items_view(request: HttpRequest) -> HttpResponse:
    unverified_redirect = ensure_verified_user(request)
    if unverified_redirect is not None:
        return unverified_redirect

    form = OrderAddItemsForm(request.POST)  
    fallback = reverse("web:index") + "#price"
    if not form.is_valid():
        messages.error(request, "Некорректные параметры добавления позиций.")
        return redirect(fallback)

    target_url = _safe_next_url(request, form.cleaned_data.get("next"), fallback)
    target_order_id: int | None = form.cleaned_data.get("order_id")
    selected_indices = request.POST.getlist("selected")
    if not selected_indices:
        messages.warning(request, "Выберите хотя бы одну позицию из прайс-листа.")
        return redirect(target_url)

    keys: list[tuple[str, str]] = []
    for idx in selected_indices:
        category = request.POST.get(f"cat_{idx}", "")
        sku = (request.POST.get(f"sku_{idx}") or "").strip()
        if not sku:
            messages.error(
                request,
                "Некорректный состав выбранных позиций. Обновите страницу.",
            )
            return redirect(target_url)
        keys.append((category, sku))

    try:
        order, added_count = get_order_service().add_items_from_catalog(
            request.user.pk,
            keys,
            order_id=target_order_id,
        )
    except OrderAccessDeniedError as exc:
        messages.error(request, str(exc))
        return redirect("web:account_dashboard")
    except (OrderNotFoundError, OrderInvalidStateError) as exc:
        if target_order_id is not None:
            _clear_active_draft_if_matches(request, target_order_id)
        messages.warning(request, str(exc))
        return redirect(target_url)
    except (OrderProductNotFoundError, OrderValidationError) as exc:
        messages.error(request, str(exc))
        return redirect(target_url)

    request.session[ACTIVE_ORDER_DRAFT_SESSION_KEY] = order.pk
    messages.success(
        request,
        f"В {order.draft_title} добавлено позиций: {added_count}.",
     )
    return redirect("web:order_detail", order_id=order.pk)


@never_cache
@login_required
@require_POST
def order_copy_view(request: HttpRequest, order_id: int) -> HttpResponse:
    unverified_redirect = ensure_verified_user(request)
    if unverified_redirect is not None:
        return unverified_redirect

    try:
        result = get_order_service().copy_order_to_draft(
            request.user.pk,
            order_id,
        )
    except OrderAccessDeniedError as exc:
        messages.error(request, str(exc))
        return redirect("web:account_dashboard")
    except OrderNotFoundError as exc:
        raise Http404(str(exc)) from exc
    except OrderValidationError as exc:
        messages.error(request, str(exc))
        return redirect("web:order_detail", order_id=order_id)

    new_draft = result.order
    request.session[ACTIVE_ORDER_DRAFT_SESSION_KEY] = new_draft.pk
    messages.success(
        request,
        f"Создан новый черновик: {new_draft.draft_title}.",
    )
    if result.skipped_items:
        messages.warning(
            request,
            "Позиции отсутствуют в актуальном прайсе и не перенесены: "
            + ", ".join(result.skipped_items),
        )
    return redirect("web:order_detail", order_id=new_draft.pk)


@never_cache
@login_required
@require_POST
def order_save_draft_view(
    request: HttpRequest,
    order_id: int,
) -> HttpResponse:
    unverified_redirect = ensure_verified_user(request)
    if unverified_redirect is not None:
        return unverified_redirect

    form = OrderSaveDraftForm(request.POST)
    if not form.is_valid():
        messages.error(
            request,
            "Проверьте название черновика и ревизию заявки. Обновите страницу.",
        )
        return redirect("web:order_detail", order_id=order_id)

    qty_by_line_id: dict[UUID, Decimal] = {}
    for field_name, raw_value in request.POST.items():
        if not field_name.startswith("qty_"):
            continue
        try:
            line_id = UUID(field_name.removeprefix("qty_"))
            qty_by_line_id[line_id] = Decimal(raw_value.strip().replace(",", "."))
        except (ValueError, InvalidOperation):
            messages.error(
                request,
                "Укажите корректное числовое количество (0 или больше) для всех строк.",
            )
            return redirect("web:order_detail", order_id=order_id)
    
    try:
        _, changed = get_order_service().update_draft(
            request.user.pk,
            order_id,
            draft_name=form.cleaned_data["draft_name"],
            delivery_expected_at=form.cleaned_data["delivery_expected_at"],
            qty_by_line_id=qty_by_line_id,
            expected_revision=form.cleaned_data["revision"],
        )
    except OrderAccessDeniedError as exc:
        messages.error(request, str(exc))
        return redirect("web:account_dashboard")
    except OrderNotFoundError as exc:
        raise Http404(str(exc)) from exc
    except OrderRevisionConflictError as exc:
        messages.warning(
            request,
            f"{exc} Страница обновлена — проверьте актуальные данные.",
        )
    except (OrderItemNotFoundError, OrderInvalidStateError, OrderValidationError) as exc:
        messages.error(request, str(exc))
    else:
        if changed:
            messages.success(
                request,
                "Черновик сохранен.",
                extra_tags="order_draft_inline",
            )
        else:
            messages.info(
                request,
                "Изменений нет.",
                extra_tags="order_draft_inline",
            )

    return redirect("web:order_detail", order_id=order_id)


@never_cache
@login_required
@require_POST
def order_duplicate_item_view(
    request: HttpRequest,
    order_id: int,
    line_id: UUID,
) -> HttpResponse:
    unverified_redirect = ensure_verified_user(request)
    if unverified_redirect is not None:
        return unverified_redirect

    form = OrderRevisionActionForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Некорректная ревизия заявки. Обновите страницу.")
        return redirect("web:order_detail", order_id=order_id)

    try:
        get_order_service().duplicate_item(
            request.user.pk,
            order_id,
            line_id,
            expected_revision=form.cleaned_data["revision"],
        )
    except OrderAccessDeniedError as exc:
        messages.error(request, str(exc))
        return redirect("web:account_dashboard")
    except OrderNotFoundError as exc:
        raise Http404(str(exc)) from exc
    except OrderRevisionConflictError as exc:
        messages.warning(
            request,
            f"{exc} Страница обновлена — проверьте актуальные данные.",
        )
    except (OrderItemNotFoundError, OrderInvalidStateError, OrderValidationError) as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Строка продублирована.")

    return redirect("web:order_detail", order_id=order_id)


@never_cache
@login_required
@require_POST
def order_remove_item_view(
    request: HttpRequest,
    order_id: int,
    line_id: UUID,
) -> HttpResponse:
    unverified_redirect = ensure_verified_user(request)
    if unverified_redirect is not None:
        return unverified_redirect

    form = OrderRevisionActionForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Некорректная ревизия заявки. Обновите страницу.")
        return redirect("web:order_detail", order_id=order_id)

    try:
        get_order_service().remove_item(
            request.user.pk,
            order_id,
            line_id,
            expected_revision=form.cleaned_data["revision"],
        )
    except OrderAccessDeniedError as exc:
        messages.error(request, str(exc))
        return redirect("web:account_dashboard")
    except OrderNotFoundError as exc:
        raise Http404(str(exc)) from exc
    except OrderRevisionConflictError as exc:
        messages.warning(
            request,
            f"{exc} Страница обновлена — проверьте актуальные данные.",
        )
    except (OrderItemNotFoundError, OrderInvalidStateError) as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Позиция удалена из черновика.")

    return redirect("web:order_detail", order_id=order_id)


@never_cache
@login_required
@require_POST
def order_delete_draft_view(request: HttpRequest, order_id: int) -> HttpResponse:
    unverified_redirect = ensure_verified_user(request)
    if unverified_redirect is not None:
        return unverified_redirect

    form = OrderRevisionActionForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Некорректная ревизия заявки. Обновите страницу.")
        return redirect("web:order_detail", order_id=order_id)

    try:
        get_order_service().delete_draft(
            request.user.pk,
            order_id,
            expected_revision=form.cleaned_data["revision"],
        )
    except OrderNotFoundError as exc:
        raise Http404(str(exc)) from exc
    except OrderRevisionConflictError as exc:
        messages.warning(
            request,
            f"{exc} Страница обновлена — проверьте актуальные данные.",
        )
        return redirect("web:order_detail", order_id=order_id)
    except OrderInvalidStateError as exc:
        messages.error(request, str(exc))
        return redirect("web:order_detail", order_id=order_id)

    _clear_active_draft_if_matches(request, order_id)
    messages.success(request, "Черновик удален.")
    return redirect("web:order_list")


@never_cache
@login_required
@require_POST
def order_submit_view(request: HttpRequest, order_id: int) -> HttpResponse:
    unverified_redirect = ensure_verified_user(request)
    if unverified_redirect is not None:
        return unverified_redirect

    form = OrderRevisionActionForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Некорректная ревизия заявки. Обновите страницу.")
        return redirect("web:order_detail", order_id=order_id)

    try:
        result = get_order_service().submit_order(
            request.user.pk,
            order_id,
            expected_revision=form.cleaned_data["revision"],
        )
    except OrderAccessDeniedError as exc:
        messages.error(request, str(exc))
        return redirect("web:account_dashboard")
    except OrderNotFoundError as exc:
        raise Http404(str(exc)) from exc
    except OrderRevisionConflictError as exc:
        messages.warning(
            request,
            f"{exc} Страница обновлена — проверьте актуальные данные.",
        )
        return redirect("web:order_detail", order_id=order_id)
    except (OrderInvalidStateError, OrderEmptyError) as exc:
        messages.error(request, str(exc))
        return redirect("web:order_detail", order_id=order_id)

    order = result.order
    _clear_active_draft_if_matches(request, order.pk)
    if result.removed_zero_count > 0:
        messages.warning(
            request,
            f"Позиции с количеством 0 удалены при оформлении ({result.removed_zero_count} шт.).",
        )
    messages.success(request, f"Заявка #{order.pk} оформлена и отправлена в обработку.")
    return redirect("web:order_detail", order_id=order.pk)


@never_cache
@login_required
@require_POST
def order_confirm_view(request: HttpRequest, order_id: int) -> HttpResponse:
    unverified_redirect = ensure_verified_user(request)
    if unverified_redirect is not None:
        return unverified_redirect

    form = OrderRevisionActionForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Некорректная ревизия заявки. Обновите страницу.")
        return redirect("web:order_detail", order_id=order_id)

    try:
        order = get_order_service().confirm_order(
            request.user.pk,
            order_id,
            expected_revision=form.cleaned_data["revision"],
        )
    except OrderNotFoundError as exc:
        raise Http404(str(exc)) from exc
    except OrderRevisionConflictError as exc:
        messages.warning(
            request,
            f"{exc} Условия заявки изменились — проверьте актуальные данные перед подтверждением.",
        )
        return redirect("web:order_detail", order_id=order_id)
    except OrderInvalidStateError as exc:
        messages.error(request, str(exc))
        return redirect("web:order_detail", order_id=order_id)

    messages.success(
        request,
        f"Условия по заявке #{order.pk} подтверждены. Заявка переведена в работу.",
    )
    return redirect("web:order_detail", order_id=order.pk)


@never_cache
@login_required
@require_POST
def order_cancel_view(request: HttpRequest, order_id: int) -> HttpResponse:
    unverified_redirect = ensure_verified_user(request)
    if unverified_redirect is not None:
        return unverified_redirect

    form = OrderRevisionActionForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Некорректная ревизия заявки. Обновите страницу.")
        return redirect("web:order_detail", order_id=order_id)

    try:
        order = get_order_service().cancel_order(
            order_id,
            base_revision=form.cleaned_data["revision"],
            source="client",
            user_id=request.user.pk,
        )
    except OrderNotFoundError as exc:
        raise Http404(str(exc)) from exc
    except OrderRevisionConflictError as exc:
        messages.warning(
            request,
            f"{exc} Страница обновлена — проверьте актуальный статус заявки.",
        )
        return redirect("web:order_detail", order_id=order_id)
    except OrderInvalidStateError as exc:
        messages.error(request, str(exc))
        return redirect("web:order_detail", order_id=order_id)

    messages.success(request, f"Заявка #{order.pk} отменена.")
    return redirect("web:order_detail", order_id=order.pk)