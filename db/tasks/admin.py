"""Read-only интерфейс Django Admin для диагностики очереди BackgroundTask."""

from __future__ import annotations

from django.contrib import admin
from django.http import HttpRequest

from db.tasks.models import BackgroundTask


@admin.register(BackgroundTask)
class BackgroundTaskAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "task_type",
        "schema_version",
        "status",
        "attempts",
        "max_attempts",
        "next_run_at",
        "locked_until",
        "last_error_class",
        "created_at",
    )
    list_filter = ("status", "task_type", "schema_version", "last_error_class")
    search_fields = ("=id", "task_type", "last_error_class", "last_error")
    ordering = ("-id",)
    list_per_page = 50
    actions = None
    readonly_fields = (
        "id",
        "task_type",
        "schema_version",
        "status",
        "payload",
        "result",
        "attempts",
        "max_attempts",
        "next_run_at",
        "locked_until",
        "started_at",
        "finished_at",
        "last_error_class",
        "last_error",
        "created_at",
        "updated_at",
    )

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(
        self,
        request: HttpRequest,
        obj: BackgroundTask | None = None,
    ) -> bool:
        return False

    def has_delete_permission(
        self,
        request: HttpRequest,
        obj: BackgroundTask | None = None,
    ) -> bool:
        return False