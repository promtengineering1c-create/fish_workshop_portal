"""ORM-модель сервисных API-клиентов и справочник разрешений (scopes)."""

from __future__ import annotations

from django.contrib.postgres.fields import ArrayField
from django.core.validators import RegexValidator
from django.db import models

from core.models import TimeStampedModel

API_CLIENT_USERNAME_REGEX = r"^[a-zA-Z0-9._-]+$"

username_validator = RegexValidator(
    regex=API_CLIENT_USERNAME_REGEX,
    message=(
        "Логин может содержать только латинские буквы, цифры "
        "и символы '.', '_', '-'."
    ),
)


class ApiScope(models.TextChoices):
    """Разрешения (scopes) доступа сервисных клиентов к контурам REST API."""

    EXCHANGE_SYNC = "exchange:sync", "Обмен с 1С"
    LOYALTY_POS = "loyalty:pos", "Кассы лояльности"
    LOYALTY_ADMIN = "loyalty:admin", "Администрирование лояльности"


class ApiClient(TimeStampedModel):
    """Сервисная учётная запись внешней системы (1С, кассовый контур)."""

    username = models.CharField(
        "Логин",
        max_length=64,
        unique=True,
        validators=[username_validator],
    )
    name = models.CharField("Наименование", max_length=255)
    description = models.TextField("Описание", blank=True, default="")
    secret_hash = models.CharField("Хеш секрета", max_length=128)
    scopes = ArrayField(
        base_field=models.CharField(max_length=32, choices=ApiScope.choices),
        default=list,
        blank=True,
        verbose_name="Разрешения (scopes)",
    )
    is_active = models.BooleanField("Активен", default=True)
    last_used_at = models.DateTimeField(
        "Последнее обращение",
        null=True,
        blank=True,
    )

    class Meta:
        ordering = ("username",)
        verbose_name = "API-клиент"
        verbose_name_plural = "API-клиенты"

    def __str__(self) -> str:
        return f"{self.username} ({self.name})"
