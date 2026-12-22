from django.conf import settings
from django.db import models
from django.db.models import Q

from apps.core.models import Organization, TimeStampedModel

from .roles import Role


class Membership(TimeStampedModel):
    """Grants a user a role inside an organization.

    Hotel memberships are bound to one client and optionally restricted to a
    subset of its sites (empty = all sites of the client).
    """

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="memberships")
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="memberships")
    role = models.CharField(max_length=32, choices=Role.choices)
    client = models.ForeignKey("crm.Client", null=True, blank=True, on_delete=models.PROTECT, related_name="memberships")
    sites = models.ManyToManyField("crm.Site", blank=True, related_name="memberships")
    active = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "organization", "role"], name="uniq_user_org_role"),
            models.CheckConstraint(
                condition=~Q(role=Role.HOTEL) | Q(client__isnull=False),
                name="hotel_membership_requires_client",
            ),
        ]

    def __str__(self):
        return f"{self.user} · {self.organization} · {self.role}"


class MfaDevice(TimeStampedModel):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="mfa_device")
    salt = models.CharField(max_length=64)
    confirmed = models.BooleanField(default=False)
    last_step = models.BigIntegerField(null=True, blank=True)
    recovery_hashes = models.JSONField(default=list, blank=True)
