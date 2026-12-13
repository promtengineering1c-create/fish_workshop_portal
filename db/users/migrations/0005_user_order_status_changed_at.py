# Generated manually for additive Expand/Contract field addition.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("users", "0004_useractiontoken_issued_at"),
    ]

    operations = [
        migrations.AddField(
            model_name="user",
            name="order_status_changed_at",
            field=models.DateTimeField(
                blank=True,
                null=True,
                verbose_name="Дата изменения статуса допуска",
            ),
        ),
    ]