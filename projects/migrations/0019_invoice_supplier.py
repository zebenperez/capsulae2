import django.db.models.deletion

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("projects", "0018_pending_invoice_import")]

    operations = [
        migrations.AddField(
            model_name="invoice",
            name="supplier",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="invoices",
                to="projects.supplier",
                verbose_name="Proveedor",
            ),
        ),
    ]
