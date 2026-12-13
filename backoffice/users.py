from __future__ import annotations

from typing import Any

from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.contrib.auth.forms import BaseUserCreationForm, UserChangeForm
from django.db import transaction
from django.http import HttpRequest

from backoffice.site import WorkshopAdminSite
from db.users.models import OrderAccessStatus, User


class CustomUserCreationForm(BaseUserCreationForm):
    class Meta(BaseUserCreationForm.Meta):
        model = User
        fields = ("email",)


class CustomUserChangeForm(UserChangeForm):
    class Meta(UserChangeForm.Meta):
        model = User
        fields = "__all__"


class UserAdmin(BaseUserAdmin):
    admin_site: WorkshopAdminSite

    form = CustomUserChangeForm
    add_form = CustomUserCreationForm

    ordering = ("email",)
    list_display = (
        "email",
        "subscription_status",
        "is_verified_b2b",
        "is_staff",
        "is_active",
        "created_at",
    )
    list_filter = (
        "is_email_verified",
        "subscription_status",
        "order_access_status",
        "is_verified_b2b",
        "is_staff",
        "is_superuser",
        "is_active",
    )
    search_fields = ("email", "phone", "max_user_id", "tg_id", "vk_id")
    readonly_fields = (
        "is_email_verified",
        "email_verified_at",
        "subscription_status",
        "order_access_status",
        "consent_given_at",
        "unsubscribed_at",
        "marketing_profile",
        "last_login",
        "created_at",
        "updated_at",
    )

    fieldsets = (
        (None, {"fields": ("email", "password")}),
        (
            "Контакты и мессенджеры",
            {"fields": ("phone", "max_user_id", "tg_id", "vk_id")},
        ),
        (
            "Допуск к заявкам",
            {
                "fields": (
                    "order_access_status",
                    "order_status_changed_at",
                )
            },
        ),
        (
            "Подписка и B2B",
            {
                "fields": (
                    "is_email_verified",
                    "email_verified_at",
                    "subscription_status",
                    "consent_given_at",
                    "unsubscribed_at",
                    "is_verified_b2b",
                    "marketing_profile",
                )
            },
        ),
        (
            "Права доступа",
            {
                "fields": (
                    "is_active",
                    "is_staff",
                    "is_superuser",
                    "groups",
                    "user_permissions",
                )
            },
        ),
        ("Даты", {"fields": ("last_login", "created_at", "updated_at")}),
    )
    add_fieldsets = (
        (
            None,
            {
                "classes": ("wide",),
                "fields": (
                    "email",
                    "password1",
                    "password2",
                    "is_staff",
                    "is_active",
                ),
            },
        ),
    )

    def save_model(
        self,
        request: HttpRequest,
        obj: User,
        form: Any,
        change: bool,
    ) -> None:
        if not change or obj.pk is None:
            super().save_model(request, obj, form, change)
            return

        with transaction.atomic():
            previous_status = (
                User.objects.select_for_update()
                .filter(pk=obj.pk)
                .values_list("order_access_status", flat=True)
                .first()
            )
            new_status = OrderAccessStatus(obj.order_access_status)
            if previous_status is None or previous_status == new_status:
                super().save_model(request, obj, form, change)
                return

            changed_data = (
                getattr(form, "changed_data", ()) if form is not None else ()
            )
            manual_changed_at = "order_status_changed_at" in changed_data    

            obj.order_access_status = previous_status
            super().save_model(request, obj, form, change)
            if manual_changed_at:
                self.admin_site.account_service.set_order_access_status(
                    obj.pk,
                    new_status,
                    source="admin",
                    changed_at=obj.order_status_changed_at,
                )
            else:
                self.admin_site.account_service.set_order_access_status(
                    obj.pk,
                    new_status,
                    source="admin",
                )
            obj.refresh_from_db(
                fields=["order_access_status", "order_status_changed_at", "updated_at"]
            )
            obj.order_access_status = new_status