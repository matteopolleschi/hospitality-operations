from django.db import transaction
from rest_framework import serializers

from apps.access.api import TenantRelatedField
from apps.catalog.models import Service, ServiceVariant

from . import services
from .models import Client, Lead, LeadStageChange, Quote, QuoteLine, Site


class ClientSerializer(serializers.ModelSerializer):
    class Meta:
        model = Client
        fields = ["id", "legal_name", "tax_id", "billing_profile", "credit_limit", "active", "version",
                  "created_at", "updated_at"]
        read_only_fields = ["version"]


class HotelClientSerializer(serializers.ModelSerializer):
    """What a hotel user may see about its own client record."""

    class Meta:
        model = Client
        fields = ["id", "legal_name", "tax_id", "billing_profile", "active"]
        read_only_fields = fields


class SiteSerializer(serializers.ModelSerializer):
    client = TenantRelatedField(model=Client, client_field="id")

    class Meta:
        model = Site
        fields = ["id", "client", "name", "address", "timezone", "default_buffer_pct", "active", "version",
                  "created_at", "updated_at"]
        read_only_fields = ["version"]


class LeadStageChangeSerializer(serializers.ModelSerializer):
    class Meta:
        model = LeadStageChange
        fields = ["from_stage", "to_stage", "changed_by", "reason", "created_at"]


class LeadSerializer(serializers.ModelSerializer):
    client = TenantRelatedField(model=Client, client_field="id", required=False, allow_null=True)
    site = TenantRelatedField(model=Site, client_field="client", required=False, allow_null=True)
    stage_history = LeadStageChangeSerializer(many=True, read_only=True)

    class Meta:
        model = Lead
        fields = ["id", "company_name", "client", "site", "stage", "expected_monthly_volume", "source", "owner",
                  "notes", "stage_history", "version", "created_at", "updated_at"]
        read_only_fields = ["stage", "owner", "version"]

    def validate(self, attrs):
        client = attrs.get("client", getattr(self.instance, "client", None))
        site = attrs.get("site", getattr(self.instance, "site", None))
        if site and client and site.client_id != client.pk:
            raise serializers.ValidationError({"site": ["site does not belong to client"]})
        if site and not client:
            attrs["client"] = site.client
        return attrs


class QuoteLineSerializer(serializers.ModelSerializer):
    service = TenantRelatedField(model=Service)

    class Meta:
        model = QuoteLine
        fields = ["id", "service", "variant", "expected_qty", "unit_price", "estimated_unit_cost", "standard_minutes"]
        read_only_fields = ["standard_minutes"]

    def validate(self, attrs):
        variant = attrs.get("variant", "")
        if variant and not ServiceVariant.objects.filter(service=attrs["service"], code=variant).exists():
            raise serializers.ValidationError({"variant": [f"unknown variant for {attrs['service'].code}"]})
        return attrs


class QuoteSerializer(serializers.ModelSerializer):
    client = TenantRelatedField(model=Client, client_field="id", required=False)
    site = TenantRelatedField(model=Site, client_field="client")
    lead = TenantRelatedField(model=Lead, required=False, allow_null=True)
    lines = QuoteLineSerializer(many=True)
    total_amount = serializers.SerializerMethodField()
    estimated_margin = serializers.SerializerMethodField()

    class Meta:
        model = Quote
        fields = ["id", "client", "site", "lead", "quote_group", "revision", "supersedes", "status", "valid_until",
                  "sent_at", "decided_at", "decision_reason", "notes", "lines", "total_amount", "estimated_margin",
                  "version", "created_at", "updated_at"]
        read_only_fields = ["quote_group", "revision", "supersedes", "status", "sent_at", "decided_at",
                            "decision_reason", "version"]

    def get_total_amount(self, obj) -> str:
        return str(sum((l.expected_qty * l.unit_price for l in obj.lines.all()), start=0))

    def get_estimated_margin(self, obj) -> str:
        return str(sum((l.expected_qty * (l.unit_price - l.estimated_unit_cost) for l in obj.lines.all()), start=0))

    def validate(self, attrs):
        site = attrs.get("site", getattr(self.instance, "site", None))
        client = attrs.get("client")
        if client and site and site.client_id != client.pk:
            raise serializers.ValidationError({"site": ["site does not belong to client"]})
        if site:
            attrs["client"] = site.client
        if "lines" in attrs and not attrs["lines"]:
            raise serializers.ValidationError({"lines": ["at least one line is required"]})
        return attrs

    @transaction.atomic
    def create(self, validated_data):
        lines = validated_data.pop("lines")
        quote = Quote.objects.create(**validated_data)
        services.replace_quote_lines(quote, lines)
        return quote

    @transaction.atomic
    def update(self, instance, validated_data):
        services._ensure_draft(instance)
        lines = validated_data.pop("lines", None)
        for k, v in validated_data.items():
            setattr(instance, k, v)
        instance.bump_version()
        instance.save()
        if lines is not None:
            services.replace_quote_lines(instance, lines)
        return instance
