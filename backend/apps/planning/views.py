from decimal import Decimal

from dataclasses import asdict

from rest_framework import serializers
from rest_framework.response import Response

from apps.access.api import TenantRelatedField, TenantViewSet
from apps.access.roles import Role
from apps.crm.models import Site
from apps.orders.models import OrderLine, ServiceOrder

from .capacity import DemandItem, estimate

PLANNED_STATUSES = [ServiceOrder.Status.ACCEPTED, ServiceOrder.Status.PLANNED]


class CapacityRequestSerializer(serializers.Serializer):
    site_id = TenantRelatedField(model=Site, source="site", pk_field=serializers.UUIDField())
    service_date = serializers.DateField()
    buffer_pct = serializers.DecimalField(max_digits=5, decimal_places=2, min_value=Decimal("0"), required=False)
    transfer_minutes = serializers.IntegerField(min_value=0, default=0)
    available_minutes = serializers.ListField(child=serializers.IntegerField(min_value=0), default=list,
                                              help_text="Available minutes per person (until availability is modelled)")
    include_submitted = serializers.BooleanField(default=False)


class CapacityEstimateViewSet(TenantViewSet):
    """POST /planning/capacity-estimates — demand vs capacity for a site and day."""

    action_roles = {"create": {Role.ADMIN, Role.COORDINATOR}}
    serializer_class = CapacityRequestSerializer

    def create(self, request):
        data = CapacityRequestSerializer(data=request.data, context=self.get_serializer_context())
        data.is_valid(raise_exception=True)
        v = data.validated_data
        site = v["site"]
        statuses = PLANNED_STATUSES + ([ServiceOrder.Status.SUBMITTED] if v["include_submitted"] else [])
        lines = (
            OrderLine.objects.filter(
                organization=self.actor.organization, order__site=site, order__service_date=v["service_date"],
                order__status__in=statuses, status=OrderLine.Status.ACTIVE,
            ).select_related("service")
        )
        demand = [
            DemandItem(l.service.code, l.variant, l.quantity, l.standard_minutes or l.service.minutes_for(l.variant))
            for l in lines
        ]
        result = estimate(
            demand,
            buffer_pct=v.get("buffer_pct", site.default_buffer_pct),
            transfer_minutes=v["transfer_minutes"],
            available_minutes=v["available_minutes"],
        )
        body = asdict(result)
        body["buffer_pct"] = str(result.buffer_pct)
        body["coverage_pct"] = str(result.coverage_pct)
        body.update({
            "site_id": str(site.pk), "service_date": v["service_date"].isoformat(), "has_gap": result.has_gap,
            "status": "CAPACITY_GAP" if result.has_gap else "COVERED",
            "note": "Copertura teorica: non garantisce la fattibilità di tutte le finestre di servizio.",
        })
        return Response(body)
