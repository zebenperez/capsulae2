from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier

from bs4 import BeautifulSoup
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db import close_old_connections, connection, connections, transaction
from django.db.models.deletion import ProtectedError
from django.test import Client, TestCase, TransactionTestCase, skipUnlessDBFeature
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from .models import BudgetLine, Invoice, InvoiceAllocation, PaymentObligation, PaymentObligationAllocation, Project
from .services.budget import BudgetExecution, allocation_amount, allocation_percentage_bounds, project_budgets


def invoice_for(amount, number="INV"):
    return Invoice.objects.create(number=number, provider_tax_id="B100", issue_date=timezone.localdate(),
                                  taxable_base=Decimal(amount), concept="Gasto de prueba")


class BudgetExecutionTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="budget-manager", is_superuser=True)
        self.client.force_login(self.user)
        self.project = Project.objects.create(name="Cooperación", manager=self.user, status="active", approved_budget=1000)
        self.line = BudgetLine.objects.create(project=self.project, code="A", name="Materiales", approved_budget=1000)
        self.invoice = invoice_for("3000")
        self.payment = PaymentObligation.objects.create(creditor="Proveedor", concept="Compra", amount=3000,
                                                       expected_payment_date=timezone.localdate())
        self.params = {"project": self.project.pk, "budget_line": self.line.pk, "invoice_id": self.invoice.pk}

    def allocate(self, amount, line=None):
        return InvoiceAllocation.objects.create(invoice=self.invoice, project=self.project, budget_line=line or self.line,
                                               allocated_amount=Decimal(amount))

    def payment_allocation(self, amount, line=None):
        return PaymentObligationAllocation.objects.create(payment_obligation=self.payment, project=self.project,
                                                         budget_line=line or self.line, allocated_amount=Decimal(amount))

    def test_amount_matrix_for_both_sources(self):
        cases = [(1000, 900, 50, 50, 0, 0), (1000, 900, 100, 0, 0, 0),
                 (1000, 900, 250, -150, 150, 15), (1000, 1150, 200, -350, 350, 35),
                 (1000, 1000, 100, -100, 100, 10), (0, 0, 80, -80, 80, None), (0, 80, 20, -100, 100, None)]
        for budget, spent, amount, balance, deficit, percent in cases:
            for payment in (False, True):
                with self.subTest(budget=budget, spent=spent, amount=amount, payment=payment):
                    self.invoice.allocations.all().delete()
                    self.payment.allocations.all().delete()
                    self.line.approved_budget = Decimal(budget)
                    self.line.save()
                    if spent:
                        self.allocate(spent)
                    if payment:
                        self.payment_allocation(amount)
                        self.assertEqual(self.payment.allocations.latest("pk").allocated_amount, amount)
                    else:
                        self.allocate(amount)
                        self.assertEqual(self.invoice.allocations.latest("pk").allocated_amount, amount)
                    result = self.line.budget_execution
                    self.assertEqual((result.spent, result.balance, result.deficit, result.deficit_percentage),
                                     (spent + amount, balance, deficit, percent))
                    self.assertEqual(result.has_deficit, deficit > 0)
                    self.assertEqual(result.execution_percentage, Decimal(spent + amount) * 100 / budget if budget else None)
        empty = BudgetExecution(Decimal(0), Decimal(0))
        self.assertEqual((empty.balance, empty.deficit, empty.execution_percentage, empty.deficit_percentage), (0, 0, None, None))

    def test_wizard_default_amount_previews_and_saves_without_editing(self):
        invoice = invoice_for("111.00", "DEFAULT")
        self.payment_allocation("2888.95")
        cases = (
            (invoice, "invoice-allocation-wizard", {"invoice_id": invoice.pk},
             "invoice-allocation-save", self.client.get, {"invoice_id": invoice.pk}, "111.00"),
            (self.payment, "payment-allocation-wizard", {"obj_id": self.payment.pk},
             "payment-allocation-save", self.client.post, {"payment_obligation_id": self.payment.pk}, "111.05"),
        )
        for document, wizard, query, endpoint, submit, document_id, expected in cases:
            with self.subTest(wizard=wizard):
                response = self.client.get(reverse(wizard), query)
                self.assertEqual(response.status_code, 200)
                field = BeautifulSoup(response.content, "html.parser").select_one('input[name="allocated_amount"]')
                self.assertEqual(field["value"], expected)
                self.assertEqual(field["max"], expected)
                data = dict(document_id, project=self.project.pk, budget_line=self.line.pk, allocated_amount=field["value"])
                self.assertEqual(self.client.get(reverse("allocation-preview"), data).status_code, 200)
                self.assertEqual(submit(reverse(endpoint), data).status_code, 200)
                self.assertEqual(document.allocations.latest("pk").allocated_amount, Decimal(expected))

    def test_preview_save_list_and_dashboard(self):
        self.payment_allocation(900)
        params = dict(self.params, allocated_amount="250.00")
        wizard = self.client.get(reverse("invoice-allocation-wizard"), {"invoice_id": self.invoice.pk})
        self.assertContains(wizard, "Saldo actual")
        self.assertContains(wizard, "100,00 €")
        self.assertNotContains(wizard, "Máximo disponible")
        forecast = self.client.get(reverse("allocation-preview"), params)
        for label in ("-150,00 €", "115 %", "150,00 €", "15 %", "Proyecto · Cooperación"):
            self.assertContains(forecast, label)
        self.assertFalse(self.invoice.allocations.exists())
        self.assertEqual(self.client.get(reverse("invoice-allocation-save"), params).status_code, 200)
        self.assertEqual(self.invoice.allocations.get().allocated_amount, 250)
        listing = self.client.get(reverse("project-budget-lines"), {"obj_id": self.project.pk})
        for label in ("-150,00 €", "115 %", "15 %", "Déficit global del proyecto"):
            self.assertContains(listing, label)
        dashboard = self.client.get(reverse("projects"))
        self.assertContains(dashboard, "115 %")
        self.assertContains(dashboard, "-150,00")
        self.assertEqual(dashboard.context["execution_angle"], 360)

    def test_hierarchy_and_unallocated_project_budget(self):
        self.project.approved_budget = Decimal(2000)
        self.project.save()
        # Legacy direct charges remain in the parent after it has children.
        self.allocate(50)
        first = BudgetLine.objects.create(project=self.project, parent=self.line, code="B", approved_budget=300)
        second = BudgetLine.objects.create(project=self.project, parent=self.line, code="C", approved_budget=400)
        self.allocate(450, first)
        self.payment_allocation(100, second)
        with self.assertNumQueries(2):
            report = project_budgets([self.project])[self.project.pk]
            parent = report.children[None][0]
            self.assertEqual(parent.execution.balance, 400)
            self.assertEqual(parent.deficit_leaf_count, 1)
            self.assertEqual(first.full_code, "A.B")
        self.assertEqual((report.execution.balance, report.deficit_count, report.leaf_deficit, report.deficit_share),
                         (1400, 1, 150, 50))
        self.payment_allocation(500, first)
        report = project_budgets([self.project])[self.project.pk]
        self.assertEqual(report.children[None][0].execution.deficit, 100)
        self.assertEqual(report.leaf_deficit, 650)
        self.assertEqual(report.execution.deficit, 0)
        forecast = self.client.get(reverse("allocation-preview"), dict(self.params, budget_line=first.pk, allocated_amount="10"))
        self.assertContains(forecast, "A · Materiales")
        self.assertNotContains(forecast, "Proyecto · Cooperación")

    def test_edits_and_deletion_recalculate_and_check_document(self):
        self.allocate(900)
        allocation = self.payment_allocation(250)
        manage = reverse("payment-allocation-manage")
        params = dict(allocation_id=allocation.pk, budget_line=self.line.pk)
        for amount, balance in ((350, -250), (150, -50)):
            preview = self.client.get(reverse("allocation-preview"), dict(params, payment_obligation_id=self.payment.pk,
                                      project=self.project.pk, allocated_amount=amount))
            self.assertEqual(preview.context["result"].balance, balance)
            self.assertEqual(self.client.post(manage, dict(params, allocated_amount=amount)).status_code, 200)
            self.assertEqual(self.line.available_balance, balance)
        self.assertEqual(self.client.post(manage, dict(params, allocated_amount=3001)).status_code, 400)
        self.assertEqual(self.client.post(manage, dict(params, action="delete")).status_code, 200)
        self.assertEqual(self.line.available_balance, 100)

    def test_invoice_edit_move_and_delete(self):
        original = self.allocate(1150)
        line = BudgetLine.objects.create(project=self.project, code="B", approved_budget=0)
        params = dict(self.params, allocation_id=original.pk, budget_line=line.pk, allocated_amount="1250")
        preview = self.client.get(reverse("allocation-preview"), params)
        self.assertEqual(preview.context["result"].deficit, 1250)
        self.assertEqual(preview.context["warnings"][-1][1].deficit, 250)
        self.assertContains(preview, "Sin presupuesto asignado")
        self.assertEqual(self.client.post(reverse("invoice-allocation-manage"), params).status_code, 200)
        self.assertEqual(line.available_balance, -1250)
        self.assertEqual(self.line.available_balance, 1000)
        self.assertEqual(self.client.post(reverse("invoice-allocation-manage"), dict(params, action="delete")).status_code, 200)
        self.assertEqual(self.project.executed_budget, 0)

    def test_subdivision_preserves_deficit_and_explicit_budget_change(self):
        invoice_row = self.allocate(1000)
        payment_row = self.payment_allocation(300)
        response = self.client.get(reverse("project-sub-budget-line-form"), {"parent_id": self.line.pk})
        self.assertEqual(response.status_code, 200)
        child = self.line.child_lines.get()
        for row in (invoice_row, payment_row):
            row.refresh_from_db()
            self.assertEqual(row.budget_line_id, child.pk)
        self.assertEqual((child.approved_budget, child.available_balance, self.line.available_balance), (1000, -300, -300))
        self.assertEqual(self.project.executed_budget, 1300)
        self.assertEqual(self.client.get(reverse("project-budget-autosave"), {
            "model_name": "projects.budgetline", "field": "approved_budget", "obj_id": child.pk, "value": "900",
        }).status_code, 200)
        child.refresh_from_db()
        self.assertEqual((child.available_balance, self.line.available_balance), (-400, -300))
        with self.assertRaises(ProtectedError):
            self.line.delete()

    def test_document_limits_precision_and_percentage(self):
        self.allocate(2800)
        self.payment_allocation(2800)
        for payment in (False, True):
            params = self.params.copy()
            save = self.client.get
            url = reverse("invoice-allocation-save")
            if payment:
                params.pop("invoice_id")
                params["payment_obligation_id"] = self.payment.pk
                save = self.client.post
                url = reverse("payment-allocation-save")
            for value in ("0", "-2", "201", "NaN"):
                self.assertEqual(save(url, dict(params, allocated_amount=value)).status_code, 400)
            pct = dict(params, allocation_mode="percentage", allocated_percentage="10")
            self.assertEqual(self.client.get(reverse("allocation-preview"), pct).status_code, 400)
            self.assertEqual(save(url, pct).status_code, 400)
            self.assertEqual(save(url, dict(pct, allocated_percentage="5")).status_code, 200)
        self.assertEqual(self.line.available_balance, -4900)
        self.assertEqual(allocation_amount("percentage", "50", Decimal("0.05"), Decimal(".03")), Decimal(".03"))
        self.assertEqual(allocation_percentage_bounds(Decimal("0.05"), Decimal("0.02")), (Decimal("10"), Decimal("49.99")))
        with self.assertRaises(ValidationError):
            allocation_amount("percentage", "50", Decimal(".05"), Decimal(".02"))

    def test_link_preserves_trace_and_repeated_saves_do_not_duplicate(self):
        historic = self.payment_allocation(250)
        self.payment.invoice = self.invoice
        self.payment.save()
        self.payment.save()
        row = self.invoice.allocations.get()
        self.assertEqual((row.budget_line_id, row.allocation_date, row.allocated_amount),
                         (historic.budget_line_id, historic.allocation_date, historic.allocated_amount))
        self.assertEqual((self.project.executed_budget, self.line.executed_amount, self.invoice.pending_amount), (250, 250, 2750))
        self.assertEqual(self.payment.allocations.get().pk, historic.pk)
        response = self.client.post(reverse("payment-allocation-manage"), {"allocation_id": historic.pk, "action": "delete"})
        self.assertEqual(response.status_code, 400)
        self.payment.invoice = None
        with self.assertRaises(ValidationError):
            self.payment.save()
        self.assertEqual(self.project.executed_budget, 250)

    def test_link_to_already_allocated_invoice(self):
        self.payment_allocation(250)
        row = self.allocate(240)
        self.payment.invoice = self.invoice
        with self.assertRaises(ValidationError):
            self.payment.save()
        self.assertEqual(self.project.executed_budget, 490)
        row.allocated_amount = Decimal(250)
        row.save()
        self.payment.save()
        self.assertEqual(self.invoice.allocations.count(), 1)
        self.assertEqual(self.project.executed_budget, 250)

    def test_dashboard_spending_query_count_is_independent_of_projects(self):
        from .views import get_projects_dashboard_context

        def query_count():
            with CaptureQueriesContext(connection) as queries:
                get_projects_dashboard_context(self.user)
            return len(queries)

        self.payment_allocation(25)
        before = query_count()
        for index in range(3):
            project = Project.objects.create(name="Seguimiento " + str(index), manager=self.user)
            line = BudgetLine.objects.create(project=project, code="A")
            InvoiceAllocation.objects.create(project=project, budget_line=line, invoice=self.invoice,
                                             allocated_amount=Decimal("10"))
            PaymentObligation.objects.create(creditor="Test", concept="Otra", amount=50,
                                             expected_payment_date=timezone.localdate())
        self.assertEqual(query_count(), before)

    def test_zero_budget_project_and_admin_lists(self):
        self.project.approved_budget = Decimal(0)
        self.project.save()
        self.line.approved_budget = Decimal(0)
        self.line.save()
        self.payment_allocation(80)
        dashboard = self.client.get(reverse("projects"))
        self.assertIsNone(dashboard.context["execution_percentage"])
        self.assertEqual(dashboard.context["execution"].deficit, 80)
        self.user.is_staff = True
        self.user.save()
        for model in ("project", "budgetline"):
            listing = self.client.get(reverse("admin:projects_" + model + "_changelist"))
            self.assertEqual(listing.status_code, 200)
            self.assertContains(listing, "80")

    def test_protected_origin_and_invoice_document_limits(self):
        self.payment_allocation(100)
        self.payment.invoice = self.invoice
        self.payment.save()
        self.invoice.taxable_base = Decimal(99)
        with self.assertRaises(ValidationError):
            self.invoice.save()
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.total_amount, 3000)
        self.invoice.allocations.all().delete()
        with self.assertRaises(ProtectedError), transaction.atomic():
            self.invoice.delete()
        self.assertEqual(self.project.executed_budget, 0)
        self.assertEqual(self.payment.allocations.count(), 1)

    def test_project_scope(self):
        other = Project.objects.create(name="Ajeno")
        line = BudgetLine.objects.create(project=other, code="X")
        for project in (other.pk, self.project.pk):
            params = dict(self.params, project=project, budget_line=line.pk, allocated_amount="10")
            self.assertNotEqual(self.client.get(reverse("allocation-preview"), params).status_code, 200)
            self.assertEqual(self.client.get(reverse("invoice-allocation-save"), params).status_code, 400)
            self.assertEqual(self.client.post(reverse("payment-allocation-save"), dict(params, payment_obligation_id=self.payment.pk)).status_code, 400)
        self.client.logout()
        self.assertEqual(self.client.get(reverse("invoice-allocation-wizard"), self.params).status_code, 302)
        self.assertEqual(self.project.executed_budget, 0)


@skipUnlessDBFeature("has_select_for_update")
class ConcurrentAllocationTests(TransactionTestCase):
    def test_competing_allocations_for_same_document(self):
        user = User.objects.create_user(username="concurrent", is_superuser=True)
        project = Project.objects.create(name="Concurrencia", manager=user)
        lines = [BudgetLine.objects.create(project=project, code=str(i)) for i in range(2)]
        invoice = invoice_for("100")
        payment = PaymentObligation.objects.create(creditor="AC", concept="Simultánea", amount=100, expected_payment_date=timezone.localdate())
        for is_payment in (False, True):
            barrier = Barrier(2)
            def submit(index):
                close_old_connections()
                try:
                    client = Client()
                    client.force_login(user)
                    params = {"project": project.pk, "budget_line": lines[index].pk, "allocated_amount": "80"}
                    barrier.wait(timeout=10)
                    if is_payment:
                        return client.post(reverse("payment-allocation-save"), dict(params, payment_obligation_id=payment.pk)).status_code
                    return client.get(reverse("invoice-allocation-save"), dict(params, invoice_id=invoice.pk)).status_code
                finally:
                    connections.close_all()
            with ThreadPoolExecutor(2) as pool:
                self.assertEqual(sorted(pool.map(submit, range(2))), [200, 400])
            self.assertEqual((payment if is_payment else invoice).allocated_amount, 80)
