"""
Регистрация B2C-заявок Order / OrderItem в Django Admin (ADR-013):
- строго read-only карточка и inline-позиции (обход машины состояний и прямая правка line_total невозможны);
- все переходы жизненного цикла (mark_in_progress, set_facts, upload_facts, mark_received, cancel) выполняются через выделенные маршруты с передачей base_revision и делегированием в OrderService(source="admin").
"""

from __future__ import annotations

from decimal import Decimal
import io
import logging
from pathlib import Path
from typing import Any

from django import forms
from django.conf import settings
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import UploadedFile
from django.http import (
    FileResponse,
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseNotAllowed,
)
from django.shortcuts import redirect, render
from django.urls import URLPattern, path
from django.utils import timezone

from backoffice.site import WorkshopAdminSite
from core.dto import OrderFactLineData, OrderFactUpdateData
from core.exceptions import (
    OrderFactFileTooLargeError,
    OrderFactParseError,
    OrderFactValidationError,
    OrderInvalidStateError,
    OrderNotFoundError,
    OrderRenderError,
    OrderRevisionConflictError,
    RowError,
)
from db.orders.models import Order, OrderItem, OrderStatus
from services.order_service import CANCELLABLE_STATUSES, FACTS_ALLOWED_STATUSES

logger = logging.getLogger(__name__)

_MAX_DISPLAY_ERRORS = 50
_XLSX_CONTENT_TYPE = (
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
)
_DATETIME_LOCAL_FORMAT = "%Y-%m-%dT%H:%M"
_DELIVERY_INPUT_FORMATS = (
    _DATETIME_LOCAL_FORMAT,
    "%Y-%m-%d %H:%M",
    "%Y-%m-%d %H:%M:%S",
)


def _format_row_error(row: int | None, message: str) -> str:
    return f"Строка {row}: {message}" if row is not None else message


def _format_limit_mb(limit_bytes: int) -> str:
    mb = limit_bytes / (1024 * 1024)
    return f"{mb:g} МБ"


def _actor_label(request: HttpRequest) -> str:
    return getattr(request.user, "email", "") or request.user.get_username()

def _target_status_label_for_facts(status: str) -> str:
    if status in {OrderStatus.SENT, OrderStatus.NEEDS_CONFIRMATION}:
        return str(OrderStatus.NEEDS_CONFIRMATION.label)
    return str(OrderStatus.READY.label)


class OrderRevisionForm(forms.Form):
    """Минимальная форма передачи base_revision для POST-переходов статуса."""

    base_revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput())


class OrderDeliveryForm(forms.Form):
    """Форма изменения ожидаемой даты доставки активной заявки в /admin/."""

    base_revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput())
    delivery_expected_at = forms.DateTimeField(
        label="Ожидаемые дата и время доставки",
        required=False,
        input_formats=_DELIVERY_INPUT_FORMATS,
        widget=forms.DateTimeInput(
            format=_DATETIME_LOCAL_FORMAT,
            attrs={"type": "datetime-local"},
        ),
    )

class OrderFactsHeaderForm(forms.Form):
    """Заголовок формы ввода факта и ожидаемого времени доставки."""

    base_revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput())
    delivery_expected_at = forms.DateTimeField(
        label="Ожидаемые дата и время доставки",
        required=False,
        input_formats=_DELIVERY_INPUT_FORMATS,
        widget=forms.DateTimeInput(
            format=_DATETIME_LOCAL_FORMAT,
            attrs={"type": "datetime-local"},
        ),
    )


class OrderFactLineForm(forms.Form):
    """Строка формы ввода факта и цены с привязкой строго по line_id."""

    line_id = forms.UUIDField(widget=forms.HiddenInput())
    qty_fact = forms.DecimalField(
        label="Факт",
        min_value=Decimal("0"),
        max_digits=12,
        decimal_places=3,
        widget=forms.NumberInput(attrs={"step": "0.001", "min": "0"}),
    )
    price = forms.DecimalField(
        label="Цена",
        min_value=Decimal("0"),
        max_digits=12,
        decimal_places=2,
        widget=forms.NumberInput(attrs={"step": "0.01", "min": "0"}),
    )


OrderFactLineFormSet = forms.formset_factory(OrderFactLineForm, extra=0)


class OrderFactUploadForm(forms.Form):
    """Форма обратной загрузки факта и цен по заявке из .xlsx в Django Admin."""

    base_revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput())
    file = forms.FileField(
        label="Файл заявки с фактом и ценами (.xlsx)",
        widget=forms.FileInput(
            attrs={
                "accept": ".xlsx,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            }
        ),
    )

    def clean_file(self) -> UploadedFile:
        uploaded: UploadedFile = self.cleaned_data["file"]

        if Path(uploaded.name).suffix.lower() != ".xlsx":
            raise forms.ValidationError(
                "Допускаются только файлы с расширением .xlsx."
            )

        max_bytes: int = settings.CATALOG_XLSX_MAX_UPLOAD_BYTES
        if uploaded.size is not None and uploaded.size > max_bytes:
            raise forms.ValidationError(
                f"Размер файла превышает допустимый лимит ({_format_limit_mb(max_bytes)})."
            )

        return uploaded


class OrderItemInline(admin.TabularInline):
    model = OrderItem
    fields = (
        "sort_order",
        "category",
        "sku",
        "name",
        "unit",
        "qty_requested",
        "qty_fact",
        "price",
        "line_total",
        "line_id",
    )
    readonly_fields = fields
    ordering = ("sort_order", "id")
    extra = 0
    can_delete = False
    show_change_link = False

    def has_add_permission(
        self,
        request: HttpRequest,
        obj: Order | None = None,
    ) -> bool:
        return False

    def has_change_permission(
        self,
        request: HttpRequest,
        obj: Order | None = None,
    ) -> bool:
        return False

    def has_delete_permission(
        self,
        request: HttpRequest,
        obj: Order | None = None,
    ) -> bool:
        return False


class OrderAdmin(admin.ModelAdmin):
    admin_site: WorkshopAdminSite

    list_display = (
        "id",
        "user",
        "status",
        "revision",
        "total_amount",
        "delivery_expected_at",
        "submitted_at",
        "created_at",
    )
    list_filter = ("status", "created_at", "delivery_expected_at")
    search_fields = ("=id", "user__email", "user__phone", "items__sku", "items__name")
    ordering = ("-created_at", "-id")
    readonly_fields = (
        "id",
        "user",
        "status",
        "revision",
        "total_amount",
        "delivery_expected_at",
        "submitted_at",
        "confirmed_at",
        "cancelled_at",
        "created_at",
        "updated_at",
    )
    fields = readonly_fields
    inlines = (OrderItemInline,)
    change_form_template = "admin/orders/order/change_form.html"

    def get_queryset(self, request: HttpRequest) -> Any:
        return super().get_queryset(request).select_related("user")

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(
        self,
        request: HttpRequest,
        obj: Order | None = None,
    ) -> bool:
        return False

    def has_delete_permission(
        self,
        request: HttpRequest,
        obj: Order | None = None,
    ) -> bool:
        return False

    def has_workflow_permission(self, request: HttpRequest) -> bool:
        return request.user.has_perm("orders.manage_order_workflow")

    def render_change_form(
        self,
        request: HttpRequest,
        context: dict[str, Any],
        add: bool = False,
        change: bool = False,
        form_url: str = "",
        obj: Order | None = None,
    ) -> HttpResponse:
        if obj is not None:
            can_manage = self.has_workflow_permission(request)
            context.update(
                {
                    "has_workflow_permission": can_manage,
                    "can_download_xlsx": self.has_view_permission(request, obj),
                    "can_upload_facts": can_manage
                    and obj.status in FACTS_ALLOWED_STATUSES,
                    "can_set_facts": can_manage
                    and obj.status in FACTS_ALLOWED_STATUSES,
                    "can_set_delivery": can_manage
                    and obj.status
                    not in {
                        OrderStatus.DRAFT,
                        OrderStatus.RECEIVED,
                        OrderStatus.CANCELLED,
                    },
                    "can_mark_in_progress": can_manage
                    and obj.status == OrderStatus.SENT,
                    "can_mark_received": can_manage
                    and obj.status == OrderStatus.READY,
                    "can_cancel": can_manage and obj.status in CANCELLABLE_STATUSES,
                }
            )
        return super().render_change_form(
            request,
            context,
            add=add,
            change=change,
            form_url=form_url,
            obj=obj,
        )

    def get_urls(self) -> list[URLPattern]:
        custom_urls = [
            path(
                "<int:order_id>/download-xlsx/",
                self.admin_site.admin_view(self.download_xlsx_view),
                name="orders_order_download_xlsx",
            ),
            path(
                "<int:order_id>/upload-facts/",
                self.admin_site.admin_view(self.upload_facts_view),
                name="orders_order_upload_facts",
            ),
            path(
                "<int:order_id>/set-facts/",
                self.admin_site.admin_view(self.set_facts_view),
                name="orders_order_set_facts",
            ),
            path(
                "<int:order_id>/set-delivery/",
                self.admin_site.admin_view(self.set_delivery_view),
                name="orders_order_set_delivery",
            ),
            path(
                "<int:order_id>/mark-in-progress/",
                self.admin_site.admin_view(self.mark_in_progress_view),
                name="orders_order_mark_in_progress",
            ),
            path(
                "<int:order_id>/mark-received/",
                self.admin_site.admin_view(self.mark_received_view),
                name="orders_order_mark_received",
            ),
            path(
                "<int:order_id>/cancel/",
                self.admin_site.admin_view(self.cancel_view),
                name="orders_order_cancel",
            ),
        ]
        return custom_urls + super().get_urls()

    def _redirect_after_action(
        self,
        request: HttpRequest,
        order_id: int,
    ) -> HttpResponse:
        if self.has_view_permission(request):
            return redirect("admin:orders_order_change", order_id)
        return redirect("admin:orders_order_changelist")

    def _get_order_or_404(self, order_id: int) -> Order:
        try:
            return self.admin_site.order_service.get_order(
                order_id,
                select_user=True,
                prefetch_items=True,
            )
        except OrderNotFoundError as exc:
            raise Http404(str(exc)) from exc

    def download_xlsx_view(self, request: HttpRequest, order_id: int) -> HttpResponse:
        if request.method != "GET":
            return HttpResponseNotAllowed(["GET"])

        order = self._get_order_or_404(order_id)
        if not self.has_view_permission(request, order):
            raise PermissionDenied

        actor = _actor_label(request)
        try:
            exported_order, content = self.admin_site.order_service.export_order_xlsx(
                order.pk,
                prefill_fact_if_sent=True,
            )
        except OrderNotFoundError as exc:
            raise Http404(str(exc)) from exc
        except OrderRenderError as exc:
            logger.exception(
                "Admin download_xlsx failed for order #%d by %s",
                order.pk,
                actor,
            )
            messages.error(
                request,
                f"Не удалось сформировать файл заявки (.xlsx): {exc}",
            )
            return self._redirect_after_action(request, order.pk)

        response = FileResponse(
            io.BytesIO(content),
            as_attachment=True,
            filename=f"order_{exported_order.pk}_r{exported_order.revision}.xlsx",
            content_type=_XLSX_CONTENT_TYPE,
        )
        response["Cache-Control"] = "no-store"
        return response

    def upload_facts_view(self, request: HttpRequest, order_id: int) -> HttpResponse:
        if not self.has_workflow_permission(request):
            raise PermissionDenied

        order = self._get_order_or_404(order_id)
        row_errors: tuple[RowError, ...] = ()
        remaining_errors = 0
        actor = _actor_label(request)

        if request.method == "POST":
            form = OrderFactUploadForm(request.POST, request.FILES)
            if form.is_valid():
                uploaded: UploadedFile = form.cleaned_data["file"]
                try:
                    updated = self.admin_site.order_service.import_facts_from_xlsx(
                        uploaded.file,
                        expected_order_id=order.pk,
                        source="admin",
                        expected_revision=form.cleaned_data["base_revision"],
                    )
                except OrderNotFoundError as exc:
                    raise Http404(str(exc)) from exc
                except OrderFactFileTooLargeError as exc:
                    logger.warning(
                        "Admin upload_facts rejected (size) for order #%d by %s: %s",
                        order.pk,
                        actor,
                        exc,
                    )
                    form.add_error("file", str(exc))
                except (OrderRevisionConflictError, OrderInvalidStateError) as exc:
                    logger.warning(
                        "Admin upload_facts rejected for order #%d by %s: %s",
                        order.pk,
                        actor,
                        exc,
                    )
                    messages.error(request, str(exc))
                    return self._redirect_after_action(request, order.pk)
                except (OrderFactParseError, OrderFactValidationError) as exc:
                    logger.warning(
                        "Admin upload_facts failed (%s, %d error(s)) for order #%d by %s: %s",
                        type(exc).__name__,
                        len(exc.errors),
                        order.pk,
                        actor,
                        "; ".join(
                            _format_row_error(row, msg) for row, msg in exc.errors
                        ),
                    )
                    row_errors = exc.errors[:_MAX_DISPLAY_ERRORS]
                    remaining_errors = max(
                        0, len(exc.errors) - _MAX_DISPLAY_ERRORS
                    )
                else:
                    logger.info(
                        "Admin upload_facts succeeded for order #%d (r%d, total=%s) by %s",
                        updated.pk,
                        updated.revision,
                        updated.total_amount,
                        actor,
                    )
                    messages.success(
                        request,
                        f"Факт и цены по заявке #{updated.pk} загружены из .xlsx "
                        f"(ревизия {updated.revision}, итого {updated.total_amount} ₽). "
                        f"Статус переведен в «{updated.get_status_display()}».",
                    )
                    return self._redirect_after_action(request, updated.pk)
        else:
            if order.status not in FACTS_ALLOWED_STATUSES:
                messages.warning(
                    request,
                    "Загрузка факта из .xlsx доступна только для заявок в статусе "
                    "«Отправлена», «Требует подтверждения», «В работе» "
                    "или «Готова к выдаче».",
                )
                return self._redirect_after_action(request, order.pk)
            form = OrderFactUploadForm(
                initial={"base_revision": order.revision}
            )

        context = {
            **self.admin_site.each_context(request),
            "title": f"Загрузка факта из .xlsx — Заявка #{order.pk} (r{order.revision})",
            "opts": self.model._meta,
            "order": order,
            "target_status_label": _target_status_label_for_facts(order.status),
            "form": form,
            "row_errors": row_errors,
            "remaining_errors": remaining_errors,
            "max_upload_limit": _format_limit_mb(
                settings.CATALOG_XLSX_MAX_UPLOAD_BYTES
            ),
            "has_view_permission": self.has_view_permission(request),
        }
        return render(
            request,
            "admin/orders/order/upload_facts.html",
            context,
        )
    
    def set_facts_view(self, request: HttpRequest, order_id: int) -> HttpResponse:
        if not self.has_workflow_permission(request):
            raise PermissionDenied

        order = self._get_order_or_404(order_id)
        items = list(order.items.all())
        items_by_id = {str(item.line_id): item for item in items}
        row_errors: tuple[RowError, ...] = ()
        remaining_errors = 0
        actor = _actor_label(request)

        if request.method == "POST":
            header_form = OrderFactsHeaderForm(request.POST)
            line_formset = OrderFactLineFormSet(request.POST, prefix="lines")
            if header_form.is_valid() and line_formset.is_valid():
                delivery_dt = header_form.cleaned_data["delivery_expected_at"]
                if delivery_dt is not None and timezone.is_naive(delivery_dt):
                    delivery_dt = timezone.make_aware(
                        delivery_dt,
                        timezone.get_current_timezone(),
                    )
                fact_lines = tuple(
                    OrderFactLineData(
                        line_id=form.cleaned_data["line_id"],
                        qty_fact=form.cleaned_data["qty_fact"],
                        price=form.cleaned_data["price"],
                        source_row=idx,
                    )
                    for idx, form in enumerate(line_formset.forms, start=1)
                )
                payload = OrderFactUpdateData(
                    order_id=order.pk,
                    base_revision=header_form.cleaned_data["base_revision"],
                    delivery_expected_at=delivery_dt,
                    items=fact_lines,
                )
                try:
                    updated = self.admin_site.order_service.apply_facts(
                        payload,
                        source="admin",
                        expected_order_id=order.pk,
                    )
                except OrderNotFoundError as exc:
                    raise Http404(str(exc)) from exc
                except (OrderRevisionConflictError, OrderInvalidStateError) as exc:
                    logger.warning(
                        "Admin set_facts rejected for order #%d by %s: %s",
                        order.pk,
                        actor,
                        exc,
                    )
                    messages.error(request, str(exc))
                    return self._redirect_after_action(request, order.pk)
                except OrderFactValidationError as exc:
                    logger.warning(
                        "Admin set_facts validation failed for order #%d (%d error(s)) by %s: %s",
                        order.pk,
                        len(exc.errors),
                        actor,
                        "; ".join(
                            _format_row_error(row, msg) for row, msg in exc.errors
                        ),
                    )
                    row_errors = exc.errors[:_MAX_DISPLAY_ERRORS]
                    remaining_errors = max(
                        0, len(exc.errors) - _MAX_DISPLAY_ERRORS
                    )
                else:
                    logger.info(
                        "Admin set_facts succeeded for order #%d (r%d, total=%s) by %s",
                        updated.pk,
                        updated.revision,
                        updated.total_amount,
                        actor,
                    )
                    messages.success(
                        request,
                        f"Факт и цены по заявке #{updated.pk} применены "
                        f"(ревизия {updated.revision}, итого {updated.total_amount} ₽). "
                        f"Статус переведен в «{updated.get_status_display()}».",
                    )
                    return self._redirect_after_action(request, updated.pk)
        else:
            if order.status not in FACTS_ALLOWED_STATUSES:
                messages.warning(
                    request,
                    "Ввод факта и цен доступен только для заявок в статусе "
                    "«Отправлена», «Требует подтверждения», «В работе» "
                    "или «Готова к выдаче».",
                )
                return self._redirect_after_action(request, order.pk)

            initial_delivery = (
                timezone.localtime(order.delivery_expected_at).strftime(
                    _DATETIME_LOCAL_FORMAT
                )
                if order.delivery_expected_at is not None
                else None
            )
            header_form = OrderFactsHeaderForm(
                initial={
                    "base_revision": order.revision,
                    "delivery_expected_at": initial_delivery,
                }
            )
            line_formset = OrderFactLineFormSet(
                prefix="lines",
                initial=[
                    {
                        "line_id": item.line_id,
                        "qty_fact": (
                            item.qty_fact
                            if item.qty_fact is not None
                            else item.qty_requested
                        ),
                        "price": item.price,
                    }
                    for item in items
                ],
            )

        form_rows = [
            (form, items_by_id.get(str(form["line_id"].value() or "")))
            for form in line_formset.forms
        ]
        context = {
            **self.admin_site.each_context(request),
            "title": f"Ввод факта и цен — Заявка #{order.pk} (r{order.revision})",
            "opts": self.model._meta,
            "order": order,
            "target_status_label": _target_status_label_for_facts(order.status),
            "header_form": header_form,
            "line_formset": line_formset,
            "form_rows": form_rows,
            "row_errors": row_errors,
            "remaining_errors": remaining_errors,
            "has_view_permission": self.has_view_permission(request),
        }
        return render(
            request,
            "admin/orders/order/set_facts.html",
            context,
        )

    def set_delivery_view(self, request: HttpRequest, order_id: int) -> HttpResponse:
        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])
        if not self.has_workflow_permission(request):
            raise PermissionDenied

        form = OrderDeliveryForm(request.POST)
        if not form.is_valid():
            messages.error(
                request,
                "Некорректная дата доставки или ревизия заявки. Обновите страницу.",
            )
            return self._redirect_after_action(request, order_id)

        delivery_dt = form.cleaned_data["delivery_expected_at"]
        if delivery_dt is not None and timezone.is_naive(delivery_dt):
            delivery_dt = timezone.make_aware(
                delivery_dt,
                timezone.get_current_timezone(),
            )

        actor = _actor_label(request)
        try:
            updated = self.admin_site.order_service.set_delivery_expected_at(
                order_id,
                base_revision=form.cleaned_data["base_revision"],
                delivery_expected_at=delivery_dt,
                source="admin",
            )
        except OrderNotFoundError as exc:
            raise Http404(str(exc)) from exc
        except (OrderRevisionConflictError, OrderInvalidStateError) as exc:
            logger.warning(
                "Admin set_delivery rejected for order #%d by %s: %s",
                order_id,
                actor,
                exc,
            )
            messages.error(request, str(exc))
            return self._redirect_after_action(request, order_id)

        logger.info(
            "Admin set_delivery succeeded for order #%d (r%d) by %s",
            updated.pk,
            updated.revision,
            actor,
        )
        messages.success(
            request,
            f"Дата доставки по заявке #{updated.pk} обновлена (ревизия {updated.revision}).",
        )
        return self._redirect_after_action(request, updated.pk)
    
    def _handle_simple_transition(
        self,
        request: HttpRequest,
        order_id: int,
        *,
        action_name: str,
        success_template: str,
    ) -> HttpResponse:
        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])
        if not self.has_workflow_permission(request):
            raise PermissionDenied

        form = OrderRevisionForm(request.POST)
        if not form.is_valid():
            messages.error(
                request,
                "Отсутствует или некорректна ревизия заявки. Обновите страницу.",
            )
            return self._redirect_after_action(request, order_id)

        base_revision: int = form.cleaned_data["base_revision"]
        actor = _actor_label(request)
        service = self.admin_site.order_service
        try:
            if action_name == "mark_in_progress":
                updated = service.mark_in_progress(
                    order_id,
                    base_revision=base_revision,
                    source="admin",
                )
            elif action_name == "mark_received":
                updated = service.mark_received(
                    order_id,
                    base_revision=base_revision,
                    source="admin",
                )
            elif action_name == "cancel":
                updated = service.cancel_order(
                    order_id,
                    base_revision=base_revision,
                    source="admin",
                )
            else:
                raise ValueError(f"Unsupported transition: {action_name}")
        except OrderNotFoundError as exc:
            raise Http404(str(exc)) from exc
        except (OrderRevisionConflictError, OrderInvalidStateError) as exc:
            logger.warning(
                "Admin %s rejected for order #%d by %s: %s",
                action_name,
                order_id,
                actor,
                exc,
            )
            messages.error(request, str(exc))
            return self._redirect_after_action(request, order_id)

        logger.info(
            "Admin %s succeeded for order #%d (status=%s, r%d) by %s",
            action_name,
            updated.pk,
            updated.status,
            updated.revision,
            actor,
        )
        messages.success(
            request,
            success_template.format(
                order_id=updated.pk,
                revision=updated.revision,
            ),
        )
        return self._redirect_after_action(request, updated.pk)

    def mark_in_progress_view(self, request: HttpRequest, order_id: int) -> HttpResponse:
        return self._handle_simple_transition(
            request,
            order_id,
            action_name="mark_in_progress",
            success_template="Заявка #{order_id} переведена в статус «В работе» (ревизия {revision}).",
        )

    def mark_received_view(self, request: HttpRequest, order_id: int) -> HttpResponse:
        return self._handle_simple_transition(
            request,
            order_id,
            action_name="mark_received",
            success_template="Заявка #{order_id} переведена в статус «Получена» (ревизия {revision}).",
        )

    def cancel_view(self, request: HttpRequest, order_id: int) -> HttpResponse:
        return self._handle_simple_transition(
            request,
            order_id,
            action_name="cancel",
            success_template="Заявка #{order_id} отменена (ревизия {revision}).",
        )