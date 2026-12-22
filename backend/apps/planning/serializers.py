import datetime as dt

from django.utils import timezone
from rest_framework import serializers

from apps.access.api import TenantRelatedField
from apps.core.models import Document
from apps.crm.models import Site
from apps.orders.models import OrderLine
from apps.workforce.models import Qualification, Worker

from .models import (
    Assignment,
    CallNotice,
    PlanningRun,
    PlanningRunItem,
    ReplacementTask,
    Shift,
    ShiftAllocation,
)


class AllocationSerializer(serializers.ModelSerializer):
    order_line = TenantRelatedField(model=OrderLine)
    service_code = serializers.CharField(source="order_line.service.code", read_only=True)

    class Meta:
        model = ShiftAllocation
        fields = ["order_line", "service_code", "minutes"]


class ShiftSerializer(serializers.ModelSerializer):
    site = TenantRelatedField(model=Site)
    required_qualifications = TenantRelatedField(model=Qualification, many=True, required=False)
    allocations = AllocationSerializer(many=True, required=False)
    active_assignment = serializers.SerializerMethodField()

    class Meta:
        model = Shift
        fields = ["id", "site", "service_date", "starts_at", "ends_at", "supervisor", "required_qualifications",
                  "status", "planning_item", "allocations", "notes", "active_assignment", "version", "created_at"]
        read_only_fields = ["service_date", "status", "planning_item", "version"]

    def get_active_assignment(self, obj) -> dict | None:
        a = next((a for a in obj.assignments.all() if a.status in Assignment.OCCUPYING), None)
        return {"id": str(a.pk), "worker_id": str(a.worker_id), "status": a.status, "version": a.version} if a else None


class AssignmentSerializer(serializers.ModelSerializer):
    worker_name = serializers.CharField(source="worker.display_name", read_only=True)
    site_id = serializers.UUIDField(source="shift.site_id", read_only=True)

    class Meta:
        model = Assignment
        fields = ["id", "shift", "site_id", "worker", "worker_name", "starts_at", "ends_at", "status", "rule_check",
                  "replaces", "offered_at", "responded_at", "status_reason", "version", "created_at"]
        read_only_fields = fields


class AssignmentCreateSerializer(serializers.Serializer):
    shift = TenantRelatedField(model=Shift)
    worker = TenantRelatedField(model=Worker)


class MyAssignmentSerializer(serializers.ModelSerializer):
    """Worker agenda (WRK-01): own shifts and the tasks to perform, no prices."""

    site_name = serializers.CharField(source="shift.site.name", read_only=True)
    site_address = serializers.CharField(source="shift.site.address", read_only=True)
    site_timezone = serializers.CharField(source="shift.site.timezone", read_only=True)
    tasks = serializers.SerializerMethodField()
    can_decline = serializers.SerializerMethodField()
    can_check_in = serializers.SerializerMethodField()
    site_code_required = serializers.SerializerMethodField()

    class Meta:
        model = Assignment
        fields = ["id", "status", "starts_at", "ends_at", "site_name", "site_address", "site_timezone", "tasks",
                  "can_decline", "can_check_in", "site_code_required", "version"]
        read_only_fields = fields

    def get_tasks(self, obj) -> list:
        return [{"service": a.order_line.service.name, "quantity": str(a.order_line.quantity),
                 "window_start": a.order_line.window_start, "window_end": a.order_line.window_end, "minutes": a.minutes}
                for a in obj.shift.allocations.all()]

    def get_can_decline(self, obj) -> bool:
        return obj.status == Assignment.Status.OFFERED and self.context.get("decline_allowed", {}).get(obj.pk, False)

    def get_can_check_in(self, obj) -> bool:
        early = timezone.now() >= obj.starts_at - dt.timedelta(minutes=60)
        return obj.status == Assignment.Status.CONFIRMED and early and timezone.now() <= obj.ends_at

    def get_site_code_required(self, obj) -> bool:
        code = getattr(obj.shift.site, "checkin_code", None)
        return code is not None


class CallNoticeSerializer(serializers.ModelSerializer):
    evidence = TenantRelatedField(model=Document, required=False, allow_null=True)

    class Meta:
        model = CallNotice
        fields = ["id", "assignment", "channel", "submitted_at", "external_receipt", "evidence", "status",
                  "recorded_by", "created_at"]
        read_only_fields = ["assignment", "status", "recorded_by"]


class ReplacementTaskSerializer(serializers.ModelSerializer):
    shift_id = serializers.UUIDField(source="assignment.shift_id", read_only=True)

    class Meta:
        model = ReplacementTask
        fields = ["id", "assignment", "shift_id", "reason", "status", "due_at", "proposed_worker", "proposed_by",
                  "proposal_note", "resolved_by_assignment", "version", "created_at"]
        read_only_fields = fields


class PlanningRunItemSerializer(serializers.ModelSerializer):
    worker_name = serializers.CharField(source="worker.display_name", read_only=True)

    class Meta:
        model = PlanningRunItem
        fields = ["id", "sequence", "worker", "worker_name", "starts_at", "ends_at", "minutes", "allocations",
                  "rule_check", "passed", "modified_reason"]
        read_only_fields = fields


class PlanningRunSerializer(serializers.ModelSerializer):
    items = PlanningRunItemSerializer(many=True, read_only=True)

    class Meta:
        model = PlanningRun
        fields = ["id", "site", "service_date", "status", "algorithm", "buffer_pct", "demand_minutes",
                  "planned_minutes", "gap_minutes", "gaps", "excluded_workers", "approvable", "items", "approved_by",
                  "approved_at", "approval_reason", "version", "created_at"]
        read_only_fields = fields


class PlanningRunCreateSerializer(serializers.Serializer):
    site_id = TenantRelatedField(model=Site, source="site")
    service_date = serializers.DateField()
    buffer_pct = serializers.DecimalField(max_digits=5, decimal_places=2, required=False)
    worker_ids = serializers.ListField(child=serializers.UUIDField(), required=False)
