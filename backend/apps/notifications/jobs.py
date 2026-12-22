"""Periodic jobs, run every few minutes by cron, a container or a Worker trigger.
Each one is idempotent; one failing does not stop the others."""

import logging
from datetime import timedelta

from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.core import outbox
from apps.core.models import OutboxEvent

logger = logging.getLogger(__name__)


def emit_once(event_type, *, aggregate, key, payload) -> int:
    if OutboxEvent.objects.filter(idempotency_key=key).exists():
        return 0
    try:
        with transaction.atomic():
            outbox.emit(event_type, aggregate=aggregate, idempotency_key=key, payload=payload)
    except IntegrityError:
        return 0
    return 1


def shift_reminders() -> int:
    from apps.planning.models import Assignment

    now = timezone.now()
    due = Assignment.objects.filter(status__in=["offered", "confirmed"], starts_at__gt=now, starts_at__lte=now + timedelta(hours=24))
    return sum(emit_once("assignment.reminder", aggregate=a, key=f"assignment.reminder:{a.pk}",
                         payload={"assignment_id": str(a.pk), "worker_id": str(a.worker_id)}) for a in due)


def overdue_invoices() -> int:
    from apps.finance.models import Invoice

    late = Invoice.objects.filter(kind="invoice", status__in=Invoice.ISSUED, due_date__lt=timezone.localdate()).exclude(
        payment_status="paid")
    return sum(emit_once("invoice.overdue", aggregate=i, key=f"invoice.overdue:{i.pk}",
                         payload={"invoice_id": str(i.pk)}) for i in late)


def run_all() -> dict:
    from apps.crm.services import expire_due_quotes
    from apps.orders.recurring import generate_all

    jobs = {"recurring_orders": generate_all, "expired_quotes": expire_due_quotes, "reminders": shift_reminders,
            "overdue_invoices": overdue_invoices,
            "qualifications": lambda: call_command("check_expiring_qualifications") or 0,
            "outbox": outbox.process_pending}
    result = {}
    for name, job in jobs.items():
        try:
            result[name] = job()
        except Exception:  # noqa: BLE001
            logger.exception("Job %s failed", name)
            result[name] = "failed"
    return result
