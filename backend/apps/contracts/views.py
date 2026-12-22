from rest_framework import mixins, serializers
from rest_framework.decorators import action
from rest_framework.response import Response

from apps.access.api import TenantViewSet
from apps.access.roles import Role
from apps.core import audit
from apps.core.db import lock_row
from apps.core.idempotency import idempotent
from apps.core.versioning import require_version

from . import services
from .models import Contract, ContractVersion, RateCardLine
from .serializers import (
    AttachmentSerializer,
    ContractSerializer,
    ContractVersionSerializer,
    RateCardLineSerializer,
)

READERS = {Role.ADMIN, Role.SALES, Role.COORDINATOR, Role.FINANCE, Role.HOTEL}
MANAGERS = {Role.ADMIN, Role.SALES}


class ContractViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, mixins.CreateModelMixin, TenantViewSet):
    queryset = Contract.objects.select_related("client", "site")
    serializer_class = ContractSerializer
    client_field = "client"
    site_field = "site"
    action_roles = {"list": READERS, "retrieve": READERS, "create": MANAGERS, "amendments": {Role.ADMIN}}

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        version_fields = data.pop("initial_version", {}) or {}
        version_fields.pop("rate_lines", None)
        version_fields.pop("attachments", None)
        contract = services.create_contract(self.actor, **data, **version_fields)
        return Response(self.get_serializer(contract).data, status=201)

    @action(detail=True, methods=["post"])
    @idempotent("contract.amend")
    def amendments(self, request, pk=None):
        version = services.create_amendment(self.actor, self.get_object())
        return Response(ContractVersionSerializer(version, context=self.get_serializer_context()).data, status=201)


class StatusChangeSerializer(serializers.Serializer):
    reason = serializers.CharField()
    end_date = serializers.DateField(required=False)


class ContractVersionViewSet(mixins.RetrieveModelMixin, mixins.UpdateModelMixin, TenantViewSet):
    """Lifecycle of a contract version. The spec's POST /contracts/{id}/activate
    maps to POST /contract-versions/{id}/activate (a contract may have amendments)."""

    queryset = ContractVersion.objects.select_related("contract").prefetch_related("rate_lines__service", "attachments")
    serializer_class = ContractVersionSerializer
    client_field = "contract__client"
    site_field = "contract__site"
    action_roles = {
        "retrieve": READERS - {Role.HOTEL},
        "update": MANAGERS, "partial_update": MANAGERS,
        "rate_lines": MANAGERS, "attachments": MANAGERS,
        "approve": {Role.ADMIN}, "activate": {Role.ADMIN},
        "suspend": {Role.ADMIN}, "resume": {Role.ADMIN}, "end": {Role.ADMIN},
    }

    def _out(self, version, status=200):
        version = self.get_queryset().get(pk=version.pk)
        return Response(ContractVersionSerializer(version, context=self.get_serializer_context()).data, status=status)

    def update(self, request, *args, **kwargs):
        from django.db import transaction

        partial = kwargs.pop("partial", False)
        with transaction.atomic():
            current = self.get_object()
            services.ensure_editable(current)
            serializer = self.get_serializer(current, data=request.data, partial=partial)
            serializer.is_valid(raise_exception=True)
            # Validate the new bounds against existing rates before any write (no rollback on D1).
            preview = ContractVersion(**{f.attname: getattr(current, f.attname) for f in ContractVersion._meta.concrete_fields})
            for k, v in serializer.validated_data.items():
                setattr(preview, k, v)
            for line in current.rate_lines.all():
                services._check_line_within_version(preview, line)
            version = lock_row(ContractVersion, current.pk, expected_version=require_version(request))
            services.ensure_editable(version)
            serializer.instance = version
            version.bump_version()
            version = serializer.save(version=version.version)
            audit.record("contract.version_updated", actor=self.actor, obj=version,
                         data={"fields": sorted(request.data.keys())})
        return self._out(version)

    @action(detail=True, methods=["post"], url_path="rate-lines")
    def rate_lines(self, request, pk=None):
        version = self.get_object()
        serializer = RateCardLineSerializer(data=request.data, context=self.get_serializer_context())
        serializer.is_valid(raise_exception=True)
        line = services.save_rate_line(self.actor, version, RateCardLine(**serializer.validated_data))
        return Response(RateCardLineSerializer(line, context=self.get_serializer_context()).data, status=201)

    @action(detail=True, methods=["post"])
    def attachments(self, request, pk=None):
        serializer = AttachmentSerializer(data=request.data, context=self.get_serializer_context())
        serializer.is_valid(raise_exception=True)
        att = services.attach_document(self.actor, self.get_object(), serializer.validated_data["document"],
                                       serializer.validated_data["kind"])
        return Response(AttachmentSerializer(att, context=self.get_serializer_context()).data, status=201)

    @action(detail=True, methods=["post"])
    @idempotent("contract.approve")
    def approve(self, request, pk=None):
        return self._out(services.approve_version(self.actor, self.get_object(), expected_version=require_version(request)))

    @action(detail=True, methods=["post"])
    @idempotent("contract.activate")
    def activate(self, request, pk=None):
        return self._out(services.activate_version(self.actor, self.get_object(), expected_version=require_version(request)))

    def _status(self, request, target):
        data = StatusChangeSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        version = services.change_status(self.actor, self.get_object(), target, expected_version=require_version(request),
                                         reason=data.validated_data["reason"],
                                         end_date=data.validated_data.get("end_date"))
        return self._out(version)

    @action(detail=True, methods=["post"])
    def suspend(self, request, pk=None):
        return self._status(request, ContractVersion.Status.SUSPENDED)

    @action(detail=True, methods=["post"])
    def resume(self, request, pk=None):
        return self._status(request, ContractVersion.Status.ACTIVE)

    @action(detail=True, methods=["post"])
    def end(self, request, pk=None):
        return self._status(request, ContractVersion.Status.ENDED)


class RateCardLineViewSet(mixins.RetrieveModelMixin, mixins.UpdateModelMixin, mixins.DestroyModelMixin, TenantViewSet):
    queryset = RateCardLine.objects.select_related("contract_version", "service")
    serializer_class = RateCardLineSerializer
    client_field = "contract_version__contract__client"
    action_roles = {"retrieve": READERS - {Role.HOTEL}, "update": MANAGERS, "partial_update": MANAGERS,
                    "destroy": MANAGERS}

    def perform_update(self, serializer):
        line = serializer.instance
        for k, v in serializer.validated_data.items():
            setattr(line, k, v)
        services.save_rate_line(self.actor, line.contract_version, line)

    def perform_destroy(self, instance):
        services.delete_rate_line(self.actor, instance)
