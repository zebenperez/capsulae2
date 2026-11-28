from django.db import migrations, models

from ._history import ProductionEquivalent


class Migration(ProductionEquivalent):
    production_equivalent = "0011_auto_20260917_2201"
    dependencies = [("projects", "0019_invoice_supplier")]

    operations = [
        migrations.AlterField(
            model_name="pendinginvoiceimport",
            name="extracted_data",
            field=models.TextField(blank=True, default="{}"),
        ),
    ]
