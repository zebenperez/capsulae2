import django.db.models.deletion
import django.utils.timezone
from django.db import migrations, models

from ._history import ProductionEquivalent


class Migration(ProductionEquivalent):
    production_equivalent = "0011_auto_20260917_2201"
    dependencies = [("projects", "0016_payment_treasury")]

    operations = [
        migrations.CreateModel(
            name="PaymentObligationAllocation",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("allocated_amount", models.DecimalField(max_digits=14, decimal_places=2)),
                ("allocation_date", models.DateField(default=django.utils.timezone.localdate)),
                ("notes", models.TextField(blank=True)),
                ("payment_obligation", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="allocations", to="projects.paymentobligation")),
                ("project", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="payment_allocations", to="projects.project")),
                ("activity", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="payment_allocations", to="projects.activity")),
                ("budget_line", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="payment_allocations", to="projects.budgetline")),
            ],
        ),
        migrations.AddConstraint(
            model_name="paymentobligationallocation",
            constraint=models.CheckConstraint(check=models.Q(allocated_amount__gt=0), name="payment_allocation_amount_gt_0"),
        ),
    ]
