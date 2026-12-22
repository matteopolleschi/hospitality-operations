"""Transactional outbox with a pluggable handler registry.

Handlers are adapters (email, payroll consultant, invoicing/SDI, PMS...).
They must be idempotent: the outbox guarantees at-least-once delivery.
"""

import logging
import uuid
from datetime import timedelta
from typing import Callable

from django.utils import timezone

from .context import get_correlation_id
from .db import changed
from .models import OutboxEvent

logger = logging.getLogger(__name__)

Handler = Callable[[OutboxEvent], None]
_handlers: dict[str, list[Handler]] = {}

MAX_RETRIES = 8


def register(event_type: str):
    def deco(fn: Handler) -> Handler:
        _handlers.setdefault(event_type, []).append(fn)
        return fn

    return deco


def emit(event_type: str, *, aggregate, payload: dict | None = None, idempotency_key: str | None = None) -> OutboxEvent:
    return OutboxEvent.objects.create(
        organization_id=aggregate.organization_id,
        event_type=event_type,
        aggregate_type=aggregate._meta.label,
        aggregate_id=str(aggregate.pk),
        payload=payload or {},
        idempotency_key=idempotency_key or f"{event_type}:{aggregate.pk}:{uuid.uuid4()}",
        available_at=timezone.now(),
        correlation_id=get_correlation_id(),
    )


LEASE = timedelta(minutes=5)


def _claim(event_id, now) -> bool:
    """Lease an event with a single atomic UPDATE (works without transactions, e.g. D1)."""
    return changed(OutboxEvent.objects.filter(
        pk=event_id, status__in=[OutboxEvent.Status.PENDING, OutboxEvent.Status.PROCESSING], available_at__lte=now,
    ).update(status=OutboxEvent.Status.PROCESSING, available_at=now + LEASE))


def process_pending(batch_size: int = 100) -> int:
    """Deliver due events. Expired leases (crashed worker) are picked up again."""
    now = timezone.now()
    candidates = list(
        OutboxEvent.objects.filter(
            status__in=[OutboxEvent.Status.PENDING, OutboxEvent.Status.PROCESSING], available_at__lte=now,
        ).order_by("available_at").values_list("pk", flat=True)[:batch_size]
    )
    processed = 0
    for event_id in candidates:
        if not _claim(event_id, now):
            continue  # another worker got it
        event = OutboxEvent.objects.get(pk=event_id)
        try:
            for handler in _handlers.get(event.event_type, []):
                handler(event)
        except Exception as exc:  # noqa: BLE001 - adapters may fail arbitrarily
            event.retry_count += 1
            event.last_error = repr(exc)[:2000]
            if event.retry_count >= MAX_RETRIES:
                event.status = OutboxEvent.Status.FAILED
            else:
                event.status = OutboxEvent.Status.PENDING
                event.available_at = timezone.now() + timedelta(seconds=30 * 2**event.retry_count)
            logger.warning("Outbox event %s failed (%s)", event.pk, exc)
        else:
            event.status = OutboxEvent.Status.DONE
            event.processed_at = timezone.now()
        event.save(update_fields=["status", "retry_count", "last_error", "available_at", "processed_at", "updated_at"])
        processed += 1
    return processed
