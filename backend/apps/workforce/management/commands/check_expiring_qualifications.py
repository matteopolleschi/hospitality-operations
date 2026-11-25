"""Queue 'qualification.expiring' notifications (§9 'scadenza formazione'). Run daily."""

import datetime as dt

from django.core.management.base import BaseCommand
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.core import outbox
from apps.core.models import OutboxEvent
from apps.workforce.models import WorkerQualification


class Command(BaseCommand):
    help = "Emit outbox events for qualifications expiring within N days (idempotent per day)."

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=30)

    def handle(self, *args, **options):
        today = timezone.localdate()
        horizon = today + dt.timedelta(days=options["days"])
        due = WorkerQualification.objects.filter(status=WorkerQualification.Status.VALID, expires_on__gte=today,
                                                 expires_on__lte=horizon, worker__active=True)
        sent = 0
        for wq in due.select_related("qualification"):
            key = f"qualification.expiring:{wq.pk}:{today.isoformat()}"
            if OutboxEvent.objects.filter(idempotency_key=key).exists():
                continue  # already queued today
            try:
                with transaction.atomic():  # savepoint: a concurrent duplicate must not poison the transaction
                    outbox.emit("qualification.expiring", aggregate=wq, idempotency_key=key,
                                payload={"worker_id": str(wq.worker_id), "qualification": wq.qualification.code,
                                         "expires_on": wq.expires_on.isoformat()})
                sent += 1
            except IntegrityError:
                continue
        self.stdout.write(f"Queued {sent} notification(s)")
