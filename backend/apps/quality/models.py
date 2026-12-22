from django.conf import settings
from django.db import models
from django.db.models import Q

from apps.core.models import TenantModel, VersionedModel

USER = settings.AUTH_USER_MODEL


class Severity(models.TextChoices):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class ChecklistTemplate(TenantModel):
    """Immutable: a change is a new row with the next number (QA-01)."""

    code = models.CharField(max_length=50)
    number = models.PositiveIntegerField(default=1)
    name = models.CharField(max_length=200)
    service = models.ForeignKey("catalog.Service", on_delete=models.PROTECT, related_name="checklists")
    items = models.JSONField(help_text='[{"key": "bed", "label": "Letto rifatto", "required": true}]')
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["code", "-number"]
        constraints = [models.UniqueConstraint(fields=["organization", "code", "number"], name="uniq_checklist_version")]


class WorkUnit(VersionedModel):
    """One room or lot of an order line. ``room_ref`` is an opaque code: guest
    names and occupancy details are never stored (§6)."""

    class Status(models.TextChoices):
        PENDING = "pending"
        COMPLETED = "completed"
        REWORK = "rework"
        PASSED = "passed"

    DONE = {Status.COMPLETED, Status.PASSED}

    order_line = models.ForeignKey("orders.OrderLine", on_delete=models.PROTECT, related_name="work_units")
    room_ref = models.CharField(max_length=20)
    quantity = models.DecimalField(max_digits=10, decimal_places=2, default=1)
    estimated_minutes = models.PositiveIntegerField(default=0)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING, db_index=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    completed_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["room_ref"]
        constraints = [
            models.UniqueConstraint(fields=["order_line", "room_ref"], name="uniq_room_per_order_line"),
            models.CheckConstraint(condition=Q(quantity__gt=0), name="work_unit_quantity_positive"),
        ]


class ChecklistRun(TenantModel):
    work_unit = models.ForeignKey(WorkUnit, on_delete=models.PROTECT, related_name="checklist_runs")
    template = models.ForeignKey(ChecklistTemplate, null=True, on_delete=models.PROTECT, related_name="+")
    items_snapshot = models.JSONField(default=list)
    responses = models.JSONField(default=dict)
    anomalies = models.TextField(blank=True)
    completed_by = models.ForeignKey(USER, null=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-created_at"]


class Inspection(TenantModel):
    class Outcome(models.TextChoices):
        PASS = "pass"
        FAIL = "fail"

    work_unit = models.ForeignKey(WorkUnit, on_delete=models.PROTECT, related_name="inspections")
    outcome = models.CharField(max_length=4, choices=Outcome.choices)
    severity = models.CharField(max_length=8, choices=Severity.choices, blank=True)
    notes = models.TextField(blank=True)
    inspector = models.ForeignKey(USER, null=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-created_at"]


class ServiceAcceptance(TenantModel):
    order_line = models.ForeignKey("orders.OrderLine", on_delete=models.PROTECT, related_name="acceptances")
    number = models.PositiveIntegerField()
    accepted_qty = models.DecimalField(max_digits=10, decimal_places=2)
    rejected_qty = models.DecimalField(max_digits=10, decimal_places=2)
    note = models.TextField(blank=True)
    approver = models.ForeignKey(USER, null=True, on_delete=models.SET_NULL, related_name="+")
    evidence = models.ForeignKey("core.Document", null=True, blank=True, on_delete=models.PROTECT, related_name="+")

    class Meta:
        ordering = ["-number"]
        constraints = [
            models.UniqueConstraint(fields=["order_line", "number"], name="uniq_acceptance_number"),
            models.CheckConstraint(condition=Q(accepted_qty__gte=0) & Q(rejected_qty__gte=0),
                                   name="acceptance_non_negative"),
        ]


class Dispute(VersionedModel):
    class Status(models.TextChoices):
        OPEN = "open"
        RESOLVED = "resolved"
        REJECTED = "rejected"

    order = models.ForeignKey("orders.ServiceOrder", on_delete=models.PROTECT, related_name="disputes")
    order_line = models.ForeignKey("orders.OrderLine", null=True, blank=True, on_delete=models.PROTECT, related_name="disputes")
    severity = models.CharField(max_length=8, choices=Severity.choices, default=Severity.MEDIUM)
    description = models.TextField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN, db_index=True)
    due_at = models.DateTimeField()
    outcome = models.TextField(blank=True)
    opened_by = models.ForeignKey(USER, null=True, on_delete=models.SET_NULL, related_name="+")
    decided_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-created_at"]


class Incident(VersionedModel):
    """Operational facts only. Personal or health details go to IncidentRestrictedNote."""

    class Category(models.TextChoices):
        SAFETY = "safety", "Sicurezza"
        DAMAGE = "damage", "Danno"
        EQUIPMENT = "equipment", "Attrezzatura"
        OTHER = "other", "Altro"

    site = models.ForeignKey("crm.Site", on_delete=models.PROTECT, related_name="incidents")
    shift = models.ForeignKey("planning.Shift", null=True, blank=True, on_delete=models.PROTECT, related_name="incidents")
    category = models.CharField(max_length=10, choices=Category.choices)
    severity = models.CharField(max_length=8, choices=Severity.choices, default=Severity.MEDIUM)
    description = models.TextField()
    status = models.CharField(max_length=8, choices=[("open", "open"), ("closed", "closed")], default="open", db_index=True)
    outcome = models.TextField(blank=True)
    reported_by = models.ForeignKey(USER, null=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-created_at"]


class IncidentRestrictedNote(TenantModel):
    """Separate storage, HR only (§6)."""

    incident = models.ForeignKey(Incident, on_delete=models.PROTECT, related_name="restricted_notes")
    text = models.TextField()
    author = models.ForeignKey(USER, null=True, on_delete=models.SET_NULL, related_name="+")


