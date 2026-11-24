from rest_framework import mixins
from rest_framework.pagination import CursorPagination

from apps.access.api import TenantViewSet
from apps.access.roles import Role

from . import audit
from .models import AuditEvent, Document
from .serializers import AuditEventSerializer, DocumentSerializer


class AuditPagination(CursorPagination):
    ordering = "-occurred_at"
    page_size = 100


class AuditEventViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, TenantViewSet):
    serializer_class = AuditEventSerializer
    pagination_class = AuditPagination
    action_roles = {"list": {Role.ADMIN}, "retrieve": {Role.ADMIN}}

    queryset = AuditEvent.objects.none()

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return AuditEvent.objects.none()
        qs = AuditEvent.objects.filter(organization_id=self.actor.organization.id)
        for param in ("event", "object_type", "object_id", "correlation_id"):
            if self.request.query_params.get(param):
                qs = qs.filter(**{param: self.request.query_params[param]})
        return qs


class DocumentViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, mixins.CreateModelMixin, TenantViewSet):
    """Document metadata registry. Upload/download via short-lived signed URLs
    is handled by the storage adapter (not part of this sprint)."""

    queryset = Document.objects.all()
    serializer_class = DocumentSerializer
    action_roles = {k: {Role.ADMIN, Role.SALES} for k in ("list", "retrieve", "create")}

    def perform_create(self, serializer):
        doc = serializer.save(organization=self.actor.organization, uploaded_by_id=self.actor.user.pk)
        audit.record("document.registered", actor=self.actor, obj=doc, data={"classification": doc.classification})
