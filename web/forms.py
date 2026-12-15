"""
Формы разового запроса прайса, регистрации с паролем и шагами анкеты, входа и запроса/установки нового пароля (с валидацией Honeypot и Captcha).
"""
from __future__ import annotations

from decimal import Decimal
from typing import Any

from django import forms
from django.core.exceptions import ValidationError

from core.exceptions import InvalidPhoneError
from core.phones import normalize_ru_phone
from core.security import DEFAULT_OTP_DIGITS


class HoneypotMixin:
    """
    Примесь защиты веб-форм от спам-ботов через CSS-скрытое текстовое поле (ADR-007).
    Слой view проверяет form.is_honeypot_triggered и логирует событие вместе с IP клиента.
    """

    honeypot_field_name: str = "website"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._honeypot_triggered: bool = False
        self.fields[self.honeypot_field_name] = forms.CharField(
            required=False,
            label="",
            widget=forms.TextInput(
                attrs={
                    "autocomplete": "new-password",
                    "tabindex": "-1",
                    "aria-hidden": "true",
                    "class": "hp-field",
                }
            ),
        )

    @property
    def is_honeypot_triggered(self) -> bool:
        return self._honeypot_triggered

    def clean_website(self) -> str:
        value = self.cleaned_data.get(self.honeypot_field_name, "")
        if value:
            self._honeypot_triggered = True
            raise ValidationError(
                "Обнаружена подозрительная активность.",
                code="honeypot",
            )
        return value


class EmailPriceForm(HoneypotMixin, forms.Form):
    email = forms.EmailField(
        label="Ваш Email",
        widget=forms.EmailInput(
            attrs={
                "placeholder": "example@domain.com",
                "required": True,
            }
        ),
    )

class RegisterForm(HoneypotMixin, forms.Form):
    email = forms.EmailField(
        label="Email",
        widget=forms.EmailInput(
            attrs={
                "placeholder": "example@domain.com",
                "autocomplete": "email",
                "required": True,
            }
        ),
    )
    password1 = forms.CharField(
        label="Пароль",
        strip=False,
        widget=forms.PasswordInput(
            attrs={
                "autocomplete": "new-password",
                "required": True,
            }
        ),
    )
    password2 = forms.CharField(
        label="Подтвердите пароль",
        strip=False,
        widget=forms.PasswordInput(
            attrs={
                "placeholder": "Подтвердите пароль",
                "autocomplete": "new-password",
                "required": True,
            }
        ),
    )
    phone = forms.CharField(
        label="Телефон (для допуска к заявкам)",
        required=False,
        max_length=32,
        widget=forms.TextInput(
            attrs={
                "type": "tel",
                "placeholder": "+7 (999) 123-45-67",
                "autocomplete": "tel",
            }
        ),
    )
    request_order_access = forms.BooleanField(
        label="Запросить допуск к оформлению заявок",
        required=False,
    )

    def clean(self) -> dict[str, Any]:
        cleaned = super().clean() or {}
        password1 = cleaned.get("password1")
        password2 = cleaned.get("password2")
        if password1 and password2 and password1 != password2:
            self.add_error("password2", "Пароли не совпадают.")

        request_access = bool(cleaned.get("request_order_access"))
        raw_phone = (cleaned.get("phone") or "").strip()
        if request_access and not raw_phone:
            self.add_error(
                "phone",
                "Для запроса допуска к заявкам необходимо указать номер телефона.",
            )
        elif raw_phone:
            try:
                cleaned["phone"] = normalize_ru_phone(raw_phone)
            except InvalidPhoneError as exc:
                self.add_error("phone", str(exc))
        else:
            cleaned["phone"] = ""

        return cleaned


class LoginForm(HoneypotMixin, forms.Form):
    email = forms.EmailField(
        label="Email",
        widget=forms.EmailInput(
            attrs={
                "placeholder": "example@domain.com",
                "autocomplete": "email",
                "required": True,
            }
        ),
    )
    password = forms.CharField(
        label="Пароль",
        strip=False,
        widget=forms.PasswordInput(
            attrs={
                "autocomplete": "current-password",
                "required": True,
            }
        ),
    )


class VerifyEmailOtpForm(forms.Form):
    code = forms.CharField(
        label="Код подтверждения из письма",
        max_length=16,
        widget=forms.TextInput(
            attrs={
                "inputmode": "numeric",
                "autocomplete": "one-time-code",
                "placeholder": "0" * DEFAULT_OTP_DIGITS,
                "required": True,
            }
        ),
    )

    def clean_code(self) -> str:
        raw = (self.cleaned_data.get("code") or "").strip()
        if len(raw) != DEFAULT_OTP_DIGITS or not raw.isdigit():
            raise ValidationError(
                f"Введите {DEFAULT_OTP_DIGITS}-значный цифровой код из письма.",
                code="invalid_otp_format",
            )
        return raw


class PasswordResetRequestForm(HoneypotMixin, forms.Form):
    email = forms.EmailField(
        label="Email",
        widget=forms.EmailInput(
            attrs={
                "placeholder": "example@domain.com",
                "autocomplete": "email",
                "required": True,
            }
        ),
    )


class PasswordResetConfirmForm(forms.Form):
    new_password1 = forms.CharField(
        label="Новый пароль",
        strip=False,
        widget=forms.PasswordInput(
            attrs={
                "autocomplete": "new-password",
                "required": True,
            }
        ),
    )
    new_password2 = forms.CharField(
        label="Повторите новый пароль",
        strip=False,
        widget=forms.PasswordInput(
            attrs={
                "autocomplete": "new-password",
                "required": True,
            }
        ),
    )

    def clean(self) -> dict[str, Any]:
        cleaned = super().clean() or {}
        p1 = cleaned.get("new_password1")
        p2 = cleaned.get("new_password2")
        if p1 and p2 and p1 != p2:
            self.add_error("new_password2", "Пароли не совпадают.")
        return cleaned


class OrderAccessRequestForm(forms.Form):
    phone = forms.CharField(
        label="Телефон (для допуска к заявкам)",
        required=False,
        max_length=32,
        widget=forms.TextInput(
            attrs={
                "type": "tel",
                "placeholder": "+7 (999) 123-45-67",
                "autocomplete": "tel",
            }
        ),
    )
    request_order_access = forms.BooleanField(
        label="Запросить допуск к оформлению заявок",
        required=False,
    )

    def clean(self) -> dict[str, Any]:
        cleaned = super().clean() or {}
        request_access = bool(cleaned.get("request_order_access"))
        raw_phone = (cleaned.get("phone") or "").strip()
        if request_access and not raw_phone:
            self.add_error(
                "phone",
                "Для запроса допуска к заявкам необходимо указать номер телефона.",
            )
        elif raw_phone:
            try:
                cleaned["phone"] = normalize_ru_phone(raw_phone)
            except InvalidPhoneError as exc:
                self.add_error("phone", str(exc))
        else:
            cleaned["phone"] = ""
        return cleaned


class OrderAddItemForm(forms.Form):
    """Добавление позиции из витрины в выбранный или новый черновик (Этап 8.1)."""

    category = forms.CharField(
        required=False,
        max_length=128,
        widget=forms.HiddenInput(),
    )
    sku = forms.CharField(
        max_length=64,
        widget=forms.HiddenInput(),
    )
    qty_requested = forms.DecimalField(
        label="Кол-во",
        initial=Decimal("1"),
        min_value=Decimal("0.001"),
        max_digits=12,
        decimal_places=3,
        widget=forms.NumberInput(
            attrs={
                "step": "0.001",
                "min": "0.001",
                "inputmode": "decimal",
                "class": "order-qty-input",
            }
        ),
    )
    order_id = forms.IntegerField(
        required=False,
        min_value=1,
        widget=forms.HiddenInput(),
    )
    next = forms.CharField(
        required=False,
        max_length=512,
        widget=forms.HiddenInput(),
    )


class OrderSelectDraftForm(forms.Form):
    """Переключение активного черновика на витрине (пустое значение = создать новый)."""

    draft_id = forms.IntegerField(required=False, min_value=1)
    next = forms.CharField(required=False, max_length=512, widget=forms.HiddenInput())


class OrderUpdateItemQtyForm(forms.Form):
    """Изменение количества в строке черновика с контролем ревизии."""

    revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput())
    qty_requested = forms.DecimalField(
        label="Количество",
        min_value=Decimal("0.001"),
        max_digits=12,
        decimal_places=3,
        widget=forms.NumberInput(
            attrs={
                "step": "0.001",
                "min": "0.001",
                "inputmode": "decimal",
                "class": "order-qty-input",
            }
        ),
    )


class OrderRevisionActionForm(forms.Form):
    """Подтверждение ревизии для POST-действий над заявкой/строкой."""

    revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput())

# TBD(depends: stage 10): Формы 3-шаговой анкеты подписки будут добавлены при реализации subscription_service.

