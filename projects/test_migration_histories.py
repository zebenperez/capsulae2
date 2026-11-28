import json
from datetime import date
from importlib import import_module
from pkgutil import iter_modules
from unittest import TestCase

from django.db import connections
from django.db.backends.sqlite3.base import DatabaseWrapper
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.loader import MigrationLoader
from django.db.migrations.recorder import MigrationRecorder
from django.utils import timezone

from .migrations import _production


class ProductionLoader(MigrationLoader):
    """Reconstruct the deployed graph using the original, unmodified operations."""

    def load_disk(self):
        super().load_disk()
        for app, name in list(self.disk_migrations):
            if app == "projects" and name[:4] > "0007":
                del self.disk_migrations[app, name]
        for module in iter_modules(_production.__path__):
            migration = import_module(f"{_production.__name__}.{module.name}").Migration
            self.disk_migrations["projects", module.name] = migration(module.name, "projects")


class ProjectMigrationHistoryTests(TestCase):
    latest = ("projects", "0021_reconcile_project_histories")

    def setUp(self):
        # Replay DDL in a private database, independent of other test classes.
        original = connections["default"]
        config = dict(original.settings_dict, ENGINE="django.db.backends.sqlite3", NAME=":memory:", OPTIONS={})
        self.db = DatabaseWrapper(config, alias="default")
        connections["default"] = self.db
        self.addCleanup(connections.__setitem__, "default", original)
        self.addCleanup(self.db.close)

    def migrate(self, name, historical=False):
        executor = MigrationExecutor(self.db)
        if historical:
            executor.loader = ProductionLoader(self.db)
        executor.loader.check_consistent_history(self.db)
        target = ("projects", name)
        executor.migrate([target])
        return executor.loader.project_state([target]).apps

    def seed_documents(self, apps):
        def create(model, **values):
            return apps.get_model("projects", model).objects.create(**values)

        owner = apps.get_model("auth", "User").objects.create(username="history")
        project = create("Project", name="Histórico", approved_budget=100)
        parent = create("BudgetLine", project=project, code="P", approved_budget=100)
        line = create("BudgetLine", project=project, parent=parent, code="S", approved_budget=100)
        supplier = create("Supplier", name="Proveedor", nif="B00000001")
        financier = create("Financier", name="Financiador")
        create("FinancierContribution", project=project, financier=financier, budget_line=line, amount=20)
        invoice = create("Invoice", supplier=supplier, number="H1", issue_date=date(2026, 1, 1),
                         taxable_base=100, taxes=21, total_amount=121, physical_document="facturas/H1.pdf")
        create("InvoiceStatusChange", invoice=invoice, changed_by=owner, original_status="draft", final_status="paid")
        create("InvoiceAllocation", project=project, budget_line=line, invoice=invoice, allocated_amount=110)
        payment = create("PaymentObligation", creditor="Proveedor", amount=20, expected_payment_date=date(2026, 1, 2))
        create("PaymentObligationAllocation", project=project, budget_line=line, payment_obligation=payment,
               allocated_amount=15)
        create("PaymentObligationDocument", payment_obligation=payment, name="Documento", document="pagos/H1.pdf")
        create("CashOutflow", payment_obligation=payment, payment_date=date(2026, 1, 3), amount=10)
        for raw in ('{"número":"á"}', "", "texto antiguo sin JSON"):
            create("PendingInvoiceImport", owner=owner, extracted_data=raw, expires_at=timezone.now(),
                   temporary_document="tmp/H1.pdf", original_name="H1.pdf")

    def snapshot(self):
        # Compare every stored column, including IDs, amounts, text, file paths and FK values.
        result = {}
        with self.db.cursor() as cursor:
            for table in self.db.introspection.table_names(cursor):
                if table.startswith("projects_"):
                    cursor.execute("SELECT * FROM %s ORDER BY id" % self.db.ops.quote_name(table))
                    fields = [item[0] for item in cursor.description]
                    result[table] = [dict(zip(fields, row)) for row in cursor.fetchall()]
        return result

    def assert_reconciled(self):
        executor = MigrationExecutor(self.db)
        executor.loader.check_consistent_history(self.db)
        self.assertEqual(executor.loader.graph.leaf_nodes("projects"), [self.latest])
        self.assertEqual(executor.migration_plan([self.latest]), [])
        if self.db.features.supports_table_check_constraints:
            with self.db.cursor() as cursor:
                checks = self.db.introspection.get_constraints(cursor, "projects_invoice")
            self.assertNotIn("invoice_taxes_gte_0", checks)
            for tax in ("iva", "igic", "irpf"):
                self.assertTrue(checks[f"invoice_{tax}_amount_gte_0"]["check"])

    def assert_upgrade_preserves_rows(self, apps):
        self.seed_documents(apps)
        before = self.snapshot()
        history = MigrationRecorder(self.db).migration_qs.filter(app="projects")
        recorded = dict(history.values_list("name", "applied"))
        self.migrate(self.latest[1])
        self.assertEqual(self.snapshot(), before)
        after = dict(history.values_list("name", "applied"))
        self.assertEqual({name: after[name] for name in recorded}, recorded)
        self.assert_reconciled()
        self.migrate(self.latest[1])
        self.assertEqual(self.snapshot(), before)

    def test_from_production(self):
        self.assert_upgrade_preserves_rows(self.migrate("0011_auto_20260917_2201", historical=True))

    def test_from_development(self):
        self.assert_upgrade_preserves_rows(self.migrate("0020_pending_import_extracted_data_text"))

    def test_from_empty(self):
        self.migrate(self.latest[1])
        self.assert_reconciled()

    def test_from_partial_production_before_budget_and_tax_changes(self):
        apps = self.migrate("0008_auto_20260708_0005", historical=True)
        project = apps.get_model("projects", "Project").objects.create(name="Proyecto")
        lines = apps.get_model("projects", "BudgetLine").objects
        parent = lines.create(project=project, code="P")
        child = lines.create(project=project, parent=parent, code="S")
        invoice = apps.get_model("projects", "Invoice").objects.create(
            number="H2", issue_date=date(2026, 1, 1), taxable_base=100, taxes=21, total_amount=121,
        )
        financier = apps.get_model("projects", "Financier").objects.create(name="Financiador histórico")
        row = apps.get_model("projects", "InvoiceAllocation").objects.create(
            invoice=invoice, project=project, financier=financier, budget_line=parent,
            sub_budget_line=child, allocated_amount=50,
        )
        current = self.migrate(self.latest[1])
        allocation = current.get_model("projects", "InvoiceAllocation").objects.get(pk=row.pk)
        self.assertEqual((allocation.budget_line_id, allocation.allocated_amount), (child.pk, 50))
        self.assertEqual(current.get_model("projects", "Invoice").objects.get(pk=invoice.pk).iva_amount, 21)
        self.assert_reconciled()

    def test_from_development_before_json_to_text(self):
        apps = self.migrate("0019_invoice_supplier")
        user = apps.get_model("auth", "User").objects.create(username="importador")
        payload = {"facturas": ["á", 1, None]}
        pending = apps.get_model("projects", "PendingInvoiceImport").objects.create(
            owner=user, temporary_document="tmp/antigua.pdf", expires_at=timezone.now(), extracted_data=payload,
        )
        current = self.migrate(self.latest[1])
        raw = current.get_model("projects", "PendingInvoiceImport").objects.get(pk=pending.pk).extracted_data
        self.assertEqual(json.loads(raw), payload)
        self.assert_reconciled()
