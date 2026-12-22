"""HR file (HR-01), availability/absences and validated work rules (HR-02).

Privacy: no health diagnoses are stored. Fitness-for-work is a qualification
with a status only; absence reasons live in ``restricted_reason`` (HR only).
"""

from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import F, Q

from apps.core.models import TenantModel, VersionedModel


class Worker(VersionedModel):
    hr_code = models.CharField(max_length=32)
    first_name = models.CharField(max_length=100)
    last_name = models.CharField(max_length=100)
    user = models.OneToOneField(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                related_name="worker_profile")
    # Private contacts: visible to HR only.
    private_email = models.EmailField(blank=True)
    private_phone = models.CharField(max_length=32, blank=True)
    preferred_sites = models.ManyToManyField("crm.Site", blank=True, related_name="preferred_workers",
                                             help_text="Sites the worker is deployed to (empty = any)")
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["last_name", "first_name"]
        constraints = [models.UniqueConstraint(fields=["organization", "hr_code"], name="uniq_worker_hr_code")]

    def __str__(self):
        return f"{self.first_name} {self.last_name}"

    @property
    def display_name(self):
        return f"{self.first_name} {self.last_name[:1]}."


class ScheduleLock(TenantModel):
    """One row per worker, used only to serialise schedule changes without
    touching the worker's HR record: row lock on PostgreSQL, short lease
    (atomic UPDATE, expires on crash) on D1."""

    worker = models.OneToOneField(Worker, on_delete=models.CASCADE, related_name="schedule_lock")
    holder = models.UUIDField(null=True, blank=True)
    held_until = models.DateTimeField(null=True, blank=True)


class WorkRuleSet(VersionedModel):
    """Working-time rules. Must be validated by HR (with a professional
    reference) before the scheduler may use it (§13 definition of done)."""

    class Status(models.TextChoices):
        DRAFT = "draft"
        VALIDATED = "validated"
        RETIRED = "retired"

    DEROGABLE_CHOICES = ("MAX_DAILY_MINUTES", "MIN_SHIFT_MINUTES", "MAX_CONSECUTIVE_DAYS")

    name = models.CharField(max_length=200)
    ccnl = models.CharField(max_length=100, blank=True)
    max_daily_minutes = models.PositiveIntegerField(default=600)
    max_weekly_minutes = models.PositiveIntegerField(default=2880)
    min_rest_minutes = models.PositiveIntegerField(default=660, help_text="Between shifts (11h by default)")
    max_consecutive_days = models.PositiveIntegerField(default=6)
    min_shift_minutes = models.PositiveIntegerField(default=0)
    allow_split_shifts = models.BooleanField(
        default=False, help_text="Several shifts on one day: the daily rest then applies between days, "
                                 "and the travel time between sites applies within the day")
    derogable_rules = models.JSONField(default=list, blank=True,
                                       help_text=f"Subset of {DEROGABLE_CHOICES} that HR may derogate")
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.DRAFT)
    validated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    validated_at = models.DateTimeField(null=True, blank=True)
    validation_reference = models.CharField(max_length=255, blank=True,
                                            help_text="e.g. labour consultant opinion reference")

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class EmploymentContract(VersionedModel):
    class Type(models.TextChoices):
        PERMANENT = "permanent", "Tempo indeterminato"
        FIXED_TERM = "fixed_term", "Tempo determinato"
        PART_TIME = "part_time", "Part-time"
        SEASONAL = "seasonal", "Stagionale"
        INTERMITTENT = "intermittent", "Intermittente"

    worker = models.ForeignKey(Worker, on_delete=models.PROTECT, related_name="employment_contracts")
    contract_type = models.CharField(max_length=16, choices=Type.choices)
    employer_name = models.CharField(max_length=255)
    start_date = models.DateField()
    end_date = models.DateField(null=True, blank=True)
    ccnl = models.CharField(max_length=100, blank=True)
    level = models.CharField(max_length=32, blank=True)
    weekly_minutes = models.PositiveIntegerField(null=True, blank=True)
    availability_obligation = models.BooleanField(default=True,
                                                  help_text="Intermittent: with availability allowance")
    requires_worker_confirmation = models.BooleanField(default=False)
    requires_declared_availability = models.BooleanField(default=False)
    call_notice_required = models.BooleanField(default=False, help_text="Preventive communication before each call")
    ruleset = models.ForeignKey(WorkRuleSet, null=True, blank=True, on_delete=models.PROTECT, related_name="contracts")
    terminated = models.BooleanField(default=False)

    class Meta:
        ordering = ["-start_date"]
        constraints = [
            models.CheckConstraint(condition=Q(end_date__isnull=True) | Q(end_date__gte=F("start_date")),
                                   name="employment_dates_ordered"),
        ]

    def covers(self, day) -> bool:
        return not self.terminated and self.start_date <= day and (self.end_date is None or day <= self.end_date)


class WorkerCostVersion(TenantModel):
    """Fully loaded hourly cost (HR/Finance only; used by costing in Sprint 3)."""

    worker = models.ForeignKey(Worker, on_delete=models.PROTECT, related_name="cost_versions")
    valid_from = models.DateField()
    valid_to = models.DateField(null=True, blank=True)
    hourly_cost = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(Decimal("0"))])
    currency = models.CharField(max_length=3, default="EUR")
    contribution_assumptions = models.JSONField(default=dict, blank=True)
    source_ref = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["-valid_from"]


class Qualification(TenantModel):
    class Category(models.TextChoices):
        TRAINING = "training"
        SAFETY = "safety"
        SKILL = "skill"
        FITNESS = "fitness", "Idoneità (solo stato)"

    code = models.CharField(max_length=50)
    name = models.CharField(max_length=200)
    category = models.CharField(max_length=12, choices=Category.choices, default=Category.TRAINING)
    validity_months = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        ordering = ["code"]
        constraints = [models.UniqueConstraint(fields=["organization", "code"], name="uniq_qualification_code")]

    def __str__(self):
        return self.code


class WorkerQualification(TenantModel):
    class Status(models.TextChoices):
        VALID = "valid"
        PENDING = "pending"
        REVOKED = "revoked"

    worker = models.ForeignKey(Worker, on_delete=models.CASCADE, related_name="qualifications")
    qualification = models.ForeignKey(Qualification, on_delete=models.PROTECT, related_name="holders")
    obtained_on = models.DateField(null=True, blank=True)
    expires_on = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.VALID)
    evidence = models.ForeignKey("core.Document", null=True, blank=True, on_delete=models.PROTECT, related_name="+")

    class Meta:
        ordering = ["qualification__code", "-expires_on"]

    def valid_on(self, day) -> bool:
        return self.status == self.Status.VALID and (self.expires_on is None or day <= self.expires_on)


class Availability(TenantModel):
    class Kind(models.TextChoices):
        AVAILABLE = "available"
        UNAVAILABLE = "unavailable"

    worker = models.ForeignKey(Worker, on_delete=models.CASCADE, related_name="availabilities")
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    kind = models.CharField(max_length=12, choices=Kind.choices, default=Kind.AVAILABLE)
    declared_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["starts_at"]
        constraints = [models.CheckConstraint(condition=Q(ends_at__gt=F("starts_at")), name="availability_ordered")]


class Absence(VersionedModel):
    class Category(models.TextChoices):
        VACATION = "vacation", "Ferie"
        SICK = "sick", "Malattia"
        LEAVE = "leave", "Permesso"
        OTHER = "other", "Altro"

    class Status(models.TextChoices):
        REPORTED = "reported"  # reported by the worker, blocks scheduling immediately
        REQUESTED = "requested"  # e.g. vacation request awaiting HR
        APPROVED = "approved"
        REJECTED = "rejected"
        CANCELLED = "cancelled"

    BLOCKING = {Status.REPORTED, Status.APPROVED}

    worker = models.ForeignKey(Worker, on_delete=models.PROTECT, related_name="absences")
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    category = models.CharField(max_length=10, choices=Category.choices)
    status = models.CharField(max_length=10, choices=Status.choices)
    restricted_reason = models.TextField(blank=True, help_text="HR only; never a medical diagnosis")
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    decided_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-starts_at"]
        constraints = [models.CheckConstraint(condition=Q(ends_at__gt=F("starts_at")), name="absence_ordered")]


class RuleDerogation(VersionedModel):
    """HR-validated exception to a derogable rule of a validated ruleset."""

    ruleset = models.ForeignKey(WorkRuleSet, on_delete=models.PROTECT, related_name="derogations")
    worker = models.ForeignKey(Worker, on_delete=models.PROTECT, related_name="derogations")
    rule_code = models.CharField(max_length=32)
    value = models.PositiveIntegerField(help_text="Replacement limit (minutes or days)")
    valid_from = models.DateField()
    valid_to = models.DateField()
    reason = models.TextField()
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    revoked = models.BooleanField(default=False)

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(valid_to__gte=F("valid_from")), name="derogation_dates_ordered")]


class RuleCheck(TenantModel):
    """Decision log of a rule evaluation (HR-02). Never updated."""

    worker = models.ForeignKey(Worker, on_delete=models.PROTECT, related_name="rule_checks")
    ruleset = models.ForeignKey(WorkRuleSet, null=True, on_delete=models.PROTECT, related_name="+")
    ruleset_version = models.PositiveIntegerField(null=True)
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    context = models.CharField(max_length=64)
    passed = models.BooleanField()
    results = models.JSONField(default=list)
    checked_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-created_at"]


class SiteTravelTime(TenantModel):
    """Travel minutes between two sites, valid in both directions."""

    site_a = models.ForeignKey("crm.Site", on_delete=models.CASCADE, related_name="+")
    site_b = models.ForeignKey("crm.Site", on_delete=models.CASCADE, related_name="+")
    minutes = models.PositiveIntegerField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["site_a", "site_b"], name="uniq_site_pair")]
