"""Outbox events → in-app notifications and, when SMTP is configured, email."""

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.mail import send_mail
from django.db.models import Q
from django.utils import timezone

from apps.access.roles import Role
from apps.core import outbox

from .models import Notification

APP = "Apri l'app per i dettagli."
CONSOLE = "Apri la console per i dettagli."
COORDINATOR, HOTEL, WORKER = Role.COORDINATOR, Role.HOTEL, Role.WORKER

# event: (recipient, title, body, also by email)
MESSAGES = {
    "assignment.published": (WORKER, "Nuovo turno", APP, True),
    "assignment.reminder": (WORKER, "Promemoria: turno in arrivo", APP, True),
    "assignment.cancelled": (WORKER, "Turno annullato", APP, True),
    "assignment.replaced": (WORKER, "Turno riassegnato", APP, True),
    "assignment.declined": (COORDINATOR, "Turno rifiutato", CONSOLE, True),
    "replacement.needed": (COORDINATOR, "Serve una sostituzione", CONSOLE, True),
    "absence.recorded": (COORDINATOR, "Assenza registrata", CONSOLE, False),
    "planning.coverage_gap": (COORDINATOR, "Turni non coperti", CONSOLE, True),
    "order.submitted": (COORDINATOR, "Nuovo ordine", CONSOLE, True),
    "order.changed": (COORDINATOR, "Ordine modificato", CONSOLE, True),
    "order.change_request_pending": (COORDINATOR, "Richiesta di variazione da valutare", CONSOLE, True),
    "dispute.opened": (COORDINATOR, "Nuova contestazione", CONSOLE, True),
    "incident.reported": (COORDINATOR, "Nuova segnalazione", CONSOLE, True),
    "order.accepted": (HOTEL, "Ordine accettato", CONSOLE, True),
    "order.rejected": (HOTEL, "Ordine rifiutato", CONSOLE, True),
    "order.quality_review": (HOTEL, "Servizio completato: conferma il risultato", CONSOLE, True),
    "dispute.closed": (HOTEL, "Contestazione chiusa", CONSOLE, True),
    "invoice.sent": (HOTEL, "Nuovo documento fiscale", CONSOLE, True),
    "qualification.expiring": (Role.HR, "Formazione in scadenza", CONSOLE, True),
    "call_notice.cancellation_required": (Role.HR, "Annullare una comunicazione preventiva", CONSOLE, True),
    "invoice.overdue": (Role.FINANCE, "Fattura scaduta", CONSOLE, True),
    "payroll.approved": (Role.PAYROLL_CONSULTANT, "Export presenze disponibile", CONSOLE, True),
}


def _hotel_scope(event) -> Q | None:
    """Hotel users of the client (and site) the event is about."""
    from apps.finance.models import Invoice
    from apps.orders.models import ServiceOrder
    from apps.quality.models import Dispute

    p = event.payload
    if "dispute_id" in p:
        d = Dispute.objects.select_related("order").filter(pk=p["dispute_id"]).first()
        client, site = (d.order.client_id, d.order.site_id) if d else (None, None)
    elif "invoice_id" in p:
        i = Invoice.objects.select_related("contract").filter(pk=p["invoice_id"]).first()
        client, site = (i.client_id, i.contract.site_id) if i else (None, None)
    else:
        o = ServiceOrder.objects.filter(pk=p.get("order_id")).first()
        client, site = (o.client_id, o.site_id) if o else (None, None)
    if client is None:
        return None
    return Q(memberships__client=client) & (Q(memberships__sites__isnull=True) | Q(memberships__sites=site))


def recipients(event, target):
    users = get_user_model().objects.filter(is_active=True)
    if target == WORKER:
        return users.filter(worker_profile=event.payload.get("worker_id"), worker_profile__active=True)
    match = Q(memberships__organization=event.organization_id, memberships__role=target, memberships__active=True)
    if target == HOTEL:
        scope = _hotel_scope(event)
        if scope is None:
            return users.none()
        match &= scope
    return users.filter(match).distinct()


def deliver(event) -> None:
    target, title, body, by_email = MESSAGES[event.event_type]
    for user in recipients(event, target):
        note, _ = Notification.objects.get_or_create(
            event=event, user=user, defaults={"organization_id": event.organization_id, "kind": event.event_type,
                                              "title": title, "body": body})
        if by_email and settings.EMAIL_HOST and user.email and note.emailed_at is None:
            send_mail(f"[Daphne] {title}", f"{body}\n\n{settings.PUBLIC_URL}", None, [user.email])
            Notification.objects.filter(pk=note.pk).update(emailed_at=timezone.now())


for _event_type in MESSAGES:
    outbox.register(_event_type)(deliver)
