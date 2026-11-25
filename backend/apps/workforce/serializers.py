from rest_framework import serializers

from apps.access.api import TenantRelatedField
from apps.core.models import Document
from apps.crm.models import Site

from .models import (
    Absence,
    Availability,
    EmploymentContract,
    Qualification,
    RuleCheck,
    RuleDerogation,
    Worker,
    WorkerCostVersion,
    WorkerQualification,
    WorkRuleSet,
)


class QualificationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Qualification
        fields = ["id", "code", "name", "category", "validity_months"]


class WorkerQualificationSerializer(serializers.ModelSerializer):
    qualification = TenantRelatedField(model=Qualification)
    qualification_code = serializers.CharField(source="qualification.code", read_only=True)
    evidence = TenantRelatedField(model=Document, required=False, allow_null=True)

    class Meta:
        model = WorkerQualification
        fields = ["id", "qualification", "qualification_code", "obtained_on", "expires_on", "status", "evidence"]


class WorkerHRSerializer(serializers.ModelSerializer):
    """Full HR file (HR role only)."""

    preferred_sites = TenantRelatedField(model=Site, many=True, required=False)
    qualifications = WorkerQualificationSerializer(many=True, read_only=True)

    class Meta:
        model = Worker
        fields = ["id", "hr_code", "first_name", "last_name", "user", "private_email", "private_phone",
                  "preferred_sites", "active", "qualifications", "version", "created_at", "updated_at"]
        read_only_fields = ["version"]


class WorkerOpsSerializer(serializers.ModelSerializer):
    """Operational view for coordinators/team leads: no contacts, contracts or costs."""

    qualifications = serializers.SerializerMethodField()

    class Meta:
        model = Worker
        fields = ["id", "hr_code", "display_name", "active", "preferred_sites", "qualifications"]
        read_only_fields = fields

    def get_qualifications(self, obj) -> list:
        return [{"code": wq.qualification.code, "expires_on": wq.expires_on, "status": wq.status}
                for wq in obj.qualifications.all()]


class EmploymentContractSerializer(serializers.ModelSerializer):
    worker = TenantRelatedField(model=Worker)
    ruleset = TenantRelatedField(model=WorkRuleSet, required=False, allow_null=True)

    class Meta:
        model = EmploymentContract
        exclude = ["organization"]
        read_only_fields = ["version"]

    def validate(self, attrs):
        if attrs.get("contract_type") == EmploymentContract.Type.INTERMITTENT:
            # Defaults for intermittent work (PLN-03), configurable per contract.
            attrs.setdefault("requires_worker_confirmation", True)
            attrs.setdefault("requires_declared_availability", True)
            attrs.setdefault("call_notice_required", True)
        return attrs


class WorkerCostVersionSerializer(serializers.ModelSerializer):
    worker = TenantRelatedField(model=Worker)

    class Meta:
        model = WorkerCostVersion
        exclude = ["organization"]


class WorkRuleSetSerializer(serializers.ModelSerializer):
    class Meta:
        model = WorkRuleSet
        exclude = ["organization"]
        read_only_fields = ["status", "validated_by", "validated_at", "validation_reference", "version"]


class RuleDerogationSerializer(serializers.ModelSerializer):
    ruleset = TenantRelatedField(model=WorkRuleSet)
    worker = TenantRelatedField(model=Worker)

    class Meta:
        model = RuleDerogation
        exclude = ["organization"]
        read_only_fields = ["approved_by", "revoked", "version"]


class AvailabilitySerializer(serializers.ModelSerializer):
    worker = TenantRelatedField(model=Worker, required=False)

    class Meta:
        model = Availability
        fields = ["id", "worker", "starts_at", "ends_at", "kind", "created_at"]

    def validate(self, attrs):
        if attrs["ends_at"] <= attrs["starts_at"]:
            raise serializers.ValidationError({"ends_at": ["must be after starts_at"]})
        return attrs


class AbsenceHRSerializer(serializers.ModelSerializer):
    worker = TenantRelatedField(model=Worker)

    class Meta:
        model = Absence
        fields = ["id", "worker", "starts_at", "ends_at", "category", "status", "restricted_reason", "decided_by",
                  "decided_at", "version", "created_at"]
        read_only_fields = ["status", "decided_by", "decided_at", "version"]


class AbsenceOpsSerializer(serializers.ModelSerializer):
    """Coordinators only learn that the worker is unavailable."""

    class Meta:
        model = Absence
        fields = ["id", "worker", "starts_at", "ends_at", "status"]
        read_only_fields = fields


class AbsenceSelfSerializer(serializers.ModelSerializer):
    class Meta:
        model = Absence
        fields = ["id", "starts_at", "ends_at", "category", "status", "created_at"]
        read_only_fields = ["status"]


class RuleCheckSerializer(serializers.ModelSerializer):
    class Meta:
        model = RuleCheck
        fields = ["id", "worker", "ruleset", "ruleset_version", "starts_at", "ends_at", "context", "passed", "results",
                  "checked_by", "created_at"]
        read_only_fields = fields
