from decimal import Decimal

from rest_framework import serializers

from apps.access.api import TenantRelatedField
from apps.catalog.models import Service, ServiceVariant
from apps.crm.models import Site

from .models import ChangeRequest, OrderLine, Priority, ServiceOrder


class OrderLineInputSerializer(serializers.Serializer):
    service_code = serializers.CharField()
    variant = serializers.CharField(required=False, allow_blank=True, default="")
    quantity = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal("0"))
    window_start = serializers.TimeField()
    window_end = serializers.TimeField()
    deadline = serializers.TimeField(required=False, allow_null=True)
    priority = serializers.ChoiceField(choices=Priority.choices, default=Priority.NORMAL)

    def validate(self, attrs):
        actor = self.context["actor"]
        service = Service.objects.filter(organization=actor.organization, code=attrs.pop("service_code"), active=True).first()
        if service is None:
            raise serializers.ValidationError({"service_code": ["unknown or inactive service"]})
        if attrs["variant"] and not ServiceVariant.objects.filter(service=service, code=attrs["variant"], active=True).exists():
            raise serializers.ValidationError({"variant": ["unknown variant"]})
        if attrs["window_end"] <= attrs["window_start"]:
            raise serializers.ValidationError({"window_end": ["must be after window_start"]})
        if attrs["quantity"] <= 0:
            raise serializers.ValidationError({"quantity": ["must be positive"]})
        attrs["service"] = service
        return attrs


class OrderCreateSerializer(serializers.Serializer):
    site_id = TenantRelatedField(model=Site, client_field="client", site_field="id", source="site")
    service_date = serializers.DateField()
    lines = OrderLineInputSerializer(many=True, allow_empty=False)
    external_reference = serializers.CharField(required=False, allow_blank=True, default="", max_length=100)
    priority = serializers.ChoiceField(choices=Priority.choices, default=Priority.NORMAL)
    notes = serializers.CharField(required=False, allow_blank=True, default="")
    submit = serializers.BooleanField(default=True)

    def validate(self, attrs):
        site = attrs["site"]
        ref = attrs["external_reference"]
        if ref and ServiceOrder.objects.filter(site=site, external_reference=ref).exists():
            raise serializers.ValidationError({"external_reference": ["an order with this reference already exists"]})
        return attrs


class OrderLineSerializer(serializers.ModelSerializer):
    service_code = serializers.CharField(source="service.code", read_only=True)
    estimated_minutes = serializers.DecimalField(max_digits=14, decimal_places=2, read_only=True)

    class Meta:
        model = OrderLine
        fields = ["id", "service_code", "variant", "quantity", "window_start", "window_end", "deadline", "priority",
                  "status", "unit_price", "vat_rule", "standard_minutes", "estimated_minutes", "delivered_qty",
                  "accepted_qty"]
        read_only_fields = fields


class ServiceOrderSerializer(serializers.ModelSerializer):
    lines = OrderLineSerializer(many=True, read_only=True)
    site_id = serializers.UUIDField(source="site.id", read_only=True)
    client_id = serializers.UUIDField(source="client.id", read_only=True)

    class Meta:
        model = ServiceOrder
        fields = ["id", "client_id", "site_id", "contract_version", "service_date", "status", "priority",
                  "external_reference", "notes", "submitted_at", "accepted_at", "status_reason", "lines", "version",
                  "created_at", "updated_at"]
        read_only_fields = fields


class ChangeRequestInputSerializer(serializers.Serializer):
    kind = serializers.ChoiceField(choices=ChangeRequest.Kind.choices)
    changes = serializers.ListField(child=serializers.DictField(), required=False, default=list)
    reason = serializers.CharField(required=False, allow_blank=True, default="")


class ChangeRequestSerializer(serializers.ModelSerializer):
    class Meta:
        model = ChangeRequest
        fields = ["id", "order", "kind", "changes", "reason", "status", "after_cutoff", "cutoff_at", "penalty_amount",
                  "requested_by", "decided_by", "decided_at", "decision_reason", "version", "created_at"]
        read_only_fields = fields
