from __future__ import annotations

import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):
    initial = True

    dependencies = []

    operations = [
        migrations.CreateModel(
            name="BackgroundTask",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("task_type", models.CharField(max_length=64)),
                ("schema_version", models.PositiveSmallIntegerField(default=1)),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("PENDING", "Ожидает"),
                            ("PROCESSING", "В обработке"),
                            ("DONE", "Выполнена"),
                            ("FAILED", "Ошибка"),
                        ],
                        default="PENDING",
                        max_length=16,
                    ),
                ),
                ("payload", models.JSONField(default=dict)),
                ("result", models.JSONField(blank=True, null=True)),
                ("attempts", models.PositiveSmallIntegerField(default=0)),
                ("max_attempts", models.PositiveSmallIntegerField(default=5)),
                (
                    "next_run_at",
                    models.DateTimeField(default=django.utils.timezone.now),
                ),
                ("locked_until", models.DateTimeField(blank=True, null=True)),
                ("started_at", models.DateTimeField(blank=True, null=True)),
                ("finished_at", models.DateTimeField(blank=True, null=True)),
                (
                    "last_error_class",
                    models.CharField(blank=True, default="", max_length=64),
                ),
                ("last_error", models.TextField(blank=True, default="")),
            ],
            options={
                "verbose_name": "Фоновая задача",
                "verbose_name_plural": "Фоновые задачи",
                "indexes": [
                    models.Index(
                        condition=models.Q(("status", "PENDING")),
                        fields=["next_run_at", "id"],
                        name="idx_bgtask_pending_poll",
                    ),
                    models.Index(
                        condition=models.Q(("status", "PROCESSING")),
                        fields=["locked_until", "id"],
                        name="idx_bgtask_lease_reap",
                    ),
                ],
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(("attempts__lte", models.F("max_attempts"))),
                        name="chk_bgtask_attempts_lte_max",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("max_attempts__gte", 1)),
                        name="chk_bgtask_max_attempts_gte_1",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("schema_version__gte", 1)),
                        name="chk_bgtask_schema_ver_gte_1",
                    ),
                ],
            },
        ),
    ]