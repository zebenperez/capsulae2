from django.db import migrations, models
from django.db.migrations.recorder import MigrationRecorder


def reconcile_tax_checks(apps, schema_editor):
    db = schema_editor.connection
    if not db.features.supports_table_check_constraints:
        return
    if not MigrationRecorder(db).migration_qs.filter(app="projects", name="0010_auto_20260916_1710").exists():
        return

    invoice = apps.get_model("projects", "Invoice")
    # The deployed 0010 changed Django's state only. Bring enforcing databases
    # into line without inferring a tax breakdown or updating any invoice.
    def physical_checks():
        with db.cursor() as cursor:
            constraints = db.introspection.get_constraints(cursor, invoice._meta.db_table)
        return {name for name, info in constraints.items() if info["check"]}

    breakdown = {"invoice_iva_amount_gte_0", "invoice_igic_amount_gte_0", "invoice_irpf_amount_gte_0"}
    checks = physical_checks()
    if breakdown - checks:
        invalid = invoice.objects.using(db.alias).filter(
            models.Q(iva_amount__lt=0) | models.Q(igic_amount__lt=0) | models.Q(irpf_amount__lt=0)
        ).order_by("pk").values_list("pk", flat=True).first()
        if invalid is not None:
            raise RuntimeError(
                "La factura %s tiene un desglose de impuestos negativo. Revísala antes de aplicar las restricciones."
                % invalid
            )
    for constraint in invoice._meta.constraints:
        if constraint.name in breakdown and constraint.name not in checks:
            schema_editor.add_constraint(invoice, constraint)
            # A backend that rebuilds the table can install all three at once.
            checks = physical_checks()

    if "invoice_taxes_gte_0" in checks:
        schema_editor.remove_constraint(invoice, models.CheckConstraint(
            name="invoice_taxes_gte_0", check=models.Q(taxes__gte=0),
        ))


class Migration(migrations.Migration):
    dependencies = [("projects", "0020_pending_import_extracted_data_text")]

    # These checks already belong to the state at 0020.
    operations = [migrations.RunPython(reconcile_tax_checks, migrations.RunPython.noop, atomic=False)]
