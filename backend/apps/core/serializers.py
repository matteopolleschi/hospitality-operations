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
        fields = ["id", "filename", "content_type", "size_bytes", "sha256", "classification", "retention_category",
                  "created_at"]
        read_only_fields = fields


class DocumentUploadSerializer(serializers.Serializer):
    file = serializers.FileField()
    classification = serializers.ChoiceField(choices=Document.Classification.choices,
                                             default=Document.Classification.CONFIDENTIAL)
    retention_category = serializers.CharField(required=False, allow_blank=True, default="", max_length=64)
