from decimal import Decimal

from django.core.validators import MaxValueValidator, MinValueValidator, RegexValidator
from django.db import models

from apps.core.models import TenantModel, VersionedModel

code_validator = RegexValidator(r"^[A-Z0-9_]{2,50}$", "Use uppercase letters, digits and underscores.")


class Service(VersionedModel):
    """Configurable service catalog entry (ServiceCatalog in the specification)."""

    class Category(models.TextChoices):
        HOUSEKEEPING = "housekeeping", "Housekeeping"
        LAUNDRY = "laundry", "Lavanderia"
        COMMON_AREAS = "common_areas", "Aree comuni"
        BREAKFAST = "breakfast", "Colazioni"

    class Unit(models.TextChoices):
        ROOM = "room", "Camera"
        KG = "kg", "Kg"
        HOUR = "hour", "Ora"
        SQM = "sqm", "Metro quadro"
        COVER = "cover", "Coperto"
        ITEM = "item", "Pezzo"

    code = models.CharField(max_length=50, validators=[code_validator])
    name = models.CharField(max_length=200)
    category = models.CharField(max_length=32, choices=Category.choices, default=Category.HOUSEKEEPING)
    unit = models.CharField(max_length=16, choices=Unit.choices, default=Unit.ROOM)
    standard_minutes = models.PositiveIntegerField(help_text="Standard execution minutes per unit")
    checklist_template_ref = models.CharField(max_length=100, blank=True)
    required_qualifications = models.ManyToManyField("workforce.Qualification", blank=True, related_name="services")
    active = models.BooleanField(default=True)

    class Meta:
        db_table = "catalog_service"
        ordering = ["code"]
        constraints = [models.UniqueConstraint(fields=["organization", "code"], name="uniq_service_code_per_org")]

    def __str__(self):
        return self.code

    def minutes_for(self, variant_code: str) -> int:
        if variant_code:
            variant = self.variants.filter(code=variant_code).first()
            if variant and variant.standard_minutes is not None:
                return variant.standard_minutes
        return self.standard_minutes


class ServiceVariant(TenantModel):
    service = models.ForeignKey(Service, on_delete=models.CASCADE, related_name="variants")
    code = models.CharField(max_length=50, validators=[code_validator])
    name = models.CharField(max_length=200, blank=True)
    standard_minutes = models.PositiveIntegerField(null=True, blank=True, help_text="Overrides the service minutes")
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["code"]
        constraints = [models.UniqueConstraint(fields=["service", "code"], name="uniq_variant_per_service")]

    def __str__(self):
        return f"{self.service.code}/{self.code}"


class SLA(TenantModel):
    service = models.ForeignKey(Service, on_delete=models.CASCADE, related_name="slas")
    name = models.CharField(max_length=200)
    acceptance_window_hours = models.PositiveIntegerField(default=24)
    quality_target_pct = models.DecimalField(
        max_digits=5, decimal_places=2, default=95, validators=[MinValueValidator(Decimal("0")), MaxValueValidator(Decimal("100"))]
    )
    notes = models.TextField(blank=True)

    class Meta:
        verbose_name = "SLA"
        ordering = ["name"]
