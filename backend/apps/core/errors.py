"""Machine-readable error contract: {code, detail, fields, correlation_id}."""

import logging

from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.http import Http404
from rest_framework import exceptions, status
from rest_framework.response import Response
from rest_framework.views import exception_handler as drf_exception_handler
from rest_framework.views import set_rollback

from .context import get_correlation_id

logger = logging.getLogger(__name__)


class ErrorCode:
    VALIDATION_ERROR = "VALIDATION_ERROR"
    NOT_FOUND = "NOT_FOUND"
    FORBIDDEN = "FORBIDDEN"
    FORBIDDEN_FIELD = "FORBIDDEN_FIELD"
    NOT_AUTHENTICATED = "NOT_AUTHENTICATED"
    INVALID_TRANSITION = "INVALID_TRANSITION"
    VERSION_REQUIRED = "VERSION_REQUIRED"
    VERSION_CONFLICT = "VERSION_CONFLICT"
    IDEMPOTENCY_KEY_REUSED = "IDEMPOTENCY_KEY_REUSED"
    ORGANIZATION_REQUIRED = "ORGANIZATION_REQUIRED"
    # Domain codes from the specification (§8)
    CONTRACT_INACTIVE = "CONTRACT_INACTIVE"
    CONTRACT_IMMUTABLE = "CONTRACT_IMMUTABLE"
    CONTRACT_PREREQUISITES_MISSING = "CONTRACT_PREREQUISITES_MISSING"
    CONTRACT_OVERLAP = "CONTRACT_OVERLAP"
    RATE_NOT_FOUND = "RATE_NOT_FOUND"
    RATE_OVERLAP = "RATE_OVERLAP"
    CAPACITY_GAP = "CAPACITY_GAP"
    SHIFT_OVERLAP = "SHIFT_OVERLAP"
    QUALIFICATION_EXPIRED = "QUALIFICATION_EXPIRED"
    CALL_NOTICE_REQUIRED = "CALL_NOTICE_REQUIRED"
    ACCEPTANCE_EXCEEDS_DELIVERY = "ACCEPTANCE_EXCEEDS_DELIVERY"
    ALREADY_BILLED = "ALREADY_BILLED"
    QUOTE_EXPIRED = "QUOTE_EXPIRED"
    QUOTE_IMMUTABLE = "QUOTE_IMMUTABLE"
    LEAD_NOT_QUALIFIABLE = "LEAD_NOT_QUALIFIABLE"
    CUTOFF_PASSED = "CUTOFF_PASSED"
    REASON_REQUIRED = "REASON_REQUIRED"


class DomainError(Exception):
    """A business-rule violation surfaced to API clients with a stable code."""

    def __init__(self, code: str, detail: str, *, fields: dict | None = None, status_code: int = 400):
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.fields = fields or {}
        self.status_code = status_code


class VersionConflict(DomainError):
    def __init__(self, expected, actual):
        super().__init__(
            ErrorCode.VERSION_CONFLICT,
            f"Version mismatch: expected {expected}, current is {actual}.",
            fields={"version": [f"current version is {actual}"]},
            status_code=status.HTTP_409_CONFLICT,
        )


class InvalidTransition(DomainError):
    def __init__(self, machine: str, source: str, target: str):
        super().__init__(
            ErrorCode.INVALID_TRANSITION,
            f"{machine}: transition {source} → {target} is not allowed.",
            status_code=status.HTTP_409_CONFLICT,
        )


def _body(code, detail, fields=None):
    return {"code": code, "detail": detail, "fields": fields or {}, "correlation_id": get_correlation_id()}


def _audit_denied(context, detail):
    from .audit import record

    request = context.get("request")
    view = context.get("view")
    actor = getattr(request, "_actor", None) if request is not None else None
    user = getattr(request, "user", None)
    try:
        record(
            "access.denied",
            organization_id=getattr(getattr(actor, "organization", None), "id", None),
            user=user if getattr(user, "is_authenticated", False) else None,
            roles=sorted(actor.roles) if actor else [],
            object_type=type(view).__name__ if view else "",
            reason=str(detail),
            data={
                "method": getattr(request, "method", ""),
                "path": getattr(request, "path", ""),
                "action": getattr(view, "action", None),
            },
        )
    except Exception:  # pragma: no cover - audit failure must not mask the 403
        logger.exception("Failed to record access.denied audit event")


def exception_handler(exc, context):
    if isinstance(exc, DomainError):
        set_rollback()
        if exc.code in {ErrorCode.FORBIDDEN, ErrorCode.FORBIDDEN_FIELD}:
            _audit_denied(context, exc.detail)
        return Response(_body(exc.code, exc.detail, exc.fields), status=exc.status_code)

    if isinstance(exc, Http404):
        exc = exceptions.NotFound()
    elif isinstance(exc, DjangoPermissionDenied):
        exc = exceptions.PermissionDenied()

    response = drf_exception_handler(exc, context)
    if response is None:
        return None

    if isinstance(exc, exceptions.ValidationError):
        data = response.data
        fields = data if isinstance(data, dict) else {"non_field_errors": data}
        response.data = _body(ErrorCode.VALIDATION_ERROR, "Validation failed.", fields)
        return response

    if isinstance(exc, (exceptions.NotAuthenticated, exceptions.AuthenticationFailed)):
        code = ErrorCode.NOT_AUTHENTICATED
    elif isinstance(exc, exceptions.PermissionDenied):
        code = ErrorCode.FORBIDDEN
        _audit_denied(context, exc.detail)
    elif isinstance(exc, exceptions.NotFound):
        code = ErrorCode.NOT_FOUND
    else:
        code = str(getattr(exc, "default_code", "error")).upper()
    detail = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
    response.data = _body(code, detail)
    return response
