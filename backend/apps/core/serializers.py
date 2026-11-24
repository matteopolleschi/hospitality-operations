import uuid

from rest_framework import serializers

from .models import AuditEvent, Document


class AuditEventSerializer(serializers.ModelSerializer):
    class Meta:
        model = AuditEvent
        fields = ["id", "occurred_at", "actor_user_id", "actor_repr", "actor_roles", "event", "object_type",
                  "object_id", "reason", "correlation_id", "data"]
        read_only_fields = fields


class DocumentSerializer(serializers.ModelSerializer):
    class Meta:
        model = Document
        fields = ["id", "storage_key", "filename", "content_type", "size_bytes", "sha256", "classification",
                  "retention_category", "created_at"]
        read_only_fields = ["storage_key"]

    def create(self, validated_data):
        org = validated_data["organization"]
        validated_data["storage_key"] = f"org/{org.pk}/documents/{uuid.uuid4()}"
        return super().create(validated_data)
