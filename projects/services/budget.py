"""Live budget execution. Only terminal lines contribute to counts of individual deficits."""
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP

from django import forms
from django.core.exceptions import ValidationError
from django.db.models import Sum

ZERO = Decimal("0.00")
CENT = Decimal("0.01")


def percentage(amount, budget):
    if budget > 0:
        return amount * 100 / budget
    return None


@dataclass(frozen=True)
class BudgetExecution:
    budget: Decimal
    spent: Decimal

    @property
    def balance(self):
        return self.budget - self.spent

    @property
    def deficit(self):
        return max(ZERO, -self.balance)

    @property
    def has_deficit(self):
        return self.balance < 0

    @property
    def execution_percentage(self):
        return percentage(self.spent, self.budget)

    @property
    def deficit_percentage(self):
        return percentage(self.deficit, self.budget)

    @property
    def bar_percentage(self):
        return min(Decimal(100), max(ZERO, self.execution_percentage or ZERO))

    def after(self, amount):
        return BudgetExecution(self.budget, self.spent + amount)


def allocation_amount(mode, value, total, pending):
    if mode not in ("amount", "percentage"):
        raise ValidationError("Modo de imputación no válido.")
    is_percentage = mode == "percentage"
    field = forms.DecimalField(max_digits=14, decimal_places=2, min_value=CENT,
                               max_value=100 if is_percentage else None)
    number = field.clean(str(value or "").replace(",", "."))
    amount = (total * number / 100).quantize(CENT, rounding=ROUND_HALF_UP) if is_percentage else number
    if amount <= 0:
        raise ValidationError("El importe a imputar debe ser mayor que cero.")
    if amount > pending:
        raise ValidationError("El importe supera el pendiente de imputar del documento.")
    return amount


def allocation_percentage_bounds(total, pending):
    """Hundredths of a percent whose rounded monetary amount is in [0.01, pending]."""
    total_cents = int(total * 100)
    if total_cents <= 0 or pending <= 0:
        return CENT, ZERO
    minimum = (5000 + total_cents - 1) // total_cents
    maximum = ((int(pending * 100) * 2 + 1) * 5000 - 1) // total_cents
    return max(1, minimum) * CENT, min(10000, maximum) * CENT


def grouped_spending(project_ids, field, **filters):
    from projects.models import InvoiceAllocation, PaymentObligationAllocation

    def by_unit(queryset):
        return queryset.filter(project_id__in=project_ids, **filters).order_by().values_list(field).annotate(Sum("allocated_amount"))

    invoices = by_unit(InvoiceAllocation.objects.all())
    obligations = by_unit(PaymentObligationAllocation.objects.filter(payment_obligation__invoice__isnull=True))
    totals = defaultdict(lambda: ZERO)
    # Both sources are read in one statement, including during an invoice association.
    for unit_id, amount in invoices.union(obligations, all=True):
        totals[unit_id] += amount
    return totals


class ProjectBudget:
    def __init__(self, project, lines, spending):
        self.lines = lines
        self.children = defaultdict(list)
        self.by_id = {line.pk: line for line in lines}
        for line in lines:
            if line.parent_id:
                line.parent = self.by_id[line.parent_id]
            self.children[line.parent_id].append(line)
        self.leaves = []
        spent = sum((self._consolidate(line, spending) for line in self.children[None]), ZERO)
        self.execution = BudgetExecution(project.approved_budget, spent)
        deficits = [line.execution.deficit for line in self.leaves if line.execution.has_deficit]
        self.deficit_count = len(deficits)
        self.leaf_deficit = sum(deficits, ZERO)
        self.deficit_share = percentage(Decimal(self.deficit_count), len(self.leaves))

    def _consolidate(self, line, spending):
        children = self.children[line.pk]
        spent = spending[line.pk]
        for child in children:
            spent += self._consolidate(child, spending)
        line.execution = BudgetExecution(line.approved_budget, spent)
        line.deficit_leaf_count = sum(child.deficit_leaf_count for child in children)
        if not children:
            self.leaves.append(line)
            line.deficit_leaf_count = int(line.execution.has_deficit)
        return spent


def project_budgets(projects):
    from projects.models import BudgetLine

    projects = list(projects)
    ids = [project.pk for project in projects]
    lines = defaultdict(list)
    for line in BudgetLine.objects.filter(project_id__in=ids).order_by("code", "name"):
        lines[line.project_id].append(line)
    spending = grouped_spending(ids, "budget_line_id")
    return {project.pk: ProjectBudget(project, lines[project.pk], spending) for project in projects}
