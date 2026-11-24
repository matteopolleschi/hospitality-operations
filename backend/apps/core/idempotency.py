"""Idempotency-Key support for command endpoints (§8).

The record is inserted *before* running the command inside the same
transaction; on PostgreSQL a concurrent request with the same key blocks on
the unique index until the first one commits, then replays its response.
"""

import hashlib
import json
from datetime import timedelta
from functools import wraps

from django.core.serializers.json import DjangoJSONEncoder
from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework.response import Response

from .db import supports_transactions
from .errors import DomainError, ErrorCode
from .models import IdempotencyRecord


def _hash(request) -> str:
    payload = json.dumps(request.data, sort_keys=True, cls=DjangoJSONEncoder, default=str)
    return hashlib.sha256(f"{request.method}:{request.path}:{payload}".encode()).hexdigest()


def _replay(record: IdempotencyRecord, request_hash: str) -> Response:
    if record.request_hash != request_hash:
        raise DomainError(
            ErrorCode.IDEMPOTENCY_KEY_REUSED,
            "Idempotency-Key was already used with a different request.",
            status_code=422,
        )
    response = Response(record.response_body, status=record.status_code)
    response["Idempotent-Replayed"] = "true"
    return response


def idempotent(scope: str):
    def decorator(fn):
        @wraps(fn)
        def wrapper(view, request, *args, **kwargs):
            key = request.headers.get("Idempotency-Key")
            if not key:
                return fn(view, request, *args, **kwargs)
            if len(key) > 128:
                raise DomainError(ErrorCode.VALIDATION_ERROR, "Idempotency-Key too long.")
            actor = view.actor
            full_scope = f"{scope}:{kwargs.get('pk', '')}"
            request_hash = _hash(request)
            lookup = dict(organization=actor.organization, user_id=actor.user.pk, key=key, scope=full_scope)

            existing = IdempotencyRecord.objects.filter(**lookup).first()
            if existing is not None and existing.status_code:
                return _replay(existing, request_hash)
            if not supports_transactions():
                return _run_without_transactions(fn, view, request, args, kwargs, lookup, request_hash, existing)
            try:
                with transaction.atomic():
                    with transaction.atomic():
                        record = IdempotencyRecord.objects.create(request_hash=request_hash, **lookup)
                    response = fn(view, request, *args, **kwargs)
                    if 200 <= response.status_code < 300:
                        record.status_code = response.status_code
                        record.response_body = json.loads(json.dumps(response.data, cls=DjangoJSONEncoder))
                        record.save(update_fields=["status_code", "response_body", "updated_at"])
                    else:
                        transaction.set_rollback(True)
                    return response
            except IntegrityError:
                existing = IdempotencyRecord.objects.filter(**lookup).first()
                if existing is None or not existing.status_code:
                    raise
                return _replay(existing, request_hash)

        return wrapper

    return decorator


ABANDONED_AFTER = timedelta(minutes=2)


def _store(record, response):
    record.status_code = response.status_code
    record.response_body = json.loads(json.dumps(response.data, cls=DjangoJSONEncoder))
    record.save(update_fields=["status_code", "response_body", "updated_at"])


def _run_without_transactions(fn, view, request, args, kwargs, lookup, request_hash, existing):
    """D1 path: a placeholder row (unique key) marks the command as in flight.

    A concurrent duplicate gets 409 IDEMPOTENCY_IN_PROGRESS instead of
    blocking; a placeholder older than ABANDONED_AFTER (crashed request) is
    discarded. Failed commands remove the placeholder so the key can be retried.
    """
    if existing is not None and existing.created_at < timezone.now() - ABANDONED_AFTER:
        IdempotencyRecord.objects.filter(pk=existing.pk, status_code=0).delete()
    try:
        record = IdempotencyRecord.objects.create(request_hash=request_hash, **lookup)
    except IntegrityError:
        existing = IdempotencyRecord.objects.filter(**lookup).first()
        if existing is not None and existing.status_code:
            return _replay(existing, request_hash)
        raise DomainError("IDEMPOTENCY_IN_PROGRESS", "A request with this Idempotency-Key is in progress.",
                          status_code=409)
    try:
        response = fn(view, request, *args, **kwargs)
    except BaseException:
        record.delete()
        raise
    if 200 <= response.status_code < 300:
        _store(record, response)
    else:
        record.delete()
    return response
