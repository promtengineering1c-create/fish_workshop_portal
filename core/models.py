"""
Абстрактные базовые модели Django с автоматическими штампами времени created_at и updated_at.
"""

from __future__ import annotations

from typing import Any

from django.db import models


class TimeStampedModel(models.Model):
    """Абстрактная модель с временными метками создания и обновления записи."""

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True

    def save(self, *args: Any, **kwargs: Any) -> None:
        update_fields = kwargs.get("update_fields")
        if update_fields is not None:
            fields = set(update_fields)
            if fields:
                fields.add("updated_at")
            kwargs["update_fields"] = fields
        super().save(*args, **kwargs)
