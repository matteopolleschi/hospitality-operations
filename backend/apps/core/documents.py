"""Private document storage (R2 in production, see settings.STORAGES)."""

import hashlib
import re
import uuid

from django.conf import settings
from django.core.files.storage import default_storage

from .errors import DomainError, ErrorCode
from .models import Document

ALLOWED_CONTENT_TYPES = {
    "application/pdf", "image/png", "image/jpeg", "text/plain", "text/csv", "application/xml", "text/xml",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}
_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


def safe_filename(name: str) -> str:
    name = _SAFE.sub("_", name.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]).strip("._") or "file"
    return name[-120:]


def store_document(actor, uploaded, *, classification: str, retention_category: str = "") -> Document:
    if uploaded.size > settings.DOCUMENT_MAX_BYTES:
        raise DomainError(ErrorCode.VALIDATION_ERROR, "File too large.", fields={"file": ["too large"]})
    content_type = (uploaded.content_type or "").split(";")[0].strip().lower()
    if content_type not in ALLOWED_CONTENT_TYPES:
        raise DomainError(ErrorCode.VALIDATION_ERROR, "File type not allowed.", fields={"file": [content_type or "unknown"]})
    digest = hashlib.sha256()
    for chunk in uploaded.chunks():
        digest.update(chunk)
    uploaded.seek(0)
    filename = safe_filename(uploaded.name)
    key = f"org/{actor.organization.pk}/documents/{uuid.uuid4()}/{filename}"
    # Blob first, metadata second: a failure leaves at worst an unreferenced object, never a dangling record.
    stored_key = default_storage.save(key, uploaded)
    return Document.objects.create(
        organization=actor.organization, storage_key=stored_key, filename=filename, content_type=content_type,
        size_bytes=uploaded.size, sha256=digest.hexdigest(), classification=classification,
        retention_category=retention_category, uploaded_by_id=actor.user.pk,
    )
