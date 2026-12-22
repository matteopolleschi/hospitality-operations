from decimal import Decimal

from django.db import transaction
from rest_framework import mixins, serializers
from rest_framework.decorators import action
from rest_framework.parsers import JSONParser, MultiPartParser
from rest_framework.response import Response

from apps.access.api import TenantRelatedField, TenantViewSet
from apps.access.roles import Role
from apps.catalog.models import Service
from apps.core import audit, outbox
from apps.core.db import lock_row
from apps.core.errors import DomainError, ErrorCode
from apps.core.idempotency import idempotent
from apps.core.models import Document
from apps.core.versioning import require_version
from apps.crm.models import Site
from apps.orders.models import OrderLine, ServiceOrder
from apps.orders.serializers import OrderLineSerializer, ServiceOrderSerializer
from apps.planning.models import Assignment, Shift

from . import services
from .models import (
    ChecklistTemplate,
    Dispute,
    Incident,
    IncidentRestrictedNote,
    Inspection,
    ServiceAcceptance,
    Severity,
    WorkUnit,
)

COORD = {Role.ADMIN, Role.COORDINATOR}
OPS = COORD | {Role.TEAM_LEAD}


class ChecklistItem(serializers.Serializer):
    key = serializers.SlugField(max_length=40)
    label = serializers.CharField(max_length=200)
    required = serializers.BooleanField(default=True)


class ChecklistTemplateSerializer(serializers.ModelSerializer):
    service = TenantRelatedField(model=Service)
    items = ChecklistItem(many=True)

    class Meta:
        model = ChecklistTemplate
        fields = ["id", "code", "number", "name", "service", "items", "active"]
        read_only_fields = ["number", "active"]

    def validate_items(self, value):
        if not value or len({i["key"] for i in value}) != len(value):
            raise serializers.ValidationError("at least one item, with unique keys")
        return [dict(i) for i in value]


class ChecklistTemplateViewSet(mixins.ListModelMixin, TenantViewSet):
    queryset = ChecklistTemplate.objects.all()
    serializer_class = ChecklistTemplateSerializer
    action_roles = {"list": OPS, "create": COORD}

    def create(self, request):
        data = self.body(ChecklistTemplateSerializer)
        org = self.actor.organization
        latest = ChecklistTemplate.objects.filter(organization=org, code=data["code"]).order_by("-number").first()
        row = ChecklistTemplate.objects.create(organization=org, number=latest.number + 1 if latest else 1, **data)
        ChecklistTemplate.objects.filter(organization=org, service=row.service).exclude(pk=row.pk).update(active=False)
        audit.record("checklist.version_created", actor=self.actor, obj=row, data={"number": row.number})
        return Response(self.get_serializer(row).data, status=201)


class WorkUnitSerializer(serializers.ModelSerializer):
    service_code = serializers.CharField(source="order_line.service.code", read_only=True)
    service_name = serializers.CharField(source="order_line.service.name", read_only=True)
    service_date = serializers.DateField(source="order_line.order.service_date", read_only=True)
    checklist = serializers.SerializerMethodField()
    last_note = serializers.SerializerMethodField()

    class Meta:
        model = WorkUnit
        fields = ["id", "order_line", "service_code", "service_name", "service_date", "room_ref", "quantity",
                  "estimated_minutes", "status", "completed_at", "checklist", "last_note", "version"]

    def get_checklist(self, obj) -> list:
        cache = self.context.setdefault("_templates", {})
        sid = obj.order_line.service_id
        if sid not in cache:
            template = services.current_template(obj.order_line.service)
            cache[sid] = template.items if template else []
        return cache[sid]

    def get_last_note(self, obj) -> str:
        inspections = list(obj.inspections.all())
        return inspections[0].notes if inspections and obj.status == WorkUnit.Status.REWORK else ""


class UnitsInput(serializers.Serializer):
    order_line = TenantRelatedField(model=OrderLine)
    room_refs = serializers.ListField(child=serializers.CharField(max_length=20), min_length=1, max_length=500)


class ImportInput(serializers.Serializer):
    order = TenantRelatedField(model=ServiceOrder)
    file = serializers.FileField()


class CompleteInput(serializers.Serializer):
    responses = serializers.DictField(child=serializers.BooleanField(), default=dict)
    anomalies = serializers.CharField(required=False, allow_blank=True, default="", max_length=2000)


class InspectInput(serializers.Serializer):
    outcome = serializers.ChoiceField(choices=Inspection.Outcome.choices)
    severity = serializers.ChoiceField(choices=Severity.choices, required=False, allow_blank=True, default="")
    notes = serializers.CharField(required=False, allow_blank=True, default="", max_length=2000)


class WorkUnitViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, TenantViewSet):
    queryset = WorkUnit.objects.select_related("order_line__service", "order_line__order").prefetch_related("inspections")
    serializer_class = WorkUnitSerializer
    parser_classes = [JSONParser, MultiPartParser]
    READ = OPS | {Role.WORKER}
    action_roles = {"list": READ, "retrieve": READ, "create": COORD, "import_csv": COORD, "complete": READ,
                    "inspections": OPS}

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return self.queryset.none()
        qs = self.queryset.filter(organization=self.actor.organization)
        if not self.actor.has(*COORD):
            if self.actor.has(Role.TEAM_LEAD):  # units of the shifts they supervise
                shifts = Shift.objects.filter(supervisor=self.actor.user)
            else:  # a worker sees the units of their own running shift
                shifts = Shift.objects.filter(assignments__worker__user=self.actor.user,
                                              assignments__status=Assignment.Status.STARTED)
            qs = qs.filter(order_line__in=OrderLine.objects.filter(allocations__shift__in=shifts))
        params = self.request.query_params
        for param, lookup in (("order", "order_line__order"), ("status", "status"),
                              ("service_date", "order_line__order__service_date")):
            if params.get(param):
                qs = qs.filter(**{lookup: params[param]})
        return qs

    def _out(self, unit):
        return Response(self.get_serializer(self.queryset.all().get(pk=unit.pk)).data)

    def create(self, request):
        data = self.body(UnitsInput)
        units = services.create_units(self.actor, data["order_line"], data["room_refs"])
        return Response({"created": len(units)}, status=201)

    @action(detail=False, methods=["post"], url_path="import")
    def import_csv(self, request):
        data = self.body(ImportInput)
        if data["file"].size > 1024 * 1024:
            raise DomainError(ErrorCode.VALIDATION_ERROR, "File too large.", fields={"file": ["max 1 MB"]})
        try:
            text = data["file"].read().decode("utf-8")
        except UnicodeDecodeError as exc:
            raise DomainError(ErrorCode.VALIDATION_ERROR, "Use UTF-8.", fields={"file": ["encoding"]}) from exc
        return Response({"created": services.import_pms_csv(self.actor, data["order"], text)}, status=201)

    @action(detail=True, methods=["post"])
    def complete(self, request, pk=None):
        return self._out(services.complete_unit(self.actor, self.get_object(),
                                                expected_version=require_version(request), **self.body(CompleteInput)))

    @action(detail=True, methods=["post"])
    def inspections(self, request, pk=None):
        return self._out(services.inspect_unit(self.actor, self.get_object(),
                                               expected_version=require_version(request), **self.body(InspectInput)))


class DeliverRow(serializers.Serializer):
    line_id = serializers.UUIDField()
    quantity = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal("0"))


class DeliverInput(serializers.Serializer):
    delivered = DeliverRow(many=True, required=False, default=list)


class AcceptanceSerializer(serializers.ModelSerializer):
    class Meta:
        model = ServiceAcceptance
        fields = ["id", "order_line", "number", "accepted_qty", "rejected_qty", "note", "evidence", "created_at"]


class AcceptanceInput(serializers.Serializer):
    accepted_qty = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal("0"))
    rejected_qty = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal("0"), default=Decimal("0"))
    note = serializers.CharField(required=False, allow_blank=True, default="", max_length=2000)
    evidence = TenantRelatedField(model=Document, required=False, allow_null=True)


class DeliveryViewSet(TenantViewSet):
    """POST /deliveries/{order id}: declares the delivered quantities."""

    queryset = ServiceOrder.objects.all()
    serializer_class = ServiceOrderSerializer
    action_roles = {"declare": COORD}

    @action(detail=True, methods=["post"])
    @idempotent("order.deliver")
    def declare(self, request, pk=None):
        rows = self.body(DeliverInput)["delivered"]
        order = services.deliver_order(self.actor, self.get_object(), expected_version=require_version(request),
                                       delivered=services.parse_quantities(rows))
        return Response(ServiceOrderSerializer(order).data)


class OrderLineViewSet(mixins.RetrieveModelMixin, TenantViewSet):
    queryset = OrderLine.objects.select_related("order", "service")
    serializer_class = OrderLineSerializer
    client_field, site_field = "order__client", "order__site"
    action_roles = {"retrieve": COORD | {Role.HOTEL, Role.FINANCE}, "acceptances": COORD | {Role.HOTEL}}

    @action(detail=True, methods=["post"])
    @idempotent("order_line.accept")
    def acceptances(self, request, pk=None):
        acceptance = services.accept_line(self.actor, self.get_object(), **self.body(AcceptanceInput))
        return Response(AcceptanceSerializer(acceptance).data, status=201)


class DisputeSerializer(serializers.ModelSerializer):
    order = TenantRelatedField(model=ServiceOrder, client_field="client", site_field="site")
    order_line = TenantRelatedField(model=OrderLine, client_field="order__client", site_field="order__site",
                                    required=False, allow_null=True)

    class Meta:
        model = Dispute
        fields = ["id", "order", "order_line", "severity", "description", "status", "due_at", "outcome", "version",
                  "created_at"]
        read_only_fields = ["status", "due_at", "outcome", "version"]


class ResolveInput(serializers.Serializer):
    status = serializers.ChoiceField(choices=["resolved", "rejected"])
    outcome = serializers.CharField(max_length=2000)


class DisputeViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, TenantViewSet):
    queryset = Dispute.objects.all()
    serializer_class = DisputeSerializer
    client_field, site_field = "order__client", "order__site"
    READ = COORD | {Role.HOTEL, Role.FINANCE}
    action_roles = {"list": READ, "retrieve": READ, "create": COORD | {Role.HOTEL}, "resolve": COORD}

    @idempotent("dispute.create")
    def create(self, request):
        data = {"severity": Severity.MEDIUM, **self.body(DisputeSerializer)}
        return Response(self.get_serializer(services.open_dispute(self.actor, **data)).data, status=201)

    @action(detail=True, methods=["post"])
    def resolve(self, request, pk=None):
        dispute = services.resolve_dispute(self.actor, self.get_object(), expected_version=require_version(request),
                                           **self.body(ResolveInput))
        return Response(self.get_serializer(dispute).data)


class IncidentSerializer(serializers.ModelSerializer):
    site = TenantRelatedField(model=Site)
    shift = TenantRelatedField(model=Shift, required=False, allow_null=True)

    class Meta:
        model = Incident
        fields = ["id", "site", "shift", "category", "severity", "description", "status", "outcome", "version",
                  "created_at"]
        read_only_fields = ["status", "outcome", "version"]


class WorkerIncidentInput(serializers.Serializer):
    assignment_id = serializers.UUIDField()
    category = serializers.ChoiceField(choices=Incident.Category.choices)
    severity = serializers.ChoiceField(choices=Severity.choices, default=Severity.MEDIUM)
    description = serializers.CharField(max_length=2000)


class TextInput(serializers.Serializer):
    text = serializers.CharField(max_length=5000)


class OutcomeInput(serializers.Serializer):
    outcome = serializers.CharField(max_length=2000)


class IncidentViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, TenantViewSet):
    queryset = Incident.objects.all()
    serializer_class = IncidentSerializer
    READ = OPS | {Role.HR}
    action_roles = {"list": READ, "retrieve": READ, "create": OPS | {Role.WORKER}, "close": COORD,
                    "restricted_notes": {Role.HR}}

    def get_queryset(self):
        qs = super().get_queryset()
        if not getattr(self, "swagger_fake_view", False) and not self.actor.has(*COORD, Role.HR):
            qs = qs.filter(shift__supervisor=self.actor.user)
        return qs

    def create(self, request):
        if self.actor.has(*OPS):
            data = self.body(IncidentSerializer)
        else:
            data = self.body(WorkerIncidentInput)
            assignment = Assignment.objects.filter(organization=self.actor.organization, worker__user=request.user,
                                                   pk=data.pop("assignment_id")).select_related("shift__site").first()
            if assignment is None:
                raise DomainError(ErrorCode.NOT_FOUND, "Not found.", status_code=404)
            data.update(shift=assignment.shift, site=assignment.shift.site)
        incident = Incident.objects.create(organization=self.actor.organization, reported_by=request.user, **data)
        audit.record("incident.reported", actor=self.actor, obj=incident, data={"severity": incident.severity})
        outbox.emit("incident.reported", aggregate=incident, payload={"incident_id": str(incident.pk)})
        return Response(self.get_serializer(incident).data, status=201)

    @action(detail=True, methods=["post"])
    @transaction.atomic
    def close(self, request, pk=None):
        data = self.body(OutcomeInput)
        incident = lock_row(Incident, self.get_object().pk, expected_version=require_version(request))
        if incident.status != "open":
            raise DomainError(ErrorCode.INVALID_TRANSITION, "Already closed.", status_code=409)
        incident.status, incident.outcome = "closed", data["outcome"]
        incident.bump_version()
        incident.save()
        audit.record("incident.closed", actor=self.actor, obj=incident)
        return Response(self.get_serializer(incident).data)

    @action(detail=True, methods=["get", "post"], url_path="restricted-notes")
    def restricted_notes(self, request, pk=None):
        incident = self.get_object()
        if request.method == "POST":
            IncidentRestrictedNote.objects.create(organization=incident.organization, incident=incident,
                                                  author=request.user, **self.body(TextInput))
        audit.record("incident.restricted_notes_accessed", actor=self.actor, obj=incident, data={"method": request.method})
        return Response({"results": [{"text": n.text, "created_at": n.created_at}
                                     for n in incident.restricted_notes.order_by("created_at")]})
