"""
Плоская модель каталога Product (актуальный слепок прайса с полной перезаписью).
"""

from __future__ import annotations

from django.db import models
from django.db.models import Q

from core.models import TimeStampedModel


class Product(TimeStampedModel):
    """Строка актуального прайс-листа."""

    price_date = models.DateField("Дата прайса", db_index=True)
    category = models.CharField(
        "Категория", max_length=128, blank=True, default="", db_index=True
    )
    sku = models.CharField("Артикул", max_length=64, db_index=True)
    name = models.CharField("Наименование", max_length=255)
    unit = models.CharField("Ед. изм.", max_length=32)
    price = models.DecimalField("Цена", max_digits=12, decimal_places=2)
    sort_order = models.PositiveIntegerField("Порядок", default=0)

    class Meta:
        verbose_name = "Позиция прайса"
        verbose_name_plural = "Позиции прайса"
        ordering = ("sort_order", "id")
        permissions = [
            ("import_product", "Can import catalog snapshot from .xlsx"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(price__gte=0),
                name="catalog_product_price_gte_0",
            ),
            models.UniqueConstraint(
                fields=["category", "sku"],
                name="catalog_product_category_sku_uniq",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.sku} — {self.name}"

