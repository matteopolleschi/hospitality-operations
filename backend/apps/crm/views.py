from django.db import transaction
from rest_framework import mixins, serializers
from rest_framework.decorators import action
from rest_framework.response import Response

from apps.access.api import TenantViewSet
from apps.access.roles import Role
from apps.core import audit
from apps.core.idempotency import idempotent
from apps.core.versioning import check_version, require_version

from . import services
from .models import Client, Lead, Quote, Site
from .serializers import ClientSerializer, HotelClientSerializer, LeadSerializer, QuoteSerializer, SiteSerializer

CRM_WRITERS = {Role.ADMIN, Role.SALES}
OPS_READERS = {Role.ADMIN, Role.SALES, Role.COORDINATOR, Role.FINANCE, Role.TEAM_LEAD, Role.HR}


class VersionedUpdateMixin(mixins.UpdateModelMixin):
    audit_event = ""

    @transaction.atomic
    def perform_update(self, serializer):
        model = serializer.instance.__class__
        locked = model.objects.select_for_update().get(pk=serializer.instance.pk)
        check_version(locked, require_version(self.request))
        serializer.instance = locked
        obj = serializer.save(version=locked.version + 1)
        audit.record(self.audit_event, actor=self.actor, obj=obj, data={"fields": sorted(self.request.data.keys())})


class ClientViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, mixins.CreateModelMixin,
                    VersionedUpdateMixin, TenantViewSet):
    queryset = Client.objects.all()
    client_field = "id"
    audit_event = "client.updated"
    action_roles = {
        "list": OPS_READERS | {Role.HOTEL}, "retrieve": OPS_READERS | {Role.HOTEL},
        "create": CRM_WRITERS, "update": CRM_WRITERS, "partial_update": CRM_WRITERS,
    }

    def get_serializer_class(self):
        if getattr(self, "swagger_fake_view", False):
            return ClientSerializer
        return HotelClientSerializer if self.actor.is_hotel else ClientSerializer

    def perform_create(self, serializer):
        obj = serializer.save(organization=self.actor.organization)
        audit.record("client.created", actor=self.actor, obj=obj)


class SiteViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, mixins.CreateModelMixin,
                  VersionedUpdateMixin, TenantViewSet):
    queryset = Site.objects.select_related("client")
    serializer_class = SiteSerializer
    client_field = "client"
    site_field = "id"
    audit_event = "site.updated"
    action_roles = {
        "list": OPS_READERS | {Role.HOTEL}, "retrieve": OPS_READERS | {Role.HOTEL},
        "create": CRM_WRITERS, "update": CRM_WRITERS, "partial_update": CRM_WRITERS,
    }

    def perform_create(self, serializer):
        obj = serializer.save(organization=self.actor.organization)
        audit.record("site.created", actor=self.actor, obj=obj)


class StageChangeSerializer(serializers.Serializer):
    stage = serializers.ChoiceField(choices=Lead.Stage.choices)
    reason = serializers.CharField(required=False, allow_blank=True)


class LeadViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, mixins.CreateModelMixin,
                  VersionedUpdateMixin, TenantViewSet):
    queryset = Lead.objects.prefetch_related("stage_history")
    serializer_class = LeadSerializer
    audit_event = "lead.updated"
    action_roles = {k: CRM_WRITERS for k in ["list", "retrieve", "create", "update", "partial_update", "change_stage"]}

    def perform_create(self, serializer):
        obj = serializer.save(organization=self.actor.organization, owner=self.actor.user)
        audit.record("lead.created", actor=self.actor, obj=obj)

    @action(detail=True, methods=["post"], url_path="change-stage")
    def change_stage(self, request, pk=None):
        data = StageChangeSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        lead = services.change_lead_stage(
            self.actor, self.get_object(), data.validated_data["stage"],
            expected_version=require_version(request), reason=data.validated_data.get("reason", ""),
        )
        lead.refresh_from_db()
        return Response(LeadSerializer(lead, context=self.get_serializer_context()).data)


class ReasonSerializer(serializers.Serializer):
    reason = serializers.CharField(required=False, allow_blank=True, default="")


class QuoteViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, mixins.CreateModelMixin,
                   mixins.UpdateModelMixin, TenantViewSet):
    queryset = Quote.objects.select_related("client", "site").prefetch_related("lines")
    serializer_class = QuoteSerializer
    client_field = "client"
    site_field = "site"
    action_roles = {
        "list": CRM_WRITERS | {Role.HOTEL}, "retrieve": CRM_WRITERS | {Role.HOTEL},
        "create": CRM_WRITERS, "update": CRM_WRITERS, "partial_update": CRM_WRITERS,
        "send": CRM_WRITERS, "revise": CRM_WRITERS,
        "accept": CRM_WRITERS | {Role.HOTEL}, "reject": CRM_WRITERS | {Role.HOTEL},
    }

    def get_queryset(self):
        qs = super().get_queryset()
        if not getattr(self, "swagger_fake_view", False) and self.actor.is_hotel:  # hotels never see internal drafts
            qs = qs.exclude(status__in=[Quote.Status.DRAFT, Quote.Status.SUPERSEDED])
        return qs

    def _out(self, quote, status=200):
        quote = self.get_queryset().model.objects.prefetch_related("lines").get(pk=quote.pk)
        return Response(QuoteSerializer(quote, context=self.get_serializer_context()).data, status=status)

    def perform_create(self, serializer):
        quote = serializer.save(organization=self.actor.organization)
        audit.record("quote.created", actor=self.actor, obj=quote)

    @transaction.atomic
    def perform_update(self, serializer):
        locked = Quote.objects.select_for_update().get(pk=serializer.instance.pk)
        check_version(locked, require_version(self.request))
        serializer.instance = locked
        quote = serializer.save()
        audit.record("quote.updated", actor=self.actor, obj=quote)

    @action(detail=True, methods=["post"])
    @idempotent("quote.send")
    def send(self, request, pk=None):
        quote = services.send_quote(self.actor, self.get_object(), expected_version=require_version(request))
        return self._out(quote)

    @action(detail=True, methods=["post"])
    @idempotent("quote.accept")
    def accept(self, request, pk=None):
        quote, contract = services.accept_quote(self.actor, self.get_object(), expected_version=require_version(request))
        response = self._out(quote)
        response.data["contract_id"] = str(contract.pk)
        return response

    @action(detail=True, methods=["post"])
    @idempotent("quote.reject")
    def reject(self, request, pk=None):
        data = ReasonSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        quote = services.reject_quote(self.actor, self.get_object(), expected_version=require_version(request),
                                      reason=data.validated_data["reason"])
        return self._out(quote)

    @action(detail=True, methods=["post"])
    @idempotent("quote.revise")
    def revise(self, request, pk=None):
        new = services.revise_quote(self.actor, self.get_object(), expected_version=require_version(request))
        return self._out(new, status=201)
