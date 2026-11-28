import django.db.models.deletion
import uuid

from django.conf import settings
from django.db import migrations, models

from ._history import ProductionEquivalent


class Migration(ProductionEquivalent):
    production_equivalent = "0011_auto_20260917_2201"
    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("projects", "0017_payment_obligation_allocation"),
    ]

    operations = [
        migrations.CreateModel(
            name="PendingInvoiceImport",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("token", models.UUIDField(db_index=True, default=uuid.uuid4, editable=False, unique=True)),
                ("temporary_document", models.FileField(upload_to="projects/invoices/pending/%Y/%m/%d/")),
                ("original_name", models.CharField(max_length=255)),
                ("detected_mime", models.CharField(max_length=64)),
                ("file_size", models.PositiveBigIntegerField(default=0)),
                ("extracted_data", models.JSONField(blank=True, default=dict)),
                ("status", models.CharField(choices=[("processing", "Procesando"), ("pending_review", "Pendiente de revisión"), ("completed", "Completada"), ("failed", "Fallida"), ("expired", "Caducada")], db_index=True, default="processing", max_length=32)),
                ("error_code", models.CharField(blank=True, max_length=64)),
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                ("expires_at", models.DateTimeField(db_index=True)),
                ("completed_at", models.DateTimeField(blank=True, null=True)),
                ("invoice", models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="source_import", to="projects.invoice")),
                ("owner", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="pending_invoice_imports", to=settings.AUTH_USER_MODEL)),
            ],
            options={
                "verbose_name": "Importación pendiente de factura",
                "verbose_name_plural": "Importaciones pendientes de facturas",
            },
        ),
        migrations.AddIndex(
            model_name="pendinginvoiceimport",
            index=models.Index(fields=["owner", "status", "expires_at"], name="projects_pe_owner_i_527d09_idx"),
        ),
    ]
