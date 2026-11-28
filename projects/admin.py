from django.contrib import admin
from django.contrib.admin.views.main import ChangeList

from .services.budget import grouped_spending, project_budgets

from .models import (
    Activity,
    ActivityUser,
    BudgetLine,
    CashOutflow,
    Expense,
    File,
    Financier,
    FinancierContribution,
    Folder,
    Income,
    Indicator,
    Invoice,
    InvoiceAllocation,
    InvoiceDocument,
    InvoiceStatusChange,
    PendingInvoiceImport,
    Objective,
    PaymentObligation,
    PaymentObligationDocument,
    Project,
    ProjectFinancier,
    Result,
    Supplier,
    Text,
)


class ObjectiveInline(admin.TabularInline):
    model = Objective
    extra = 0
    fields = ("code", "name", "objective_type", "status", "progress_percentage")


class BudgetLineInline(admin.TabularInline):
    model = BudgetLine
    extra = 0
    fields = ("parent", "code", "name", "approved_budget")


class ProjectFinancierInline(admin.TabularInline):
    model = ProjectFinancier
    extra = 0
    autocomplete_fields = ("financier",)
    fields = ("financier", "committed_amount", "granted_amount", "disbursed_amount", "agreement_date")


class ProjectExecutionList(ChangeList):
    def get_results(self, request):
        super().get_results(request)
        projects = list(self.result_list)
        totals = grouped_spending([project.pk for project in projects], "project_id")
        for project in projects:
            project.list_spent = totals[project.pk]


@admin.register(Project)
class ProjectAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "status", "country", "approved_budget", "list_spent", "manager")
    list_filter = ("status", "country", "start_date", "finish_date")
    search_fields = ("code", "name", "country", "region", "locality")
    autocomplete_fields = ("manager", "technical_manager", "financial_manager")
    readonly_fields = ("executed_budget", "execution_percentage", "completed_activities_count")
    inlines = (ObjectiveInline, BudgetLineInline, ProjectFinancierInline)

    def get_changelist(self, request, **kwargs):
        return ProjectExecutionList

    @admin.display(description="Gasto ejecutado")
    def list_spent(self, project):
        return project.list_spent



class IndicatorInline(admin.TabularInline):
    model = Indicator
    extra = 0
    autocomplete_fields = ("responsible",)
    readonly_fields = ("compliance_percentage",)


class ActivityInline(admin.TabularInline):
    model = Activity
    extra = 0
    fields = ("code", "name", "responsible", "status", "progress_percentage")
    autocomplete_fields = ("responsible",)


class ResultInline(admin.TabularInline):
    model = Result
    extra = 0
    fields = ("description", "status", "compliance_percentage")


@admin.register(Objective)
class ObjectiveAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "project", "objective_type", "status", "progress_percentage")
    list_filter = ("objective_type", "status", "project")
    search_fields = ("code", "name", "description", "project__name", "project__code")
    autocomplete_fields = ("project",)
    inlines = (IndicatorInline, ActivityInline, ResultInline)


@admin.register(Indicator)
class IndicatorAdmin(admin.ModelAdmin):
    list_display = ("name", "objective", "target", "current_value", "unit", "compliance_percentage", "last_update")
    list_filter = ("unit", "measurement_frequency", "last_update")
    search_fields = ("name", "description", "objective__name", "objective__project__name")
    autocomplete_fields = ("objective", "responsible")
    readonly_fields = ("compliance_percentage",)


@admin.register(Activity)
class ActivityAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "project", "objective", "responsible", "status", "progress_percentage")
    list_filter = ("status", "project", "planned_start_date", "planned_end_date")
    search_fields = ("code", "name", "desc", "project__name", "objective__name")
    autocomplete_fields = ("project", "objective", "responsible")


@admin.register(Result)
class ResultAdmin(admin.ModelAdmin):
    list_display = ("objective", "status", "compliance_percentage", "description")
    list_filter = ("status", "objective__project")
    search_fields = ("description", "expected_result", "obtained_result", "objective__name")
    autocomplete_fields = ("objective",)


class BudgetLineExecutionList(ChangeList):
    def get_results(self, request):
        super().get_results(request)
        rows = list(self.result_list)
        reports = project_budgets({line.project for line in rows})
        for line in rows:
            calculated = reports[line.project_id].by_id[line.pk]
            line.parent = calculated.parent
            line.list_execution = calculated.execution


@admin.register(BudgetLine)
class BudgetLineAdmin(admin.ModelAdmin):
    list_display = ("full_code", "name", "project", "parent", "approved_budget", "list_spent", "list_balance")
    list_filter = ("project",)
    search_fields = ("code", "name", "description", "project__name", "project__code", "parent__name")
    autocomplete_fields = ("project", "parent")
    readonly_fields = ("executed_amount", "available_balance")
    list_select_related = ("project",)

    def get_changelist(self, request, **kwargs):
        return BudgetLineExecutionList

    @admin.display(description="Gasto ejecutado")
    def list_spent(self, line):
        return line.list_execution.spent

    @admin.display(description="Saldo presupuestario")
    def list_balance(self, line):
        return line.list_execution.balance



@admin.register(Financier)
class FinancierAdmin(admin.ModelAdmin):
    list_display = ("name", "financier_type", "tax_id", "contact_person", "email", "phone")
    list_filter = ("financier_type",)
    search_fields = ("name", "tax_id", "contact_person", "email")


@admin.register(Supplier)
class SupplierAdmin(admin.ModelAdmin):
    list_display = ("name", "nif", "contact_person", "email", "phone")
    search_fields = ("name", "nif", "contact_person", "email", "phone")


@admin.register(ProjectFinancier)
class ProjectFinancierAdmin(admin.ModelAdmin):
    list_display = ("project", "financier", "committed_amount", "granted_amount", "disbursed_amount", "available_amount")
    list_filter = ("project", "financier__financier_type")
    search_fields = ("project__name", "project__code", "financier__name", "financier__tax_id")
    autocomplete_fields = ("project", "financier")
    readonly_fields = ("allocated_amount", "available_amount")


@admin.register(FinancierContribution)
class FinancierContributionAdmin(admin.ModelAdmin):
    list_display = ("project", "financier", "budget_line", "amount", "percentage", "available_amount")
    list_filter = ("project", "financier")
    search_fields = ("project__name", "financier__name", "budget_line__name")
    autocomplete_fields = ("project", "financier", "budget_line")
    readonly_fields = ("allocated_to_invoices", "available_amount")


class InvoiceDocumentInline(admin.TabularInline):
    model = InvoiceDocument
    extra = 0


class InvoiceAllocationInline(admin.TabularInline):
    model = InvoiceAllocation
    extra = 0
    autocomplete_fields = ("project", "activity", "budget_line")


class InvoiceStatusChangeInline(admin.TabularInline):
    model = InvoiceStatusChange
    extra = 0
    readonly_fields = ("changed_by", "changed_at", "original_status", "final_status")
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Invoice)
class InvoiceAdmin(admin.ModelAdmin):
    list_display = ("locator", "invoice_code", "number", "supplier", "provider_tax_id", "issue_date", "total_amount", "iva_amount", "igic_amount", "irpf_amount", "allocated_amount", "status", "physical_document")
    list_filter = ("status", "currency", "issue_date", "payment_date")
    search_fields = ("locator", "invoice_code", "number", "provider_tax_id", "concept")
    readonly_fields = ("invoice_code", "allocated_amount", "pending_amount")
    autocomplete_fields = ("supplier",)
    inlines = (InvoiceDocumentInline, InvoiceAllocationInline, InvoiceStatusChangeInline)


@admin.register(InvoiceStatusChange)
class InvoiceStatusChangeAdmin(admin.ModelAdmin):
    list_display = ("invoice", "changed_by", "changed_at", "original_status", "final_status")
    list_filter = ("original_status", "final_status", "changed_at")
    search_fields = ("invoice__locator", "invoice__invoice_code", "invoice__number", "changed_by__username")
    autocomplete_fields = ("invoice", "changed_by")
    readonly_fields = ("invoice", "changed_by", "changed_at", "original_status", "final_status")


@admin.register(InvoiceAllocation)
class InvoiceAllocationAdmin(admin.ModelAdmin):
    list_display = ("invoice", "project", "activity", "budget_line", "allocated_amount", "allocated_percentage")
    list_filter = ("project", "allocation_date")
    search_fields = ("invoice__number", "invoice__provider_tax_id", "activity__name", "budget_line__name")
    autocomplete_fields = ("invoice", "project", "activity", "budget_line")


@admin.register(PendingInvoiceImport)
class PendingInvoiceImportAdmin(admin.ModelAdmin):
    list_display = ("token", "owner", "status", "original_name", "created_at", "expires_at", "invoice")
    list_filter = ("status", "created_at", "expires_at")
    search_fields = ("token", "owner__username", "original_name", "invoice__number")
    readonly_fields = (
        "token", "owner", "temporary_document", "original_name", "detected_mime", "file_size",
        "extracted_data", "status", "error_code", "created_at", "expires_at", "completed_at", "invoice",
    )


class CashOutflowInline(admin.TabularInline):
    model = CashOutflow
    extra = 0
    fields = ("payment_date", "amount", "bank_account", "payment_method", "reference")
    readonly_fields = ("payment_date", "amount", "bank_account", "payment_method", "reference")
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False


class PaymentObligationDocumentInline(admin.TabularInline):
    model = PaymentObligationDocument
    extra = 0


@admin.register(PaymentObligation)
class PaymentObligationAdmin(admin.ModelAdmin):
    list_display = ("concept", "creditor", "payment_type", "expected_payment_date", "amount", "amount_paid", "amount_pending", "status", "display_state_label")
    list_filter = ("status", "payment_type", "expected_payment_date", "project", "financier")
    search_fields = ("concept", "creditor", "invoice__number", "cash_outflows__reference")
    date_hierarchy = "expected_payment_date"
    autocomplete_fields = ("project", "financier", "budget_line", "invoice")
    readonly_fields = ("amount_paid", "amount_pending", "financial_state_label", "is_overdue")
    inlines = (CashOutflowInline, PaymentObligationDocumentInline)

    def display_state_label(self, obj):
        return obj.display_state["label"]

    display_state_label.short_description = "Estado financiero"


@admin.register(CashOutflow)
class CashOutflowAdmin(admin.ModelAdmin):
    list_display = ("payment_obligation", "payment_date", "amount", "payment_method", "bank_account", "reference")
    list_filter = ("payment_method", "payment_date")
    search_fields = ("payment_obligation__concept", "payment_obligation__creditor", "reference", "bank_account")
    date_hierarchy = "payment_date"
    autocomplete_fields = ("payment_obligation",)
    readonly_fields = ("payment_obligation", "payment_date", "amount", "bank_account", "payment_method", "reference", "notes", "created_at", "updated_at")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(PaymentObligationDocument)
class PaymentObligationDocumentAdmin(admin.ModelAdmin):
    list_display = ("name", "payment_obligation", "created_at")
    search_fields = ("name", "payment_obligation__concept", "payment_obligation__creditor")
    autocomplete_fields = ("payment_obligation",)


admin.site.register(InvoiceDocument)
admin.site.register(Text)
admin.site.register(ActivityUser)
admin.site.register(Income)
admin.site.register(Expense)
admin.site.register(Folder)
admin.site.register(File)
