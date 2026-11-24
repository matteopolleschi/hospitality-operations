from rest_framework import mixins, serializers
from rest_framework.decorators import action
from rest_framework.response import Response

from apps.access.api import TenantViewSet
from apps.access.roles import Role
from apps.core.errors import DomainError, ErrorCode
from apps.core.idempotency import idempotent
from apps.core.versioning import require_version

from . import services
from .models import ChangeRequest, ServiceOrder
from .serializers import (ChangeRequestInputSerializer, ChangeRequestSerializer, OrderCreateSerializer,
                          ServiceOrderSerializer)

MANAGERS = {Role.ADMIN, Role.COORDINATOR}
READERS = MANAGERS | {Role.HOTEL, Role.SALES, Role.FINANCE, Role.TEAM_LEAD}


class ReasonSerializer(serializers.Serializer):
    reason = serializers.CharField(required=False, allow_blank=True, default="")


class ServiceOrderViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, TenantViewSet):
    queryset = ServiceOrder.objects.select_related("site", "client").prefetch_related("lines__service")
    serializer_class = ServiceOrderSerializer
    client_field = "client"
    site_field = "site"
    action_roles = {
        "list": READERS, "retrieve": READERS,
        "create": MANAGERS | {Role.HOTEL}, "submit": MANAGERS | {Role.HOTEL},
        "cancel": MANAGERS | {Role.HOTEL}, "change_requests": MANAGERS | {Role.HOTEL},
        "accept": MANAGERS, "reject": MANAGERS,
    }

    def get_queryset(self):
        qs = super().get_queryset()
        params = self.request.query_params
        if params.get("service_date"):
            qs = qs.filter(service_date=params["service_date"])
        if params.get("site_id"):
            qs = qs.filter(site_id=params["site_id"])
        if params.get("status"):
            qs = qs.filter(status=params["status"])
        return qs

    def _out(self, order, status=200):
        order = self.get_queryset().get(pk=order.pk)
        return Response(ServiceOrderSerializer(order).data, status=status)

    @idempotent("order.create")
    def create(self, request, *args, **kwargs):
        forbidden = services.find_forbidden_keys(request.data)
        if forbidden:
            raise DomainError(
                ErrorCode.FORBIDDEN_FIELD,
                "Orders describe results; workers and shifts are assigned only by Daphne.",
                fields={k: ["not allowed"] for k in forbidden}, status_code=403,
            )
        serializer = OrderCreateSerializer(data=request.data, context=self.get_serializer_context())
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        order = services.create_order(self.actor, **data)
        return self._out(order, status=201)

    @action(detail=True, methods=["post"])
    @idempotent("order.submit")
    def submit(self, request, pk=None):
        return self._out(services.submit_order(self.actor, self.get_object(), expected_version=require_version(request)))

    @action(detail=True, methods=["post"])
    @idempotent("order.accept")
    def accept(self, request, pk=None):
        return self._out(services.accept_order(self.actor, self.get_object(), expected_version=require_version(request)))

    @action(detail=True, methods=["post"])
    @idempotent("order.reject")
    def reject(self, request, pk=None):
        data = ReasonSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        return self._out(services.reject_order(self.actor, self.get_object(), expected_version=require_version(request),
                                               reason=data.validated_data["reason"]))

    @action(detail=True, methods=["post"])
    @idempotent("order.cancel")
    def cancel(self, request, pk=None):
        data = ReasonSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        return self._out(services.cancel_order(self.actor, self.get_object(), expected_version=require_version(request),
                                               reason=data.validated_data["reason"]))

    @action(detail=True, methods=["post"], url_path="change-requests")
    @idempotent("order.change_request")
    def change_requests(self, request, pk=None):
        data = ChangeRequestInputSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        cr = services.request_change(self.actor, self.get_object(), **data.validated_data)
        return Response(ChangeRequestSerializer(cr).data, status=201)


class DecisionSerializer(serializers.Serializer):
    reason = serializers.CharField(required=False, allow_blank=True, default="")


class ChangeRequestViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, TenantViewSet):
    queryset = ChangeRequest.objects.select_related("order")
    serializer_class = ChangeRequestSerializer
    client_field = "order__client"
    site_field = "order__site"
    action_roles = {"list": READERS, "retrieve": READERS, "approve": MANAGERS, "reject": MANAGERS}

    def get_queryset(self):
        qs = super().get_queryset()
        if self.request.query_params.get("status"):
            qs = qs.filter(status=self.request.query_params["status"])
        return qs

    def _decide(self, request, approve):
        data = DecisionSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        cr = services.decide_change(self.actor, self.get_object(), approve=approve,
                                    expected_version=require_version(request), reason=data.validated_data["reason"])
        return Response(ChangeRequestSerializer(cr).data)

    @action(detail=True, methods=["post"])
    @idempotent("change_request.approve")
    def approve(self, request, pk=None):
        return self._decide(request, True)

    @action(detail=True, methods=["post"])
    @idempotent("change_request.reject")
    def reject(self, request, pk=None):
        return self._decide(request, False)
