import re
import uuid

from . import rls
from .context import reset_correlation_id, set_correlation_id

_SAFE = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")


class CorrelationIdMiddleware:
    """Propagates X-Correlation-ID (or generates one) for logs, audit and errors."""

    header = "HTTP_X_CORRELATION_ID"

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        incoming = request.META.get(self.header, "")
        cid = incoming if _SAFE.match(incoming) else str(uuid.uuid4())
        token = set_correlation_id(cid)
        request.correlation_id = cid
        try:
            response = self.get_response(request)
        finally:
            rls.clear()
            reset_correlation_id(token)
        response["X-Correlation-ID"] = cid
        return response
