"""Read-only интерфейс Django Admin для диагностики шины обмена 1С <-> Django."""

from __future__ import annotations

from typing import Any

from django.contrib import admin
from django.http import HttpRequest

from db.exchange.models import ExchangeInboundPacket, ExchangeOutboxEvent


class _ReadOnlyExchangeAdmin(admin.ModelAdmin):
    ordering = ("-id",)
    list_per_page = 50
    actions = None

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(
        self,
        request: HttpRequest,
        obj: Any = None,
    ) -> bool:
        return False

    def has_delete_permission(
        self,
        request: HttpRequest,
        obj: Any = None,
    ) -> bool:
        return False


class ExchangeInboundPacketAdmin(_ReadOnlyExchangeAdmin):
    list_display = (
        "id",
        "packet_id",
        "event_type",
        "schema_version",
        "api_client",
        "processed_at",
        "created_at",
    )
    list_select_related = ("api_client",)
    list_filter = ("event_type", "schema_version", "api_client")
    search_fields = (
        "=id",
        "=packet_id",
        "event_type",
        "payload_sha256",
        "api_client__username",
    )
    readonly_fields = (
        "id",
        "packet_id",
        "event_type",
        "schema_version",
        "api_client",
        "payload",
        "payload_sha256",
        "warnings",
        "processed_at",
        "created_at",
        "updated_at",
    )


class ExchangeOutboxEventAdmin(_ReadOnlyExchangeAdmin):
    list_display = (
        "id",
        "event_type",
        "schema_version",
        "status",
        "acked_at",
        "created_at",
    )
    list_filter = ("status", "event_type", "schema_version")
    search_fields = ("=id", "event_type")
    readonly_fields = (
        "id",
        "event_type",
        "schema_version",
        "status",
        "payload",
        "acked_at",
        "created_at",
        "updated_at",
    )