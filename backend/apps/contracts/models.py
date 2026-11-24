from decimal import Decimal

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import F, Q

from apps.core.models import TenantModel, VersionedModel


class Contract(VersionedModel):
    """Contract header for one client site. Terms live in ContractVersion."""

    client = models.ForeignKey("crm.Client", on_delete=models.PROTECT, related_name="contracts")
    site = models.ForeignKey("crm.Site", on_delete=models.PROTECT, related_name="contracts")
    reference = models.CharField(max_length=64)
    source_quote = models.ForeignKey("crm.Quote", null=True, blank=True, on_delete=models.SET_NULL, related_name="contracts")

    class Meta:
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(fields=["organization", "reference"], name="uniq_contract_reference")]

    def __str__(self):
        return self.reference


class ContractVersion(VersionedModel):
    class Status(models.TextChoices):
        DRAFT = "draft"
        APPROVED = "approved"
        ACTIVE = "active"
        SUSPENDED = "suspended"
        ENDED = "ended"

    EDITABLE = {Status.DRAFT}
    IN_FORCE = {Status.ACTIVE, Status.SUSPENDED}

    contract = models.ForeignKey(Contract, on_delete=models.PROTECT, related_name="versions")
    number = models.PositiveIntegerField()
    amends = models.OneToOneField("self", null=True, blank=True, on_delete=models.PROTECT, related_name="amended_by")
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.DRAFT, db_index=True)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                              related_name="+", help_text="Daphne account responsible")
    valid_from = models.DateField(null=True, blank=True)
    valid_to = models.DateField(null=True, blank=True, help_text="Inclusive; empty = open-ended")
    minimum_charge = models.DecimalField(max_digits=12, decimal_places=2, default=0, validators=[MinValueValidator(Decimal("0"))],
                                         help_text="Monthly minimum, billed as a differential line")
    payment_terms_days = models.PositiveIntegerField(default=30)
    cutoff_hours = models.PositiveIntegerField(default=24, help_text="Hours before service day start (site time)")
    late_change_penalty_pct = models.DecimalField(
        max_digits=5, decimal_places=2, default=0, validators=[MinValueValidator(Decimal("0")), MaxValueValidator(Decimal("100"))]
    )
    signature_ref = models.CharField(max_length=255, blank=True)
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    approved_at = models.DateTimeField(null=True, blank=True)
    activated_at = models.DateTimeField(null=True, blank=True)
    status_reason = models.TextField(blank=True)

    class Meta:
        ordering = ["contract", "number"]
        constraints = [
            models.UniqueConstraint(fields=["contract", "number"], name="uniq_contract_version_number"),
            models.CheckConstraint(
                condition=Q(valid_to__isnull=True) | Q(valid_from__isnull=True) | Q(valid_to__gte=F("valid_from")),
                name="contract_version_dates_ordered",
            ),
        ]

    def __str__(self):
        return f"{self.contract.reference} v{self.number}"

    def covers(self, day) -> bool:
        return (self.valid_from is None or self.valid_from <= day) and (self.valid_to is None or day <= self.valid_to)


class ContractAttachment(TenantModel):
    class Kind(models.TextChoices):
        SLA = "sla"
        SIGNED_CONTRACT = "signed_contract"
        PRICE_LIST = "price_list"
        OTHER = "other"

    contract_version = models.ForeignKey(ContractVersion, on_delete=models.PROTECT, related_name="attachments")
    document = models.ForeignKey("core.Document", on_delete=models.PROTECT, related_name="+")
    kind = models.CharField(max_length=32, choices=Kind.choices)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["contract_version", "document"], name="uniq_attachment_per_version"),
        ]


class RateCardLine(TenantModel):
    """Price for a service/variant inside a contract version.

    Empty valid_from/valid_to inherit the bounds of the contract version.
    Effective ranges for the same service+variant may not overlap.
    """

    contract_version = models.ForeignKey(ContractVersion, on_delete=models.PROTECT, related_name="rate_lines")
    service = models.ForeignKey("catalog.Service", on_delete=models.PROTECT, related_name="+")
    variant = models.CharField(max_length=50, blank=True, help_text="Empty = applies to any variant")
    valid_from = models.DateField(null=True, blank=True)
    valid_to = models.DateField(null=True, blank=True)
    amount = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(Decimal("0"))])
    vat_rule = models.CharField(max_length=32, blank=True, help_text="VAT code validated by fiscal advisor")

    class Meta:
        ordering = ["service__code", "variant", "valid_from"]
        constraints = [
            models.CheckConstraint(
                condition=Q(valid_to__isnull=True) | Q(valid_from__isnull=True) | Q(valid_to__gte=F("valid_from")),
                name="rate_line_dates_ordered",
            ),
        ]

    def effective_range(self):
        cv = self.contract_version
        return (self.valid_from or cv.valid_from, self.valid_to or cv.valid_to)
