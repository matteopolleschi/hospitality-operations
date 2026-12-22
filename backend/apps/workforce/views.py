from django.db import transaction
from rest_framework import mixins, serializers
from rest_framework.decorators import action
from rest_framework.response import Response

from apps.access.api import TenantRelatedField, TenantViewSet
from apps.access.roles import Role
from apps.core import audit
from apps.core.db import lock_row
from apps.core.versioning import require_version
from apps.crm.models import Site

from . import services
from .models import (
    Absence,
    Availability,
    EmploymentContract,
    Qualification,
    RuleCheck,
    RuleDerogation,
    SiteTravelTime,
    Worker,
    WorkerCostVersion,
    WorkerQualification,
    WorkRuleSet,
)
from .serializers import (
    AbsenceHRSerializer,
    AbsenceOpsSerializer,
    AvailabilitySerializer,
    EmploymentContractSerializer,
    QualificationSerializer,
    RuleCheckSerializer,
    RuleDerogationSerializer,
    WorkerCostVersionSerializer,
    WorkerHRSerializer,
    WorkerOpsSerializer,
    WorkerQualificationSerializer,
    WorkRuleSetSerializer,
)

HR = {Role.HR}
OPS = {Role.COORDINATOR, Role.TEAM_LEAD, Role.ADMIN}


class TenantCreateMixin:
    audit_prefix = ""

    def perform_create(self, serializer):
        obj = serializer.save(organization=self.actor.organization)
        audit.record(f"{self.audit_prefix}.created", actor=self.actor, obj=obj)


class VersionedUpdate:
    @transaction.atomic
    def perform_update(self, serializer):
        locked = lock_row(serializer.instance.__class__, serializer.instance.pk, expected_version=require_version(self.request))
        serializer.instance = locked
        locked.bump_version()
        obj = serializer.save(version=locked.version)
        audit.record(f"{self.audit_prefix}.updated", actor=self.actor, obj=obj, data={"fields": sorted(self.request.data.keys())})


class WorkerViewSet(TenantCreateMixin, VersionedUpdate, mixins.ListModelMixin, mixins.RetrieveModelMixin,
                    mixins.CreateModelMixin, mixins.UpdateModelMixin, TenantViewSet):
    queryset = Worker.objects.prefetch_related("qualifications__qualification", "preferred_sites")
    audit_prefix = "hr.worker"
    action_roles = {"list": HR | OPS, "retrieve": HR | OPS, "create": HR, "update": HR, "partial_update": HR,
                    "qualifications": HR}

    def get_serializer_class(self):
        if getattr(self, "swagger_fake_view", False) or self.actor.has(Role.HR):
            return WorkerHRSerializer
        return WorkerOpsSerializer

    @action(detail=True, methods=["post"])
    def qualifications(self, request, pk=None):
        worker = self.get_object()
        s = WorkerQualificationSerializer(data=request.data, context=self.get_serializer_context())
        s.is_valid(raise_exception=True)
        wq = WorkerQualification.objects.create(organization=worker.organization, worker=worker, **s.validated_data)
        audit.record("hr.qualification_recorded", actor=self.actor, obj=worker,
                     data={"qualification": wq.qualification.code, "expires_on": str(wq.expires_on)})
        return Response(WorkerQualificationSerializer(wq, context=self.get_serializer_context()).data, status=201)


class QualificationViewSet(TenantCreateMixin, mixins.ListModelMixin, mixins.CreateModelMixin, TenantViewSet):
    queryset = Qualification.objects.all()
    serializer_class = QualificationSerializer
    audit_prefix = "hr.qualification"
    action_roles = {"list": HR | OPS, "create": HR}


class EmploymentContractViewSet(TenantCreateMixin, VersionedUpdate, mixins.ListModelMixin, mixins.RetrieveModelMixin,
                                mixins.CreateModelMixin, mixins.UpdateModelMixin, TenantViewSet):
    queryset = EmploymentContract.objects.select_related("worker", "ruleset")
    serializer_class = EmploymentContractSerializer
    audit_prefix = "hr.employment_contract"
    action_roles = {k: HR for k in ("list", "retrieve", "create", "update", "partial_update")}

    def perform_create(self, serializer):
        d = serializer.validated_data
        services.check_employment_overlap(d["worker"], d["start_date"], d.get("end_date"))
        super().perform_create(serializer)

    def perform_update(self, serializer):
        inst, d = serializer.instance, serializer.validated_data
        services.check_employment_overlap(d.get("worker", inst.worker), d.get("start_date", inst.start_date),
                                          d.get("end_date", inst.end_date), exclude_pk=inst.pk)
        super().perform_update(serializer)


class WorkerCostVersionViewSet(TenantCreateMixin, mixins.ListModelMixin, mixins.CreateModelMixin, TenantViewSet):
    queryset = WorkerCostVersion.objects.all()
    serializer_class = WorkerCostVersionSerializer
    audit_prefix = "hr.cost_version"
    action_roles = {"list": HR | {Role.FINANCE}, "create": HR}

    def perform_create(self, serializer):
        d = serializer.validated_data
        services.check_cost_overlap(d["worker"], d["valid_from"], d.get("valid_to"))
        super().perform_create(serializer)


class ValidationSerializer(serializers.Serializer):
    validation_reference = serializers.CharField()


class WorkRuleSetViewSet(TenantCreateMixin, VersionedUpdate, mixins.ListModelMixin, mixins.RetrieveModelMixin,
                         mixins.CreateModelMixin, mixins.UpdateModelMixin, TenantViewSet):
    """Only HR edits and validates rules: legal constraints are not admin-overridable."""

    queryset = WorkRuleSet.objects.all()
    serializer_class = WorkRuleSetSerializer
    audit_prefix = "hr.ruleset"
    action_roles = {"list": HR | OPS, "retrieve": HR | OPS, "create": HR, "update": HR, "partial_update": HR,
                    "validate": HR}

    def perform_update(self, serializer):
        if serializer.instance.status != WorkRuleSet.Status.DRAFT:
            from apps.core.errors import DomainError

            raise DomainError("RULESET_IMMUTABLE", "Validated rulesets are immutable; create a new one.", status_code=409)
        super().perform_update(serializer)

    @action(detail=True, methods=["post"])
    def validate(self, request, pk=None):
        data = ValidationSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        rs = services.validate_ruleset(self.actor, self.get_object(), expected_version=require_version(request),
                                       reference=data.validated_data["validation_reference"])
        return Response(WorkRuleSetSerializer(rs).data)


class RuleDerogationViewSet(mixins.ListModelMixin, mixins.CreateModelMixin, TenantViewSet):
    queryset = RuleDerogation.objects.all()
    serializer_class = RuleDerogationSerializer
    action_roles = {"list": HR | {Role.COORDINATOR}, "create": HR}

    def create(self, request, *args, **kwargs):
        s = self.get_serializer(data=request.data)
        s.is_valid(raise_exception=True)
        der = services.create_derogation(self.actor, **s.validated_data)
        return Response(self.get_serializer(der).data, status=201)


class AvailabilityViewSet(TenantCreateMixin, mixins.ListModelMixin, mixins.CreateModelMixin, mixins.DestroyModelMixin,
                          TenantViewSet):
    queryset = Availability.objects.all()
    serializer_class = AvailabilitySerializer
    audit_prefix = "hr.availability"
    action_roles = {"list": HR | OPS, "create": HR, "destroy": HR}

    def perform_create(self, serializer):
        obj = serializer.save(organization=self.actor.organization, declared_by=self.actor.user)
        audit.record("hr.availability.created", actor=self.actor, obj=obj)


class DecisionSerializer(serializers.Serializer):
    approve = serializers.BooleanField()


class AbsenceViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, mixins.CreateModelMixin, TenantViewSet):
    """HR records/approves absences (only HR authorises leave, never the hotel)."""

    queryset = Absence.objects.all()
    action_roles = {"list": HR | OPS, "retrieve": HR | OPS, "create": HR, "decide": HR}

    def get_serializer_class(self):
        if getattr(self, "swagger_fake_view", False) or self.actor.has(Role.HR):
            return AbsenceHRSerializer
        return AbsenceOpsSerializer

    def create(self, request, *args, **kwargs):
        s = AbsenceHRSerializer(data=request.data, context=self.get_serializer_context())
        s.is_valid(raise_exception=True)
        absence, tasks = services.report_absence(self.actor, **s.validated_data)
        body = AbsenceHRSerializer(absence).data
        body["replacement_tasks"] = [str(t.pk) for t in tasks]
        return Response(body, status=201)

    @action(detail=True, methods=["post"])
    def decide(self, request, pk=None):
        data = DecisionSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        absence, tasks = services.decide_absence(self.actor, self.get_object(), approve=data.validated_data["approve"],
                                                 expected_version=require_version(request))
        body = AbsenceHRSerializer(absence).data
        body["replacement_tasks"] = [str(t.pk) for t in tasks]
        return Response(body)


class RuleCheckViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, TenantViewSet):
    queryset = RuleCheck.objects.all()
    serializer_class = RuleCheckSerializer
    action_roles = {"list": HR | {Role.COORDINATOR, Role.ADMIN}, "retrieve": HR | {Role.COORDINATOR, Role.ADMIN}}

    def get_queryset(self):
        qs = super().get_queryset()
        if self.request.query_params.get("worker"):
            qs = qs.filter(worker_id=self.request.query_params["worker"])
        return qs


class SiteTravelTimeSerializer(serializers.ModelSerializer):
    site_a = TenantRelatedField(model=Site)
    site_b = TenantRelatedField(model=Site)
    minutes = serializers.IntegerField(min_value=0, max_value=1440)

    class Meta:
        model = SiteTravelTime
        fields = ["id", "site_a", "site_b", "minutes"]
        validators = []

    def validate(self, attrs):
        if attrs["site_a"] == attrs["site_b"]:
            raise serializers.ValidationError({"site_b": ["choose two different sites"]})
        return attrs


class SiteTravelTimeViewSet(mixins.ListModelMixin, TenantViewSet):
    queryset = SiteTravelTime.objects.all()
    serializer_class = SiteTravelTimeSerializer
    action_roles = {"list": OPS, "create": {Role.ADMIN, Role.COORDINATOR}}

    def create(self, request):
        data = self.body(SiteTravelTimeSerializer)
        a, b = sorted((data["site_a"], data["site_b"]), key=lambda s: str(s.pk))
        row, _ = SiteTravelTime.objects.update_or_create(
            site_a=a, site_b=b, defaults={"organization": self.actor.organization, "minutes": data["minutes"]})
        audit.record("site_travel_time.set", actor=self.actor, obj=row, data={"minutes": row.minutes})
        return Response(self.get_serializer(row).data, status=201)
