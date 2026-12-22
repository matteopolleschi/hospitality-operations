import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q

from apps.core.models import TenantModel, VersionedModel

USER = settings.AUTH_USER_MODEL


def money(**kw):
    return models.DecimalField(max_digits=14, decimal_places=2, **kw)


# -------------------------------------------------------------------- costing


class CostEntry(TenantModel):
    """Append-only cost ledger (FIN-01). Corrections are new entries."""

    class Type(models.TextChoices):
        LABOUR = "labour", "Manodopera"
        MATERIAL = "material", "Materiali"
        TRAVEL = "travel", "Trasferte"
        LODGING = "lodging", "Alloggio"
        REWORK = "rework", "Rifacimenti"
        FIXED = "fixed", "Fissi allocati"

    type = models.CharField(max_length=10, choices=Type.choices)
    site = models.ForeignKey("crm.Site", on_delete=models.PROTECT, related_name="costs")
    order = models.ForeignKey("orders.ServiceOrder", null=True, blank=True, on_delete=models.PROTECT, related_name="costs")
    timesheet = models.ForeignKey("attendance.Timesheet", null=True, blank=True, on_delete=models.PROTECT, related_name="costs")
    service_date = models.DateField(db_index=True)
    quantity = models.DecimalField(max_digits=12, decimal_places=2, help_text="Minutes for labour")
    rate_snapshot = models.DecimalField(max_digits=12, decimal_places=4)
    amount = money()
    currency = models.CharField(max_length=3, default="EUR")
    note = models.CharField(max_length=255, blank=True)
    source_key = models.CharField(max_length=200, help_text="Makes a retry harmless")

    class Meta:
        ordering = ["-service_date", "-created_at"]
        constraints = [models.UniqueConstraint(fields=["organization", "source_key"], name="uniq_cost_source")]


# -------------------------------------------------------------------- payroll


class PayrollRuleSet(VersionedModel):
    """How approved minutes map to the consultant's codes. HR validates it with
    a professional reference; payslips are never computed here (§10)."""

    KINDS = ("ordinary", "overtime", "night", "holiday", "vacation", "sick", "leave", "other")

    name = models.CharField(max_length=200)
    daily_overtime_after = models.PositiveIntegerField(default=480, help_text="Minutes per day")
    night_start = models.TimeField(default="22:00")
    night_end = models.TimeField(default="06:00")
    sunday_is_holiday = models.BooleanField(default=False)
    holidays = models.JSONField(default=list, blank=True, help_text='["2027-01-01", ...]')
    codes = models.JSONField(help_text='{"ordinary": "ORD", "overtime": "STR", ...}')
    validated_at = models.DateTimeField(null=True, blank=True)
    validated_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    validation_reference = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["-created_at"]


class PayrollBatch(VersionedModel):
    class Status(models.TextChoices):
        BUILDING = "building"
        GENERATED = "generated"
        APPROVED = "approved"
        ACKNOWLEDGED = "acknowledged"

    period_start = models.DateField()
    period_end = models.DateField()
    number = models.PositiveIntegerField(help_text="Export version within the period")
    ruleset = models.ForeignKey(PayrollRuleSet, on_delete=models.PROTECT, related_name="+")
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.BUILDING)
    export_hash = models.CharField(max_length=64, blank=True)
    external_ref = models.CharField(max_length=128, blank=True)
    created_by = models.ForeignKey(USER, null=True, on_delete=models.SET_NULL, related_name="+")
    approved_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-period_start", "-number"]
        constraints = [models.UniqueConstraint(fields=["organization", "period_start", "period_end", "number"],
                                               name="uniq_payroll_export_version")]


class PayrollLine(TenantModel):
    batch = models.ForeignKey(PayrollBatch, on_delete=models.CASCADE, related_name="lines")
    worker = models.ForeignKey("workforce.Worker", on_delete=models.PROTECT, related_name="+")
    service_date = models.DateField()
    kind = models.CharField(max_length=10)
    code = models.CharField(max_length=32)
    minutes = models.IntegerField(default=0, help_text="Negative for a downward adjustment")
    days = models.PositiveSmallIntegerField(default=0, help_text="1 for an absence day")
    adjustment = models.BooleanField(default=False)
    timesheet = models.ForeignKey("attendance.Timesheet", null=True, on_delete=models.PROTECT, related_name="payroll_lines")
    timesheet_revision = models.PositiveIntegerField(null=True)
    absence = models.ForeignKey("workforce.Absence", null=True, on_delete=models.PROTECT, related_name="+")

    class Meta:
        ordering = ["worker__hr_code", "service_date", "kind", "created_at"]
        constraints = [
            models.UniqueConstraint(fields=["batch", "timesheet", "kind"], condition=Q(timesheet__isnull=False),
                                    name="uniq_payroll_timesheet_kind"),
            models.UniqueConstraint(fields=["absence", "service_date"], condition=Q(absence__isnull=False),
                                    name="uniq_payroll_absence_day"),
        ]


# -------------------------------------------------------------------- billing


class TaxRule(TenantModel):
    """VAT treatment validated by the fiscal advisor (FIN-02). Never inferred."""

    class Purpose(models.TextChoices):
        SERVICE = "service"
        PENALTY = "penalty"
        MINIMUM = "minimum"

    code = models.CharField(max_length=32, help_text="Matches RateCardLine.vat_rule")
    purpose = models.CharField(max_length=8, choices=Purpose.choices, default=Purpose.SERVICE)
    description = models.CharField(max_length=255)
    rate = models.DecimalField(max_digits=5, decimal_places=2)
    nature = models.CharField(max_length=8, blank=True, help_text="SDI nature code when the rate is 0")
    validated_at = models.DateTimeField(null=True, blank=True)
    validated_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    validation_reference = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["code"]
        constraints = [
            models.UniqueConstraint(fields=["organization", "code"], name="uniq_tax_rule_code"),
            models.CheckConstraint(condition=Q(rate__gte=0) & (Q(rate__gt=0) | ~Q(nature="")), name="zero_rate_needs_nature"),
        ]


class BillingBatch(TenantModel):
    contract = models.ForeignKey("contracts.Contract", on_delete=models.PROTECT, related_name="billing_batches")
    period_start = models.DateField()
    period_end = models.DateField()
    include_minimum = models.BooleanField(default=False)
    status = models.CharField(max_length=10, choices=[("building", "building"), ("ready", "ready")], default="building")
    created_by = models.ForeignKey(USER, null=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-created_at"]


class Invoice(VersionedModel):
    class Kind(models.TextChoices):
        INVOICE = "invoice"
        CREDIT_NOTE = "credit_note"

    class Status(models.TextChoices):
        BUILDING = "building"
        DRAFT = "draft"
        APPROVED = "approved"
        SUBMITTED = "submitted"
        RECONCILING = "reconciling"  # outcome unknown after a timeout: never resent blindly
        ACCEPTED = "accepted_by_provider"
        REJECTED = "rejected"
        SENT = "sent"
        DISCARDED = "discarded"

    class PaymentStatus(models.TextChoices):
        UNPAID = "unpaid"
        PARTIAL = "paid_partial"
        PAID = "paid"

    ISSUED = [Status.ACCEPTED, Status.SENT]

    kind = models.CharField(max_length=12, choices=Kind.choices, default=Kind.INVOICE)
    client = models.ForeignKey("crm.Client", on_delete=models.PROTECT, related_name="invoices")
    contract = models.ForeignKey("contracts.Contract", on_delete=models.PROTECT, related_name="invoices")
    batch = models.OneToOneField(BillingBatch, null=True, blank=True, on_delete=models.PROTECT, related_name="invoice")
    original = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="credit_notes")
    period_start = models.DateField()
    period_end = models.DateField()
    status = models.CharField(max_length=24, choices=Status.choices, default=Status.BUILDING, db_index=True)
    payment_status = models.CharField(max_length=12, choices=PaymentStatus.choices, default=PaymentStatus.UNPAID)
    net = money(default=0)
    tax = money(default=0)
    total = money(default=0)
    currency = models.CharField(max_length=3, default="EUR")
    payment_terms_days = models.PositiveIntegerField(default=30)
    issue_date = models.DateField(null=True, blank=True)
    due_date = models.DateField(null=True, blank=True, db_index=True)
    # Assigned by the fiscal system, never by this application (FIN-03).
    fiscal_number = models.CharField(max_length=64, blank=True)
    external_id = models.CharField(max_length=128, blank=True)
    submission_key = models.UUIDField(default=uuid.uuid4, unique=True)
    provider = models.CharField(max_length=32, blank=True)
    provider_message = models.TextField(blank=True)
    reason = models.TextField(blank=True)
    release_for_rebilling = models.BooleanField(default=False)
    approved_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["organization", "fiscal_number"], condition=~Q(fiscal_number=""),
                                    name="uniq_fiscal_number"),
            models.UniqueConstraint(fields=["organization", "provider", "external_id"], condition=~Q(external_id=""),
                                    name="uniq_provider_external_id"),
        ]


class InvoiceLine(TenantModel):
    class Kind(models.TextChoices):
        SERVICE = "service"
        PENALTY = "penalty"
        MINIMUM = "minimum"

    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name="lines")
    kind = models.CharField(max_length=8, choices=Kind.choices, default=Kind.SERVICE)
    description = models.CharField(max_length=255)
    order_line = models.ForeignKey("orders.OrderLine", null=True, blank=True, on_delete=models.PROTECT, related_name="invoice_lines")
    original_line = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="credit_lines")
    quantity = models.DecimalField(max_digits=12, decimal_places=2)
    unit_price = models.DecimalField(max_digits=14, decimal_places=2)
    net = money()
    tax_code = models.CharField(max_length=32)
    tax_rate = models.DecimalField(max_digits=5, decimal_places=2)
    tax_nature = models.CharField(max_length=8, blank=True)
    sort = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["sort", "created_at"]


class BillingAllocation(TenantModel):
    """Guarantees that a result is billed once: at most one live allocation per
    source, enforced by the database (§12)."""

    class Status(models.TextChoices):
        RESERVED = "reserved"
        ISSUED = "issued"
        RELEASED = "released"

    source_key = models.CharField(max_length=120)
    invoice_line = models.ForeignKey(InvoiceLine, on_delete=models.CASCADE, related_name="allocations")
    quantity = models.DecimalField(max_digits=12, decimal_places=2)
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.RESERVED)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["organization", "source_key"], condition=Q(status__in=["reserved", "issued"]),
                                    name="uniq_live_billing_source"),
        ]


class ProviderWebhookEvent(models.Model):
    """Deduplicates provider callbacks."""

    event_id = models.CharField(max_length=128, primary_key=True)
    received_at = models.DateTimeField(auto_now_add=True)


# ------------------------------------------------------------------- payments


class Payment(TenantModel):
    client = models.ForeignKey("crm.Client", null=True, blank=True, on_delete=models.PROTECT, related_name="payments")
    bank_ref = models.CharField(max_length=128)
    amount = money()
    date = models.DateField()
    description = models.CharField(max_length=500, blank=True)

    class Meta:
        ordering = ["-date"]
        constraints = [
            models.UniqueConstraint(fields=["organization", "bank_ref"], name="uniq_payment_bank_ref"),
            models.CheckConstraint(condition=Q(amount__gt=0), name="payment_positive"),
        ]


class PaymentAllocation(TenantModel):
    payment = models.ForeignKey(Payment, on_delete=models.PROTECT, related_name="allocations")
    invoice = models.ForeignKey(Invoice, on_delete=models.PROTECT, related_name="payment_allocations")
    amount = money()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["payment", "invoice"], name="uniq_payment_invoice"),
            models.CheckConstraint(condition=Q(amount__gt=0), name="payment_allocation_positive"),
        ]


class CashItem(TenantModel):
    """Known future cash movement for the 13-week forecast (REP-02)."""

    class Kind(models.TextChoices):
        PAYROLL = "payroll"
        CONTRIBUTIONS = "contributions"
        VAT = "vat"
        SUPPLIER = "supplier"
        OTHER = "other"

    kind = models.CharField(max_length=14, choices=Kind.choices)
    due_date = models.DateField()
    amount = money(help_text="Positive = inflow, negative = outflow")
    description = models.CharField(max_length=255)

    class Meta:
        ordering = ["due_date"]
