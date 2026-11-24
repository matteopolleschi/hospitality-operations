from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from apps.access.api import TenantRelatedField
from apps.catalog.models import Service, ServiceVariant
from apps.core.models import Document
from apps.crm.models import Client, Site

from .models import Contract, ContractAttachment, ContractVersion, RateCardLine


class RateCardLineSerializer(serializers.ModelSerializer):
    service = TenantRelatedField(model=Service)
    service_code = serializers.CharField(source="service.code", read_only=True)

    class Meta:
        model = RateCardLine
        fields = ["id", "service", "service_code", "variant", "valid_from", "valid_to", "amount", "vat_rule"]

    def validate(self, attrs):
        service = attrs.get("service", getattr(self.instance, "service", None))
        variant = attrs.get("variant", getattr(self.instance, "variant", ""))
        if variant and not ServiceVariant.objects.filter(service=service, code=variant).exists():
            raise serializers.ValidationError({"variant": ["unknown variant"]})
        vf = attrs.get("valid_from", getattr(self.instance, "valid_from", None))
        vt = attrs.get("valid_to", getattr(self.instance, "valid_to", None))
        if vf and vt and vt < vf:
            raise serializers.ValidationError({"valid_to": ["must be on or after valid_from"]})
        return attrs


class AttachmentSerializer(serializers.ModelSerializer):
    document = TenantRelatedField(model=Document)

    class Meta:
        model = ContractAttachment
        fields = ["id", "document", "kind", "created_at"]


class ContractVersionSerializer(serializers.ModelSerializer):
    rate_lines = RateCardLineSerializer(many=True, read_only=True)
    attachments = AttachmentSerializer(many=True, read_only=True)

    class Meta:
        model = ContractVersion
        fields = [
            "id", "contract", "number", "amends", "status", "owner", "valid_from", "valid_to", "minimum_charge",
            "payment_terms_days", "cutoff_hours", "late_change_penalty_pct", "signature_ref", "approved_by",
            "approved_at", "activated_at", "status_reason", "rate_lines", "attachments", "version",
            "created_at", "updated_at",
        ]
        read_only_fields = ["contract", "number", "amends", "status", "approved_by", "approved_at", "activated_at",
                            "status_reason", "version"]

    def validate_owner(self, owner):
        from apps.access.models import Membership
        from apps.access.roles import INTERNAL_ROLES

        actor = self.context["actor"]
        if owner and not Membership.objects.filter(user=owner, organization=actor.organization,
                                                   role__in=INTERNAL_ROLES, active=True).exists():
            raise serializers.ValidationError("Owner must be an active Daphne staff member.")
        return owner

    def validate(self, attrs):
        vf = attrs.get("valid_from", getattr(self.instance, "valid_from", None))
        vt = attrs.get("valid_to", getattr(self.instance, "valid_to", None))
        if vf and vt and vt < vf:
            raise serializers.ValidationError({"valid_to": ["must be on or after valid_from"]})
        return attrs


class HotelContractVersionSerializer(serializers.ModelSerializer):
    """Hotel view: commercial terms and price list only."""

    rate_lines = RateCardLineSerializer(many=True, read_only=True)

    class Meta:
        model = ContractVersion
        fields = ["id", "number", "status", "valid_from", "valid_to", "minimum_charge", "payment_terms_days",
                  "cutoff_hours", "late_change_penalty_pct", "rate_lines"]
        read_only_fields = fields


class ContractSerializer(serializers.ModelSerializer):
    client = TenantRelatedField(model=Client, client_field="id", required=False)
    site = TenantRelatedField(model=Site, client_field="client")
    versions = serializers.SerializerMethodField()
    initial_version = ContractVersionSerializer(write_only=True, required=False)

    class Meta:
        model = Contract
        fields = ["id", "client", "site", "reference", "source_quote", "versions", "initial_version", "version",
                  "created_at", "updated_at"]
        read_only_fields = ["source_quote", "version"]
        extra_kwargs = {"reference": {"required": False}}

    @extend_schema_field(ContractVersionSerializer(many=True))
    def get_versions(self, obj):
        actor = self.context.get("actor")
        versions = obj.versions.prefetch_related("rate_lines__service", "attachments")
        if actor is not None and actor.is_hotel:
            versions = versions.filter(status__in=ContractVersion.IN_FORCE | {ContractVersion.Status.ENDED})
            return HotelContractVersionSerializer(versions, many=True, context=self.context).data
        return ContractVersionSerializer(versions, many=True, context=self.context).data

    def validate(self, attrs):
        site = attrs.get("site")
        client = attrs.get("client")
        if site and client and site.client_id != client.pk:
            raise serializers.ValidationError({"site": ["site does not belong to client"]})
        if site:
            attrs["client"] = site.client
        reference = attrs.get("reference")
        if reference and Contract.objects.filter(organization=self.context["actor"].organization,
                                                 reference=reference).exists():
            raise serializers.ValidationError({"reference": ["already used"]})
        return attrs
