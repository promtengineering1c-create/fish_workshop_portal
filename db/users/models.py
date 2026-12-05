"""
Кастомная модель User (email как USERNAME_FIELD, хэш пароля, опциональные phone,
max_user_id/tg_id/vk_id, флаг is_verified_b2b по ADR-006, статус подписки,
штамп согласия по 152-ФЗ/ФЗ-38 и JSONField анкеты по ADR-003).
"""

from __future__ import annotations

from typing import Any

from django.contrib.auth.models import (
    AbstractBaseUser,
    BaseUserManager,
    PermissionsMixin,
)
from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower

from core.models import TimeStampedModel


class SubscriptionStatus(models.TextChoices):
    """Статус маркетинговой подписки пользователя (ADR-003)."""

    NONE = "none", "Нет подписки"
    PENDING = "pending", "Ожидает подтверждения"
    ACTIVE = "active", "Активна"
    UNSUBSCRIBED = "unsubscribed", "Отписан"


class UserManager(BaseUserManager):
    """Менеджер пользователей с регистронезависимой нормализацией Email."""

    @classmethod
    def normalize_email(cls, email: str | None) -> str:
        return (email or "").strip().lower()

    def get_by_natural_key(self, username: str | None) -> User:
        return self.get(
            **{self.model.USERNAME_FIELD: self.normalize_email(username)}
        )

    def create_user(
        self,
        email: str,
        password: str | None = None,
        **extra_fields: Any,
    ) -> User:
        normalized_email = self.normalize_email(email)
        if not normalized_email:
            raise ValueError("Email обязателен.")
        extra_fields.setdefault("is_staff", False)
        extra_fields.setdefault("is_superuser", False)
        user = self.model(email=normalized_email, **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_superuser(
        self,
        email: str,
        password: str | None = None,
        **extra_fields: Any,
    ) -> User:
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)
        extra_fields.setdefault("is_active", True)

        if extra_fields.get("is_staff") is not True:
            raise ValueError("Суперпользователь должен иметь is_staff=True.")
        if extra_fields.get("is_superuser") is not True:
            raise ValueError("Суперпользователь должен иметь is_superuser=True.")
        if not password:
            raise ValueError("Пароль обязателен для суперпользователя.")

        return self.create_user(email=email, password=password, **extra_fields)


class User(AbstractBaseUser, PermissionsMixin, TimeStampedModel):
    """Учетная запись пользователя (розница, подписка и B2B-портал)."""

    email = models.EmailField("Email", unique=True)
    is_active = models.BooleanField("Активен", default=True)
    is_staff = models.BooleanField("Доступ в админку", default=False)

    # Верификация Email
    is_email_verified = models.BooleanField("Email подтвержден", default=False)
    email_verified_at = models.DateTimeField(
        "Дата подтверждения Email", null=True, blank=True
    )

    # Подписка и маркетинг (текущее состояние; аудит-лог ConsentLog — Этап 8)
    subscription_status = models.CharField(
        "Статус подписки",
        max_length=16,
        choices=SubscriptionStatus.choices,
        default=SubscriptionStatus.NONE,
        db_index=True,
    )
    consent_given_at = models.DateTimeField(
        "Дата согласия (152-ФЗ / ФЗ-38)", null=True, blank=True
    )
    unsubscribed_at = models.DateTimeField("Дата отписки", null=True, blank=True)
    marketing_profile = models.JSONField(
        "Анкета лояльности", default=dict, blank=True
    )

    # B2B-доступ (ADR-006)
    is_verified_b2b = models.BooleanField(
        "Подтвержденный B2B-клиент", default=False
    )

    # Опциональные контакты и идентификаторы мессенджеров
    phone = models.CharField("Телефон", max_length=32, default="", blank=True)
    max_user_id = models.CharField(
        "ID пользователя MAX", max_length=64, null=True, blank=True
    )
    tg_id = models.CharField(
        "ID пользователя Telegram", max_length=64, null=True, blank=True
    )
    vk_id = models.CharField(
        "ID пользователя ВКонтакте", max_length=64, null=True, blank=True
    )

    objects = UserManager()

    USERNAME_FIELD = "email"
    EMAIL_FIELD = "email"
    REQUIRED_FIELDS: list[str] = []

    class Meta:
        verbose_name = "Пользователь"
        verbose_name_plural = "Пользователи"
        constraints = [
            models.UniqueConstraint(
                Lower("email"),
                name="users_user_email_ci_uniq",
            ),
            models.UniqueConstraint(
                fields=["max_user_id"],
                condition=Q(max_user_id__isnull=False) & ~Q(max_user_id=""),
                name="users_user_max_user_id_uniq",
            ),
            models.UniqueConstraint(
                fields=["tg_id"],
                condition=Q(tg_id__isnull=False) & ~Q(tg_id=""),
                name="users_user_tg_id_uniq",
            ),
            models.UniqueConstraint(
                fields=["vk_id"],
                condition=Q(vk_id__isnull=False) & ~Q(vk_id=""),
                name="users_user_vk_id_uniq",
            ),
        ]

    def _normalize_fields(self, fields: set[str] | None = None) -> None:
        """Нормализует email, телефон и ID мессенджеров ('' -> None)."""
        if fields is None or "email" in fields:
            self.email = UserManager.normalize_email(self.email)
        if fields is None or "phone" in fields:
            self.phone = (self.phone or "").strip()
        for attr in ("max_user_id", "tg_id", "vk_id"):
            if fields is None or attr in fields:
                raw = getattr(self, attr)
                normalized = raw.strip() if isinstance(raw, str) else raw
                setattr(self, attr, normalized or None)

    def clean(self) -> None:
        super().clean()
        self._normalize_fields()

    def save(self, *args: Any, **kwargs: Any) -> None:
        """
        Выполняет нормализацию перед сохранением.
        При переданном update_fields нормализуются только перечисленные поля;
        пустой update_fields сохраняет семантику no-op.
        """
        update_fields = kwargs.get("update_fields")
        if update_fields is not None:
            fields = set(update_fields)
            if fields:
                self._normalize_fields(fields)
            kwargs["update_fields"] = fields
        else:
            self._normalize_fields()
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return self.email