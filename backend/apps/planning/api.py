from django.utils import timezone
from rest_framework import mixins, serializers
from rest_framework.decorators import action
from rest_framework.response import Response

from apps.access.api import TenantRelatedField, TenantViewSet
from apps.access.roles import Role
from apps.core.errors import DomainError, ErrorCode
from apps.core.idempotency import idempotent
from apps.core.timeutils import parse_day
from apps.core.versioning import require_version
from apps.workforce import rules
from apps.workforce.models import Worker
from apps.workforce.serializers import AbsenceSelfSerializer, AvailabilitySerializer

from . import planner, scheduling
from .models import Assignment, PlanningRun, PlanningRunItem, ReplacementTask, Shift
from .serializers import (
    AssignmentCreateSerializer,
    AssignmentSerializer,
    CallNoticeSerializer,
    MyAssignmentSerializer,
    PlanningRunCreateSerializer,
    PlanningRunSerializer,
    ReplacementTaskSerializer,
    ShiftSerializer,
)

COORD = {Role.ADMIN, Role.COORDINATOR}
OPS = COORD | {Role.TEAM_LEAD}


class ReasonSerializer(serializers.Serializer):
    reason = serializers.CharField(required=False, allow_blank=True, default="")


class TeamLeadScopeMixin:
    """Team leads only see shifts they supervise."""

    supervisor_field = "supervisor"

    def get_queryset(self):
        qs = super().get_queryset()
        if not self.actor.has(Role.ADMIN, Role.COORDINATOR) and self.actor.has(Role.TEAM_LEAD):
            qs = qs.filter(**{self.supervisor_field: self.actor.user})
        params = self.request.query_params
        if params.get("service_date"):
            qs = qs.filter(**{self.date_field: params["service_date"]})
        for param, op in (("date_from", "gte"), ("date_to", "lte")):
            if params.get(param):
                qs = qs.filter(**{f"{self.date_field}__{op}": parse_day(params[param])})
        if params.get("site_id"):
            qs = qs.filter(**{self.site_lookup: params["site_id"]})
        return qs


class ShiftViewSet(TeamLeadScopeMixin, mixins.ListModelMixin, mixins.RetrieveModelMixin, mixins.CreateModelMixin,
                   TenantViewSet):
    queryset = Shift.objects.select_related("site").prefetch_related("allocations__order_line__service", "assignments",
                                                                       "required_qualifications")
    serializer_class = ShiftSerializer
    date_field, site_lookup = "service_date", "site_id"
    action_roles = {"list": OPS, "retrieve": OPS, "create": COORD, "cancel": COORD}

    def create(self, request, *args, **kwargs):
        s = self.get_serializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        shift = scheduling.create_shift(
            self.actor, site=d["site"], starts_at=d["starts_at"], ends_at=d["ends_at"], supervisor=d.get("supervisor"),
            qualifications=d.get("required_qualifications", []), notes=d.get("notes", ""),
            allocations=[(a["order_line"], a["minutes"]) for a in d.get("allocations", [])],
        )
        return Response(self.get_serializer(self.get_queryset().get(pk=shift.pk)).data, status=201)


class AssignmentViewSet(TeamLeadScopeMixin, mixins.ListModelMixin, mixins.RetrieveModelMixin, TenantViewSet):
    queryset = Assignment.objects.select_related("worker", "shift__site")
    serializer_class = AssignmentSerializer
    supervisor_field, date_field, site_lookup = "shift__supervisor", "shift__service_date", "shift__site_id"
    action_roles = {
        "list": OPS, "retrieve": OPS, "create": COORD, "replace": COORD, "cancel": COORD,
        "start": OPS, "complete": OPS, "no_show": OPS, "call_notices": {Role.HR}, "call_notices_due": {Role.HR},
    }

    def _out(self, a, status=200):
        return Response(AssignmentSerializer(Assignment.objects.select_related("worker").get(pk=a.pk)).data, status=status)

    @idempotent("assignment.create")
    def create(self, request, *args, **kwargs):
        s = AssignmentCreateSerializer(data=request.data, context=self.get_serializer_context())
        s.is_valid(raise_exception=True)
        a = scheduling.assign_worker(self.actor, s.validated_data["shift"], s.validated_data["worker"])
        return self._out(a, 201)

    @action(detail=True, methods=["post"])
    @idempotent("assignment.replace")
    def replace(self, request, pk=None):
        worker_id = request.data.get("worker_id")
        worker = Worker.objects.filter(organization=self.actor.organization, pk=worker_id).first() if worker_id else None
        if worker is None:
            raise DomainError(ErrorCode.VALIDATION_ERROR, "worker_id is required.", fields={"worker_id": ["required"]})
        new = scheduling.replace(self.actor, self.get_object(), worker, expected_version=require_version(request),
                                 reason=request.data.get("reason", ""))
        return self._out(new, 201)

    def _simple(self, request, fn, **extra):
        a = fn(self.actor, self.get_object(), expected_version=require_version(request), **extra)
        return self._out(a)

    @action(detail=True, methods=["post"])
    def start(self, request, pk=None):
        return self._simple(request, scheduling.start)

    @action(detail=True, methods=["post"])
    def complete(self, request, pk=None):
        return self._simple(request, scheduling.complete)

    @action(detail=True, methods=["post"])
    def cancel(self, request, pk=None):
        return self._simple(request, scheduling.cancel, reason=request.data.get("reason", ""))

    @action(detail=True, methods=["post"], url_path="no-show")
    def no_show(self, request, pk=None):
        return self._simple(request, scheduling.no_show, reason=request.data.get("reason", ""))

    @action(detail=False, methods=["get"], url_path="call-notices-due")
    def call_notices_due(self, request):
        """Intermittent calls still without the preventive communication (PLN-03)."""
        upcoming = self.get_queryset().filter(status__in=["offered", "confirmed"], ends_at__gte=timezone.now()).order_by("starts_at")
        due = []
        for a in upcoming[:500]:
            contract = rules.active_contract(a.worker, a.shift.service_date)
            if contract and contract.call_notice_required and not scheduling.call_notice_ok(a):
                due.append(a)
        return Response({"results": AssignmentSerializer(due, many=True).data})

    @action(detail=True, methods=["post"], url_path="call-notices")
    def call_notices(self, request, pk=None):
        s = CallNoticeSerializer(data=request.data, context=self.get_serializer_context())
        s.is_valid(raise_exception=True)
        notice = scheduling.record_call_notice(self.actor, self.get_object(), **s.validated_data)
        return Response(CallNoticeSerializer(notice).data, status=201)


class ProposalSerializer(serializers.Serializer):
    worker = TenantRelatedField(model=Worker)
    note = serializers.CharField(required=False, allow_blank=True, default="")


class ReplacementTaskViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, TenantViewSet):
    queryset = ReplacementTask.objects.select_related("assignment__shift")
    serializer_class = ReplacementTaskSerializer
    action_roles = {"list": OPS, "retrieve": OPS, "propose": OPS}

    def get_queryset(self):
        qs = super().get_queryset()
        if not self.actor.has(Role.ADMIN, Role.COORDINATOR):
            qs = qs.filter(assignment__shift__supervisor=self.actor.user)
        if self.request.query_params.get("status"):
            qs = qs.filter(status=self.request.query_params["status"])
        return qs

    @action(detail=True, methods=["post"])
    def propose(self, request, pk=None):
        s = ProposalSerializer(data=request.data, context=self.get_serializer_context())
        s.is_valid(raise_exception=True)
        task = scheduling.propose_replacement(self.actor, self.get_object(), s.validated_data["worker"],
                                              expected_version=require_version(request), note=s.validated_data["note"])
        return Response(ReplacementTaskSerializer(task).data)


class ReassignSerializer(serializers.Serializer):
    item_id = serializers.UUIDField()
    worker = TenantRelatedField(model=Worker)
    reason = serializers.CharField()


class PlanningRunViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, TenantViewSet):
    queryset = PlanningRun.objects.prefetch_related("items__worker")
    serializer_class = PlanningRunSerializer
    action_roles = {k: COORD for k in ("list", "retrieve", "create", "approve", "reassign", "discard")}

    def _out(self, run, status=200):
        return Response(PlanningRunSerializer(self.get_queryset().get(pk=run.pk)).data, status=status)

    @idempotent("planning.run")
    def create(self, request, *args, **kwargs):
        s = PlanningRunCreateSerializer(data=request.data, context=self.get_serializer_context())
        s.is_valid(raise_exception=True)
        return self._out(planner.propose(self.actor, **s.validated_data), 201)

    @action(detail=True, methods=["post"])
    @idempotent("planning.approve")
    def approve(self, request, pk=None):
        data = ReasonSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        return self._out(planner.approve(self.actor, self.get_object(), expected_version=require_version(request),
                                         reason=data.validated_data["reason"]))

    @action(detail=True, methods=["post"])
    def reassign(self, request, pk=None):
        s = ReassignSerializer(data=request.data, context=self.get_serializer_context())
        s.is_valid(raise_exception=True)
        run = self.get_object()
        item = PlanningRunItem.objects.filter(run=run, pk=s.validated_data["item_id"]).first()
        if item is None:
            raise DomainError(ErrorCode.NOT_FOUND, "Item not found.", status_code=404)
        return self._out(planner.reassign_item(self.actor, run, item, s.validated_data["worker"],
                                               expected_version=require_version(request), reason=s.validated_data["reason"]))

    @action(detail=True, methods=["post"])
    def discard(self, request, pk=None):
        data = ReasonSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        return self._out(planner.discard(self.actor, self.get_object(), expected_version=require_version(request),
                                         reason=data.validated_data["reason"]))


# ----------------------------------------------------------- worker self-service


class MeViewSet(TenantViewSet):
    """/api/v1/me/... — a worker sees and acts only on their own data (WRK-01)."""

    action_roles = {k: {Role.WORKER} for k in ("assignments", "confirm", "decline", "availability", "absences")}
    serializer_class = MyAssignmentSerializer
    queryset = Assignment.objects.none()

    @property
    def worker(self) -> Worker:
        worker = Worker.objects.filter(organization=self.actor.organization, user=self.actor.user, active=True).first()
        if worker is None:
            raise DomainError(ErrorCode.FORBIDDEN, "No worker profile linked to this account.", status_code=403)
        return worker

    def _mine(self):
        return Assignment.objects.filter(worker=self.worker).select_related("shift__site").prefetch_related(
            "shift__allocations__order_line__service")

    def _context(self, assignments):
        allowed = {}
        for a in assignments:
            c = rules.active_contract(a.worker, a.shift.service_date)
            allowed[a.pk] = bool(c and (c.requires_worker_confirmation or not c.availability_obligation))
        return {"decline_allowed": allowed}

    @action(detail=False, methods=["get"])
    def assignments(self, request):
        qs = self._mine().exclude(status__in=[Assignment.Status.REPLACED])
        if request.query_params.get("from"):
            qs = qs.filter(ends_at__gte=request.query_params["from"])
        items = list(qs.order_by("starts_at")[:200])
        return Response({"results": MyAssignmentSerializer(items, many=True, context=self._context(items)).data})

    def _act(self, request, pk, fn, **extra):
        assignment = self._mine().filter(pk=pk).first()
        if assignment is None:
            raise DomainError(ErrorCode.NOT_FOUND, "Not found.", status_code=404)
        a = fn(self.actor, assignment, expected_version=require_version(request), **extra)
        a = self._mine().get(pk=a.pk)
        return Response(MyAssignmentSerializer(a, context=self._context([a])).data)

    @action(detail=False, methods=["post"], url_path=r"assignments/(?P<pk>[^/.]+)/confirm")
    def confirm(self, request, pk=None):
        return self._act(request, pk, scheduling.confirm)

    @action(detail=False, methods=["post"], url_path=r"assignments/(?P<pk>[^/.]+)/decline")
    def decline(self, request, pk=None):
        return self._act(request, pk, scheduling.decline, reason=request.data.get("reason", ""))

    @action(detail=False, methods=["get", "post"])
    def availability(self, request):
        worker = self.worker
        if request.method == "POST":
            s = AvailabilitySerializer(data=request.data, context=self.get_serializer_context())
            s.is_valid(raise_exception=True)
            s.validated_data.pop("worker", None)
            from apps.core import audit
            from apps.workforce.models import Availability

            obj = Availability.objects.create(organization=worker.organization, worker=worker,
                                              declared_by=request.user, **s.validated_data)
            audit.record("worker.availability_declared", actor=self.actor, obj=obj)
            return Response(AvailabilitySerializer(obj).data, status=201)
        qs = worker.availabilities.order_by("starts_at")[:200]
        return Response({"results": AvailabilitySerializer(qs, many=True).data})

    @action(detail=False, methods=["get", "post"])
    def absences(self, request):
        worker = self.worker
        if request.method == "POST":
            s = AbsenceSelfSerializer(data=request.data)
            s.is_valid(raise_exception=True)
            from apps.workforce.services import report_absence

            absence, tasks = report_absence(self.actor, worker=worker, by_worker=True, **s.validated_data)
            return Response(AbsenceSelfSerializer(absence).data, status=201)
        return Response({"results": AbsenceSelfSerializer(worker.absences.all()[:100], many=True).data})


