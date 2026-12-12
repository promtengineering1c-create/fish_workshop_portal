from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.contrib.auth.forms import BaseUserCreationForm, UserChangeForm

from db.users.models import User


class CustomUserCreationForm(BaseUserCreationForm):
    class Meta(BaseUserCreationForm.Meta):
        model = User
        fields = ("email",)


class CustomUserChangeForm(UserChangeForm):
    class Meta(UserChangeForm.Meta):
        model = User
        fields = "__all__"


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    form = CustomUserChangeForm
    add_form = CustomUserCreationForm

    ordering = ("email",)
    list_display = (
        "email",
        "is_email_verified",
        "subscription_status",
        "is_verified_b2b",
        "is_staff",
        "is_active",
        "created_at",
    )
    list_filter = (
        "is_email_verified",
        "subscription_status",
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