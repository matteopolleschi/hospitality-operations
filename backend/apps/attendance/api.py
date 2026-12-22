from rest_framework import mixins, serializers
from rest_framework.decorators import action
from rest_framework.response import Response

from apps.access.api import TenantRelatedField, TenantViewSet
from apps.access.roles import Role
from apps.core import audit
from apps.core.errors import DomainError, ErrorCode
from apps.core.versioning import require_version
from apps.crm.models import Site
from apps.planning.models import Assignment

from . import services
from .models import AttendanceEvent, SiteCheckinCode, Timesheet, TimesheetRevision

COORD = {Role.ADMIN, Role.COORDINATOR}
MAX_MINUTES = 24 * 60


class EventInput(serializers.Serializer):
    event_uuid = serializers.UUIDField()
    assignment_id = serializers.UUIDField()
    type = serializers.ChoiceField(choices=AttendanceEvent.Type.choices)
    offline = serializers.BooleanField(default=False)
    client_time = serializers.DateTimeField(required=False, allow_null=True)
    site_code = serializers.CharField(required=False, allow_blank=True, default="", max_length=64)


class EventSerializer(serializers.ModelSerializer):
    class Meta:
        model = AttendanceEvent
        fields = ["id", "event_uuid", "assignment", "type", "source", "occurred_at", "received_at", "verified", "note"]


class AttendanceEventViewSet(mixins.ListModelMixin, TenantViewSet):
    """POST /attendance/events: the worker's own check-in and check-out."""

    queryset = AttendanceEvent.objects.all()
    serializer_class = EventSerializer
    action_roles = {"list": COORD | {Role.HR}, "create": {Role.WORKER}}

    def create(self, request):
        data = self.body(EventInput)
        assignment = (Assignment.objects.filter(organization=self.actor.organization, pk=data.pop("assignment_id"),
                                                worker__user=request.user, worker__active=True)
                      .select_related("worker", "shift__site").first())
        if assignment is None:
            raise DomainError(ErrorCode.NOT_FOUND, "Not found.", status_code=404)
        event, created = services.record_event(self.actor, assignment=assignment, **data)
        return Response(EventSerializer(event).data, status=201 if created else 200)


class RevisionSerializer(serializers.ModelSerializer):
    class Meta:
        model = TimesheetRevision
        fields = ["revision", "previous_minutes", "approved_minutes", "reason", "approver", "created_at"]


class TimesheetSerializer(serializers.ModelSerializer):
    worker_name = serializers.CharField(source="worker.display_name", read_only=True)
    site_name = serializers.CharField(source="assignment.shift.site.name", read_only=True)
    planned_start = serializers.DateTimeField(source="assignment.starts_at", read_only=True)
    planned_end = serializers.DateTimeField(source="assignment.ends_at", read_only=True)
    revisions = RevisionSerializer(many=True, read_only=True)

    class Meta:
        model = Timesheet
        fields = ["id", "assignment", "worker", "worker_name", "site_name", "service_date", "planned_start",
                  "planned_end", "started_at", "ended_at", "worked_minutes", "approved_minutes", "status",
                  "needs_review", "revision", "revisions", "version"]


class ApproveInput(serializers.Serializer):
    approved_minutes = serializers.IntegerField(min_value=0, max_value=MAX_MINUTES, required=False, allow_null=True)
    reason = serializers.CharField(required=False, allow_blank=True, default="")


class AdjustInput(serializers.Serializer):
    approved_minutes = serializers.IntegerField(min_value=0, max_value=MAX_MINUTES)
    reason = serializers.CharField()


class ManualInput(serializers.Serializer):
    assignment = TenantRelatedField(model=Assignment)
    started_at = serializers.DateTimeField()
    ended_at = serializers.DateTimeField()
    reason = serializers.CharField()


class TimesheetViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, TenantViewSet):
    queryset = Timesheet.objects.select_related("worker", "assignment__shift__site").prefetch_related("revisions")
    serializer_class = TimesheetSerializer
    action_roles = {"list": COORD | {Role.HR}, "retrieve": COORD | {Role.HR}, "approve": COORD, "adjust": COORD,
                    "manual": COORD}

    def get_queryset(self):
        qs, params = super().get_queryset(), self.request.query_params
        for param in ("status", "service_date", "worker"):
            if params.get(param):
                qs = qs.filter(**{param: params[param]})
        return qs

    def _out(self, ts, status=200):
        return Response(TimesheetSerializer(self.queryset.all().get(pk=ts.pk)).data, status=status)

    @action(detail=True, methods=["post"])
    def approve(self, request, pk=None):
        return self._out(services.approve(self.actor, self.get_object(), expected_version=require_version(request),
                                          **self.body(ApproveInput)))

    @action(detail=True, methods=["post"])
    def adjust(self, request, pk=None):
        return self._out(services.adjust(self.actor, self.get_object(), expected_version=require_version(request),
                                         **self.body(AdjustInput)))

    @action(detail=False, methods=["post"])
    def manual(self, request):
        return self._out(services.manual_entry(self.actor, **self.body(ManualInput)), 201)


class CheckinCodeSerializer(serializers.ModelSerializer):
    site = TenantRelatedField(model=Site)
    code = serializers.CharField(min_length=8, max_length=64)

    class Meta:
        model = SiteCheckinCode
        fields = ["id", "site", "code", "required"]


class CheckinCodeViewSet(mixins.ListModelMixin, TenantViewSet):
    """Sites' QR content: https://<host>/app/?site_code=<code>."""

    queryset = SiteCheckinCode.objects.all()
    serializer_class = CheckinCodeSerializer
    action_roles = {"list": COORD, "create": COORD}

    def create(self, request):
        data = self.body(CheckinCodeSerializerInput)
        row, _ = SiteCheckinCode.objects.update_or_create(
            site=data["site"], defaults={"organization": self.actor.organization, "code": data["code"],
                                         "required": data["required"]})
        audit.record("attendance.site_code_set", actor=self.actor, obj=row)
        return Response(CheckinCodeSerializer(row).data, status=201)


class CheckinCodeSerializerInput(serializers.Serializer):
    site = TenantRelatedField(model=Site)
    code = serializers.CharField(min_length=8, max_length=64)
    required = serializers.BooleanField(default=False)
