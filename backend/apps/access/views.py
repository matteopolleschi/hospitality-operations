from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework.decorators import api_view
from rest_framework.response import Response

from .actor import resolve_actor
from .models import Membership


@extend_schema(responses=OpenApiTypes.OBJECT)
@api_view(["GET"])
def me(request):
    actor = resolve_actor(request)
    memberships = Membership.objects.filter(user=request.user, active=True).select_related("organization")
    return Response(
        {
            "username": request.user.username,
            "organization_id": str(actor.organization.id),
            "roles": sorted(actor.roles),
            "hotel_client_id": str(actor.hotel_client_id) if actor.hotel_client_id else None,
            "memberships": [
                {"organization_id": str(m.organization_id), "organization": m.organization.legal_name, "role": m.role}
                for m in memberships
            ],
        }
    )
