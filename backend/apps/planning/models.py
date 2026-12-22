from django.conf import settings
from django.db import models
from django.db.models import F, Q

from apps.core.models import TenantModel, VersionedModel


class Shift(VersionedModel):
    """A block of work at a site. Created only by Daphne (coordinator or planner)."""

    class Status(models.TextChoices):
        PLANNED = "planned"
        CANCELLED = "cancelled"

    site = models.ForeignKey("crm.Site", on_delete=models.PROTECT, related_name="shifts")
    service_date = models.DateField(db_index=True)
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    supervisor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="supervised_shifts", help_text="Caposquadra")
    required_qualifications = models.ManyToManyField("workforce.Qualification", blank=True, related_name="+")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PLANNED)
    planning_item = models.OneToOneField("PlanningRunItem", null=True, blank=True, on_delete=models.PROTECT,
                                         related_name="shift")
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["starts_at"]
        constraints = [models.CheckConstraint(condition=Q(ends_at__gt=F("starts_at")), name="shift_ordered")]


class ShiftAllocation(TenantModel):
    """Which order line (result ordered by the hotel) a shift works on."""

    shift = models.ForeignKey(Shift, on_delete=models.CASCADE, related_name="allocations")
    order_line = models.ForeignKey("orders.OrderLine", on_delete=models.PROTECT, related_name="allocations")
    minutes = models.PositiveIntegerField()


class Assignment(VersionedModel):
    """A worker on a shift. Status follows the §5 'Turno' state machine."""

    class Status(models.TextChoices):
        DRAFT = "draft"
        OFFERED = "offered"
        CONFIRMED = "confirmed"
        STARTED = "started"
        COMPLETED = "completed"
        APPROVED = "approved"
        PAYROLL_EXPORTED = "payroll_exported"
        DECLINED = "declined"
        CANCELLED = "cancelled"
        NO_SHOW = "no_show"
        REPLACED = "replaced"

    # Statuses that occupy the worker's time (overlap/rest/limits) and the shift seat.
    OCCUPYING = [Status.DRAFT, Status.OFFERED, Status.CONFIRMED, Status.STARTED, Status.COMPLETED, Status.APPROVED,
                 Status.PAYROLL_EXPORTED]
    REPLACEABLE = [Status.DRAFT, Status.OFFERED, Status.CONFIRMED, Status.DECLINED, Status.NO_SHOW]

    shift = models.ForeignKey(Shift, on_delete=models.PROTECT, related_name="assignments")
    worker = models.ForeignKey("workforce.Worker", on_delete=models.PROTECT, related_name="assignments")
    # Denormalised from the shift for overlap checks and the PostgreSQL exclusion constraint.
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.DRAFT, db_index=True)
    rule_check = models.ForeignKey("workforce.RuleCheck", null=True, on_delete=models.PROTECT, related_name="+")
    replaces = models.OneToOneField("self", null=True, blank=True, on_delete=models.PROTECT, related_name="replaced_by")
    offered_at = models.DateTimeField(null=True, blank=True)
    responded_at = models.DateTimeField(null=True, blank=True)
    status_reason = models.TextField(blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["starts_at"]
        constraints = [
            models.UniqueConstraint(fields=["shift"], condition=Q(status__in=[
                "draft", "offered", "confirmed", "started", "completed", "approved", "payroll_exported"]),
                name="one_active_assignment_per_shift"),
            models.CheckConstraint(condition=Q(ends_at__gt=F("starts_at")), name="assignment_ordered"),
        ]


class CallNotice(TenantModel):
    """Preventive communication for an intermittent call (PLN-03), recorded by HR with proof."""

    class Status(models.TextChoices):
        RECORDED = "recorded"
        CANCELLED = "cancelled"

    assignment = models.ForeignKey(Assignment, on_delete=models.PROTECT, related_name="call_notices")
    channel = models.CharField(max_length=32, help_text="e.g. cliclavoro, pec, app")
    submitted_at = models.DateTimeField()
    external_receipt = models.CharField(max_length=128, help_text="Protocol / receipt id")
    evidence = models.ForeignKey("core.Document", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.RECORDED)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")

    class Meta:
        ordering = ["-submitted_at"]


class ReplacementTask(VersionedModel):
    """Generated by absences, declines and no-shows (PLN-04)."""

    class Reason(models.TextChoices):
        ABSENCE = "absence"
        DECLINED = "declined"
        NO_SHOW = "no_show"
        MANUAL = "manual"

    class Status(models.TextChoices):
        OPEN = "open"
        PROPOSED = "proposed"
        RESOLVED = "resolved"
        CANCELLED = "cancelled"

    assignment = models.ForeignKey(Assignment, on_delete=models.PROTECT, related_name="replacement_tasks")
    reason = models.CharField(max_length=10, choices=Reason.choices)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN, db_index=True)
    due_at = models.DateTimeField()
    proposed_worker = models.ForeignKey("workforce.Worker", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    proposed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    proposal_note = models.TextField(blank=True)
    resolved_by_assignment = models.ForeignKey(Assignment, null=True, blank=True, on_delete=models.PROTECT, related_name="+")

    class Meta:
        ordering = ["due_at"]


class PlanningRun(VersionedModel):
    class Status(models.TextChoices):
        PROPOSED = "proposed"
        APPLYING = "applying"  # resumable apply on non-transactional databases
        APPLIED = "applied"
        DISCARDED = "discarded"

    site = models.ForeignKey("crm.Site", on_delete=models.PROTECT, related_name="planning_runs")
    service_date = models.DateField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PROPOSED)
    algorithm = models.CharField(max_length=32, default="greedy-v1")
    buffer_pct = models.DecimalField(max_digits=5, decimal_places=2)
    demand_minutes = models.PositiveIntegerField(default=0)
    planned_minutes = models.PositiveIntegerField(default=0)
    gap_minutes = models.PositiveIntegerField(default=0)
    gaps = models.JSONField(default=list, blank=True)
    excluded_workers = models.JSONField(default=list, blank=True)
    approvable = models.BooleanField(default=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    approved_at = models.DateTimeField(null=True, blank=True)
    approval_reason = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at"]


class PlanningRunItem(TenantModel):
    run = models.ForeignKey(PlanningRun, on_delete=models.CASCADE, related_name="items")
    sequence = models.PositiveIntegerField()
    worker = models.ForeignKey("workforce.Worker", on_delete=models.PROTECT, related_name="+")
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    minutes = models.PositiveIntegerField()
    allocations = models.JSONField(default=list)
    qualification_ids = models.JSONField(default=list)
    rule_check = models.ForeignKey("workforce.RuleCheck", null=True, on_delete=models.PROTECT, related_name="+")
    passed = models.BooleanField(default=True)
    modified_reason = models.TextField(blank=True)

    class Meta:
        ordering = ["sequence"]
