from decimal import Decimal

import uuid
from zoneinfo import available_timezones

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q

from apps.core.models import TenantModel, VersionedModel


def validate_timezone(value):
    if value not in available_timezones():
        raise ValidationError(f"Unknown timezone: {value}")


class Client(VersionedModel):
    legal_name = models.CharField(max_length=255)
    tax_id = models.CharField(max_length=32, blank=True)
    billing_profile = models.JSONField(default=dict, blank=True, help_text="PEC, SDI code, billing address…")
    credit_limit = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True,
                                       validators=[MinValueValidator(Decimal("0"))])
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["legal_name"]
        constraints = [
            models.UniqueConstraint(fields=["organization", "tax_id"], condition=~Q(tax_id=""),
                                    name="uniq_client_tax_id_per_org"),
        ]

    def __str__(self):
        return self.legal_name


class Site(VersionedModel):
    client = models.ForeignKey(Client, on_delete=models.PROTECT, related_name="sites")
    name = models.CharField(max_length=255)
    address = models.TextField(blank=True)
    timezone = models.CharField(max_length=64, default=settings.DEFAULT_SITE_TIMEZONE, validators=[validate_timezone])
    default_buffer_pct = models.DecimalField(max_digits=5, decimal_places=2, default=10,
                                             validators=[MinValueValidator(Decimal("0"))])
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class Lead(VersionedModel):
    class Stage(models.TextChoices):
        NEW = "new"
        CONTACTED = "contacted"
        QUALIFIED = "qualified"
        PROPOSAL = "proposal"
        WON = "won"
        LOST = "lost"

    QUALIFIED_STAGES = {Stage.QUALIFIED, Stage.PROPOSAL, Stage.WON}
    TERMINAL_STAGES = {Stage.WON, Stage.LOST}

    company_name = models.CharField(max_length=255)
    client = models.ForeignKey(Client, null=True, blank=True, on_delete=models.PROTECT, related_name="leads")
    site = models.ForeignKey(Site, null=True, blank=True, on_delete=models.PROTECT, related_name="leads")
    stage = models.CharField(max_length=16, choices=Stage.choices, default=Stage.NEW)
    expected_monthly_volume = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True,
                                                  validators=[MinValueValidator(Decimal("0"))])
    source = models.CharField(max_length=64, blank=True, help_text="e.g. 'apl_partner' for partner leads")
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at"]


class LeadStageChange(TenantModel):
    lead = models.ForeignKey(Lead, on_delete=models.CASCADE, related_name="stage_history")
    from_stage = models.CharField(max_length=16)
    to_stage = models.CharField(max_length=16)
    changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    reason = models.TextField(blank=True)

    class Meta:
        ordering = ["created_at"]


class Quote(VersionedModel):
    class Status(models.TextChoices):
        DRAFT = "draft"
        SENT = "sent"
        ACCEPTED = "accepted"
        REJECTED = "rejected"
        EXPIRED = "expired"
        SUPERSEDED = "superseded"  # replaced by a newer revision

    client = models.ForeignKey(Client, on_delete=models.PROTECT, related_name="quotes")
    site = models.ForeignKey(Site, on_delete=models.PROTECT, related_name="quotes")
    lead = models.ForeignKey(Lead, null=True, blank=True, on_delete=models.SET_NULL, related_name="quotes")
    quote_group = models.UUIDField(default=uuid.uuid4, db_index=True, help_text="Shared by all revisions")
    revision = models.PositiveIntegerField(default=1)
    supersedes = models.OneToOneField("self", null=True, blank=True, on_delete=models.PROTECT, related_name="superseded_by")
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.DRAFT)
    valid_until = models.DateField()
    sent_at = models.DateTimeField(null=True, blank=True)
    decided_at = models.DateTimeField(null=True, blank=True)
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    decision_reason = models.TextField(blank=True)
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(fields=["quote_group", "revision"], name="uniq_quote_revision")]


class QuoteLine(TenantModel):
    quote = models.ForeignKey(Quote, on_delete=models.CASCADE, related_name="lines")
    service = models.ForeignKey("catalog.Service", on_delete=models.PROTECT, related_name="+")
    variant = models.CharField(max_length=50, blank=True)
    expected_qty = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(Decimal("0"))])
    unit_price = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(Decimal("0"))])
    estimated_unit_cost = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(Decimal("0"))])
    standard_minutes = models.PositiveIntegerField(null=True, blank=True, help_text="Frozen when the quote is sent")

    class Meta:
        ordering = ["created_at"]
