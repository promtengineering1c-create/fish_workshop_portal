"""
Регистрация сервисных API-клиентов в Django Admin (backoffice, ADR-013):
- чекбоксы для PostgreSQL ArrayField (scopes) вместо строкового ввода;
- создание, редактирование и перевыпуск секрета делегированы в ApiClientService;
- одноразовый секрет рендерится напрямую в TemplateResponse с Cache-Control: no-store
  (без записи в django.contrib.messages / cookie / сессию);
- удаление запрещено (on_delete=PROTECT в ExchangeInboundPacket), используется is_active=False.
"""

from __future__ import annotations

from typing import Any, cast

from django import forms
from django.contrib import admin
from django.contrib.admin.utils import unquote
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpRequest, HttpResponse
from django.template.response import TemplateResponse
from django.urls import URLPattern, path, reverse
from django.views.decorators.http import require_POST

from backoffice.site import WorkshopAdminSite
from core.exceptions import ApiClientNotFoundError
from db.apiclient.models import ApiClient, ApiScope

_GENERATED_SECRET_ATTR = "_generated_api_client_secret"


class ApiClientAdminForm(forms.ModelForm):
    """Форма создания/редактирования ApiClient с выбором scopes через чекбоксы."""

    scopes = forms.MultipleChoiceField(
        label="Разрешения (scopes)",
        choices=ApiScope.choices,
        widget=forms.CheckboxSelectMultiple,
        required=False,
    )

    class Meta:
        model = ApiClient
        fields = ("username", "name", "description", "scopes", "is_active")


class ApiClientAdmin(admin.ModelAdmin):
    form = ApiClientAdminForm
    change_form_template = "admin/apiclient/apiclient/change_form.html"
    secret_template = "admin/apiclient/apiclient/secret_once.html"

    list_display = (
        "username",
        "name",
        "scopes_display",
        "is_active",
        "last_used_at",
        "updated_at",
    )
    list_filter = ("is_active",)
    search_fields = ("username", "name")
    ordering = ("username",)
    actions = None

    @admin.display(description="Разрешения (scopes)")
    def scopes_display(self, obj: ApiClient) -> str:
        return ", ".join(obj.scopes) if obj.scopes else "—"

    def get_fields(
        self,
        request: HttpRequest,
        obj: ApiClient | None = None,
    ) -> tuple[str, ...]:
        if obj is None:
            return ("username", "name", "description", "scopes", "is_active")
        return (
            "username",
            "name",
            "description",
            "scopes",
            "is_active",
            "last_used_at",
            "created_at",
            "updated_at",
        )

    def get_readonly_fields(
        self,
        request: HttpRequest,
        obj: ApiClient | None = None,
    ) -> tuple[str, ...]:
        if obj is None:
            return ()
        return ("username", "last_used_at", "created_at", "updated_at")

    def has_delete_permission(
        self,
        request: HttpRequest,
        obj: Any = None,
    ) -> bool:
        return False

    def get_urls(self) -> list[URLPattern]:
        info = (self.opts.app_label, self.opts.model_name)
        custom_urls = [
            path(
                "<path:object_id>/regenerate-secret/",
                self.admin_site.admin_view(require_POST(self.regenerate_secret_view)),
                name="%s_%s_regenerate_secret" % info,
            ),
        ]
        return custom_urls + super().get_urls()

    def save_model(
        self,
        request: HttpRequest,
        obj: ApiClient,
        form: forms.ModelForm,
        change: bool,
    ) -> None:
        service = cast(WorkshopAdminSite, self.admin_site).api_client_service
        cleaned = form.cleaned_data

        if not change:
            created, raw_secret = service.create_client(
                username=cleaned["username"],
                name=cleaned["name"],
                description=cleaned.get("description", ""),
                scopes=cleaned.get("scopes", ()),
                is_active=cleaned.get("is_active", True),
            )
            # Синхронизируем obj с созданной записью для последующих log_addition() и response_add()
            obj.pk = created.pk
            obj.username = created.username
            obj.name = created.name
            obj.description = created.description
            obj.secret_hash = created.secret_hash
            obj.scopes = created.scopes
            obj.is_active = created.is_active
            obj.created_at = created.created_at
            obj.updated_at = created.updated_at
            obj._state.adding = False
            obj._state.db = created._state.db
            setattr(request, _GENERATED_SECRET_ATTR, raw_secret)
            return

        updated = service.update_client(
            obj.pk,
            name=cleaned["name"],
            description=cleaned.get("description", ""),
            scopes=cleaned.get("scopes", ()),
            is_active=cleaned.get("is_active", True),
        )
        obj.name = updated.name
        obj.description = updated.description
        obj.scopes = updated.scopes
        obj.is_active = updated.is_active
        obj.updated_at = updated.updated_at

    def response_add(
        self,
        request: HttpRequest,
        obj: ApiClient,
        post_url_continue: str | None = None,
    ) -> HttpResponse:
        raw_secret = getattr(request, _GENERATED_SECRET_ATTR, None)
        if raw_secret is not None:
            delattr(request, _GENERATED_SECRET_ATTR)
            return self._render_secret_response(
                request,
                client=obj,
                raw_secret=raw_secret,
                is_new=True,
            )
        return super().response_add(request, obj, post_url_continue=post_url_continue)

    def regenerate_secret_view(
        self,
        request: HttpRequest,
        object_id: str,
    ) -> HttpResponse:
        obj = self.get_object(request, unquote(object_id))
        if obj is None:
            raise Http404("API-клиент не найден.")
        if not self.has_change_permission(request, obj):
            raise PermissionDenied

        service = cast(WorkshopAdminSite, self.admin_site).api_client_service
        try:
            updated, raw_secret = service.regenerate_secret(obj.pk)
        except ApiClientNotFoundError as exc:
            raise Http404(str(exc)) from None

        self.log_change(request, updated, "Перевыпущен секрет API-клиента.")
        return self._render_secret_response(
            request,
            client=updated,
            raw_secret=raw_secret,
            is_new=False,
        )

    def _render_secret_response(
        self,
        request: HttpRequest,
        *,
        client: ApiClient,
        raw_secret: str,
        is_new: bool,
    ) -> HttpResponse:
        site_name = self.admin_site.name
        info = (self.opts.app_label, self.opts.model_name)
        context = {
            **self.admin_site.each_context(request),
            "opts": self.opts,
            "title": (
                "API-клиент создан — сохраните секрет"
                if is_new
                else "Секрет API-клиента перевыпущен"
            ),
            "client": client,
            "raw_secret": raw_secret,
            "is_new": is_new,
            "change_url": reverse(f"{site_name}:%s_%s_change" % info, args=[client.pk]),
            "changelist_url": reverse(f"{site_name}:%s_%s_changelist" % info),
        }
        response = TemplateResponse(request, self.secret_template, context)
        response["Cache-Control"] = "no-store"
        return response
