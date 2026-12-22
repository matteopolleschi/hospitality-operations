from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import F, Q

from apps.core.models import TenantModel, VersionedModel


class Priority(models.TextChoices):
    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"
    URGENT = "urgent"


class ServiceOrder(VersionedModel):
    """A result-based order placed by a hotel. It never names workers or shifts."""

    class Status(models.TextChoices):
        DRAFT = "draft"
        SUBMITTED = "submitted"
        ACCEPTED = "accepted"
        PLANNED = "planned"
        IN_PROGRESS = "in_progress"
        DELIVERED = "delivered"
        QUALITY_REVIEW = "quality_review"
        ACCEPTED_RESULT = "accepted_result"
        BILLABLE = "billable"
        INVOICED = "invoiced"
        REJECTED = "rejected"
        CANCELLED = "cancelled"
        DISPUTED = "disputed"

    client = models.ForeignKey("crm.Client", on_delete=models.PROTECT, related_name="orders")
    site = models.ForeignKey("crm.Site", on_delete=models.PROTECT, related_name="orders")
    contract_version = models.ForeignKey("contracts.ContractVersion", null=True, blank=True, on_delete=models.PROTECT,
                                         related_name="orders")
    service_date = models.DateField(db_index=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.DRAFT, db_index=True)
    priority = models.CharField(max_length=8, choices=Priority.choices, default=Priority.NORMAL)
    external_reference = models.CharField(max_length=100, blank=True)
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    submitted_at = models.DateTimeField(null=True, blank=True)
    accepted_at = models.DateTimeField(null=True, blank=True)
    accepted_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    status_reason = models.TextField(blank=True)

    class Meta:
        ordering = ["-service_date", "-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["site", "external_reference"], condition=~Q(external_reference=""),
                                    name="uniq_order_external_reference_per_site"),
        ]


class OrderLine(TenantModel):
    class Status(models.TextChoices):
        ACTIVE = "active"
        CANCELLED = "cancelled"

    order = models.ForeignKey(ServiceOrder, on_delete=models.CASCADE, related_name="lines")
    service = models.ForeignKey("catalog.Service", on_delete=models.PROTECT, related_name="+")
    variant = models.CharField(max_length=50, blank=True)
    quantity = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(Decimal("0"))])
    window_start = models.TimeField()
    window_end = models.TimeField()
    deadline = models.TimeField(null=True, blank=True)
    priority = models.CharField(max_length=8, choices=Priority.choices, default=Priority.NORMAL)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.ACTIVE)
    # Snapshots taken at submission (contract terms at the service date).
    rate_line = models.ForeignKey("contracts.RateCardLine", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    unit_price = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    vat_rule = models.CharField(max_length=32, blank=True)
    standard_minutes = models.PositiveIntegerField(null=True, blank=True)
    delivered_qty = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    accepted_qty = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)

    class Meta:
        ordering = ["window_start", "created_at"]
        constraints = [
            models.CheckConstraint(condition=Q(window_end__gt=F("window_start")), name="order_line_window_ordered"),
            models.CheckConstraint(condition=Q(quantity__gte=0), name="order_line_quantity_non_negative"),
        ]

    @property
    def estimated_minutes(self):
        if self.standard_minutes is None:
            return None
        return self.quantity * self.standard_minutes


class ChangeRequest(VersionedModel):
    """Client variation/cancellation (ORD-02). After cutoff it needs a reason and
    a coordinator decision; an approved late reduction carries the contractual penalty."""

    class Kind(models.TextChoices):
        MODIFY = "modify"
        CANCEL = "cancel"

    class Status(models.TextChoices):
        PENDING = "pending"
        APPLIED = "applied"  # before cutoff: applied immediately
        APPROVED = "approved"
        REJECTED = "rejected"

    order = models.ForeignKey(ServiceOrder, on_delete=models.PROTECT, related_name="change_requests")
    kind = models.CharField(max_length=8, choices=Kind.choices)
    changes = models.JSONField(default=list, blank=True, help_text='[{"line_id": ..., "quantity": ...}]')
    reason = models.TextField(blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, db_index=True)
    after_cutoff = models.BooleanField()
    cutoff_at = models.DateTimeField()
    penalty_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_reason = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at"]


class RecurringOrder(VersionedModel):
    """Template that generates ordinary daily orders (ORD-01)."""

    site = models.ForeignKey("crm.Site", on_delete=models.PROTECT, related_name="recurring_orders")
    weekdays = models.JSONField(help_text="0=Monday … 6=Sunday")
    start_date = models.DateField()
    end_date = models.DateField(null=True, blank=True)
    skip_dates = models.JSONField(default=list, blank=True)
    lines = models.JSONField(help_text="Same shape as the lines of POST /orders")
    priority = models.CharField(max_length=8, choices=Priority.choices, default=Priority.NORMAL)
    notes = models.TextField(blank=True)
    active = models.BooleanField(default=True)
    last_error = models.TextField(blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-created_at"]
