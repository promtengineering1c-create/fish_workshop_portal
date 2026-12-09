"""
Формы разового запроса прайса, регистрации с паролем и шагами анкеты, входа и запроса/установки нового пароля (с валидацией Honeypot и Captcha).
"""
from __future__ import annotations

from typing import Any

from django import forms
from django.core.exceptions import ValidationError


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

# TBD(depends: stages 7-8): Формы регистрации, входа, 3-шаговой анкеты подписки 
# и сброса пароля будут добавлены при реализации account_service и subscription_service.

