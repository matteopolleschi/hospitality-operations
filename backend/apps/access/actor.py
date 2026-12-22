import uuid
from dataclasses import dataclass, field

from django.conf import settings
from rest_framework import exceptions

from apps.core import rls
from apps.core.errors import DomainError, ErrorCode
from apps.core.models import Organization

from . import mfa
from .models import Membership
from .roles import INTERNAL_ROLES, PRIVILEGED_ROLES, Role


@dataclass(frozen=True)
class Actor:
    user: object
    organization: Organization
    roles: frozenset
    hotel_client_id: uuid.UUID | None = None
    hotel_site_ids: frozenset = field(default_factory=frozenset)

    def has(self, *roles) -> bool:
        return bool(self.roles & set(roles))

    @property
    def is_internal(self) -> bool:
        return bool(self.roles & INTERNAL_ROLES)

    @property
    def is_hotel(self) -> bool:
        return Role.HOTEL in self.roles and not self.is_internal


def resolve_actor(request) -> Actor:
    cached = getattr(request, "_actor", None)
    if cached is not None:
        return cached
    user = request.user
    if not user or not user.is_authenticated:
        raise exceptions.NotAuthenticated()

    qs = Membership.objects.filter(user=user, active=True, organization__active=True).select_related("organization")
    org_header = request.headers.get("X-Organization-ID")
    if org_header:
        try:
            qs = qs.filter(organization_id=uuid.UUID(org_header))
        except ValueError:
            raise DomainError(ErrorCode.VALIDATION_ERROR, "Invalid X-Organization-ID header.")
    memberships = list(qs.prefetch_related("sites"))
    if not memberships:
        raise exceptions.PermissionDenied("No active membership for this organization.")
    if len({m.organization_id for m in memberships}) > 1:
        raise DomainError(ErrorCode.ORGANIZATION_REQUIRED, "Select an organization with the X-Organization-ID header.")

    roles = frozenset(m.role for m in memberships)
    if settings.MFA_ENFORCED and roles & PRIVILEGED_ROLES and not mfa.is_verified(request):
        raise DomainError("MFA_REQUIRED", "A second factor is required.", status_code=403)

    hotel = next((m for m in memberships if m.role == Role.HOTEL), None)
    actor = Actor(
        user=user,
        organization=memberships[0].organization,
        roles=roles,
        hotel_client_id=hotel.client_id if hotel else None,
        hotel_site_ids=frozenset(s.pk for s in hotel.sites.all()) if hotel else frozenset(),
    )
    request._actor = actor
    rls.set_organization(actor.organization.pk)
    return actor
