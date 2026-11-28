from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("projects", "0019_invoice_supplier")]

    operations = [
        migrations.AlterField(
            model_name="pendinginvoiceimport",
            name="extracted_data",
            field=models.TextField(blank=True, default="{}"),
        ),
    ]
