from django.conf import settings
from django.core.files.storage import default_storage
from django.http import FileResponse, HttpResponseRedirect
from rest_framework import mixins
from rest_framework.decorators import action
from rest_framework.pagination import CursorPagination
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response

from apps.access.api import TenantViewSet
from apps.access.roles import Role

from . import audit
from .documents import store_document
from .models import AuditEvent, Document
from .serializers import (
    AuditEventSerializer,
    DocumentSerializer,
    DocumentUploadSerializer,
)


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


class DocumentViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, TenantViewSet):
    """Private documents. Upload is multipart (field ``file``); content is never
    exposed through a public bucket URL but streamed after an authorisation check
    (or, with the R2 S3 API, redirected to a 5-minute signed URL)."""

    queryset = Document.objects.all()
    serializer_class = DocumentSerializer
    parser_classes = [MultiPartParser, FormParser, JSONParser]
    STAFF = {Role.ADMIN, Role.SALES, Role.FINANCE, Role.COORDINATOR}
    action_roles = {
        "list": STAFF | {Role.HOTEL}, "retrieve": STAFF | {Role.HOTEL}, "download": STAFF | {Role.HOTEL},
        "create": {Role.ADMIN, Role.SALES, Role.FINANCE},
    }

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return Document.objects.none()
        qs = Document.objects.filter(organization=self.actor.organization)
        if self.actor.is_internal:
            return qs
        if self.actor.is_hotel:  # only documents attached to the hotel's own contracts
            from apps.contracts.models import ContractAttachment

            attached = ContractAttachment.objects.filter(
                organization=self.actor.organization, contract_version__contract__client_id=self.actor.hotel_client_id,
            ).values("document_id")
            return qs.filter(pk__in=attached, classification__in=[Document.Classification.INTERNAL,
                                                                   Document.Classification.CONFIDENTIAL,
                                                                   Document.Classification.FISCAL])
        return qs.none()

    def create(self, request, *args, **kwargs):
        data = DocumentUploadSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        doc = store_document(self.actor, data.validated_data["file"],
                             classification=data.validated_data["classification"],
                             retention_category=data.validated_data["retention_category"])
        audit.record("document.uploaded", actor=self.actor, obj=doc,
                     data={"classification": doc.classification, "sha256": doc.sha256, "size": doc.size_bytes})
        return Response(DocumentSerializer(doc).data, status=201)

    @action(detail=True, methods=["get"])
    def download(self, request, pk=None):
        doc = self.get_object()
        audit.record("document.downloaded", actor=self.actor, obj=doc)
        if settings.DOCUMENT_STORAGE == "r2-s3":
            return HttpResponseRedirect(default_storage.url(doc.storage_key))
        response = FileResponse(default_storage.open(doc.storage_key, "rb"), as_attachment=True,
                                filename=doc.filename, content_type=doc.content_type or "application/octet-stream")
        response["Cache-Control"] = "private, no-store"
        response["X-Content-Type-Options"] = "nosniff"
        return response
