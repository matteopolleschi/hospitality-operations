from rest_framework import serializers

from .models import SLA, Service, ServiceVariant


class ServiceVariantSerializer(serializers.ModelSerializer):
    class Meta:
        model = ServiceVariant
        fields = ["id", "code", "name", "standard_minutes", "active"]


class SLASerializer(serializers.ModelSerializer):
    class Meta:
        model = SLA
        fields = ["id", "name", "acceptance_window_hours", "quality_target_pct", "notes"]


class ServiceSerializer(serializers.ModelSerializer):
    variants = ServiceVariantSerializer(many=True, required=False)
    slas = SLASerializer(many=True, read_only=True)

    class Meta:
        model = Service
        fields = [
            "id", "code", "name", "category", "unit", "standard_minutes", "checklist_template_ref",
            "active", "variants", "slas", "version", "created_at", "updated_at",
        ]
        read_only_fields = ["version"]

    def validate_code(self, value):
        actor = self.context["actor"]
        qs = Service.objects.filter(organization=actor.organization, code=value)
        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError("A service with this code already exists.")
        return value

    def create(self, validated_data):
        variants = validated_data.pop("variants", [])
        service = Service.objects.create(**validated_data)
        for v in variants:
            ServiceVariant.objects.create(service=service, organization=service.organization, **v)
        return service

    def update(self, instance, validated_data):
        validated_data.pop("variants", None)  # variants are managed through their own endpoint
        for k, v in validated_data.items():
            setattr(instance, k, v)
        instance.bump_version()
        instance.save()
        return instance
