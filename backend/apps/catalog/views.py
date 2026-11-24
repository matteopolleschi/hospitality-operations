from django.db import transaction
from rest_framework import mixins
from rest_framework.decorators import action
from rest_framework.response import Response

from apps.access.api import TenantViewSet
from apps.access.roles import INTERNAL_ROLES, Role
from apps.core import audit
from apps.core.versioning import check_version, require_version

from .models import SLA, Service, ServiceVariant
from .serializers import ServiceSerializer, ServiceVariantSerializer, SLASerializer

READERS = set(INTERNAL_ROLES) | {Role.HOTEL}


class ServiceViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, mixins.CreateModelMixin,
                     mixins.UpdateModelMixin, TenantViewSet):
    queryset = Service.objects.prefetch_related("variants", "slas")
    serializer_class = ServiceSerializer
    action_roles = {
        "list": READERS, "retrieve": READERS,
        "create": {Role.ADMIN}, "update": {Role.ADMIN}, "partial_update": {Role.ADMIN},
        "variants": {Role.ADMIN}, "slas": {Role.ADMIN},
    }

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return Service.objects.none()
        qs = Service.objects.prefetch_related("variants", "slas").filter(organization=self.actor.organization)
        if not self.actor.is_internal:
            qs = qs.filter(active=True) if self.actor.is_hotel else qs.none()
        return qs

    def perform_create(self, serializer):
        service = serializer.save(organization=self.actor.organization)
        audit.record("service.created", actor=self.actor, obj=service)

    @transaction.atomic
    def perform_update(self, serializer):
        locked = Service.objects.select_for_update().get(pk=serializer.instance.pk)
        check_version(locked, require_version(self.request))
        serializer.instance = locked
        service = serializer.save()
        audit.record("service.updated", actor=self.actor, obj=service, data={"fields": sorted(self.request.data.keys())})

    @action(detail=True, methods=["post"])
    def variants(self, request, pk=None):
        service = self.get_object()
        serializer = ServiceVariantSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        variant = ServiceVariant.objects.create(service=service, organization=service.organization, **serializer.validated_data)
        audit.record("service.variant_added", actor=self.actor, obj=service, data={"variant": variant.code})
        return Response(ServiceVariantSerializer(variant).data, status=201)

    @action(detail=True, methods=["post"])
    def slas(self, request, pk=None):
        service = self.get_object()
        serializer = SLASerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        sla = SLA.objects.create(service=service, organization=service.organization, **serializer.validated_data)
        audit.record("service.sla_added", actor=self.actor, obj=service, data={"sla": str(sla.pk)})
        return Response(SLASerializer(sla).data, status=201)
