from django.db import transaction
from django.utils import timezone

from apps.core import audit, outbox
from apps.core.errors import DomainError, ErrorCode
from apps.core.state import StateMachine
from apps.core.versioning import check_version

from .models import Lead, LeadStageChange, Quote, QuoteLine

QUOTE_MACHINE = StateMachine(
    "quote",
    {
        Quote.Status.DRAFT: {Quote.Status.SENT},
        Quote.Status.SENT: {Quote.Status.ACCEPTED, Quote.Status.REJECTED, Quote.Status.EXPIRED, Quote.Status.SUPERSEDED},
        Quote.Status.REJECTED: {Quote.Status.SUPERSEDED},
        Quote.Status.EXPIRED: {Quote.Status.SUPERSEDED},
    },
)


# ---------------------------------------------------------------------- leads


@transaction.atomic
def change_lead_stage(actor, lead: Lead, stage: str, *, expected_version: int, reason: str = "") -> Lead:
    lead = Lead.objects.select_for_update().get(pk=lead.pk)
    check_version(lead, expected_version)
    if stage not in Lead.Stage.values:
        raise DomainError(ErrorCode.VALIDATION_ERROR, "Unknown stage.", fields={"stage": ["invalid choice"]})
    if lead.stage in Lead.TERMINAL_STAGES:
        raise DomainError(ErrorCode.INVALID_TRANSITION, f"Lead is {lead.stage} and cannot change stage.", status_code=409)
    if stage == lead.stage:
        return lead
    if stage in Lead.QUALIFIED_STAGES:
        missing = {}
        if lead.site_id is None:
            missing["site"] = ["required to qualify a lead"]
        if not lead.expected_monthly_volume:
            missing["expected_monthly_volume"] = ["required to qualify a lead"]
        if missing:
            raise DomainError(ErrorCode.LEAD_NOT_QUALIFIABLE, "A qualified lead needs a site and a volume.", fields=missing)
    LeadStageChange.objects.create(
        organization=lead.organization, lead=lead, from_stage=lead.stage, to_stage=stage,
        changed_by=actor.user, reason=reason,
    )
    previous = lead.stage
    lead.stage = stage
    lead.bump_version()
    lead.save()
    audit.record("lead.stage_changed", actor=actor, obj=lead, reason=reason, data={"from": previous, "to": stage})
    return lead


# --------------------------------------------------------------------- quotes


def _ensure_draft(quote: Quote):
    if quote.status != Quote.Status.DRAFT:
        raise DomainError(ErrorCode.QUOTE_IMMUTABLE, "Only draft quotes can be modified; create a revision.",
                          status_code=409)


@transaction.atomic
def replace_quote_lines(quote: Quote, lines: list[dict]) -> None:
    _ensure_draft(quote)
    quote.lines.all().delete()
    for line in lines:
        QuoteLine.objects.create(organization=quote.organization, quote=quote, **line)


@transaction.atomic
def send_quote(actor, quote: Quote, *, expected_version: int) -> Quote:
    quote = Quote.objects.select_for_update().get(pk=quote.pk)
    check_version(quote, expected_version)
    QUOTE_MACHINE.assert_can(quote.status, Quote.Status.SENT)
    lines = list(quote.lines.select_related("service"))
    if not lines:
        raise DomainError(ErrorCode.VALIDATION_ERROR, "A quote needs at least one line.", fields={"lines": ["empty"]})
    if quote.valid_until < timezone.localdate():
        raise DomainError(ErrorCode.QUOTE_EXPIRED, "valid_until is in the past.", fields={"valid_until": ["past"]})
    # Freeze prices and estimated cost: lines become immutable once sent (CRM-02).
    for line in lines:
        line.standard_minutes = line.service.minutes_for(line.variant)
        line.save(update_fields=["standard_minutes", "updated_at"])
    quote.status = Quote.Status.SENT
    quote.sent_at = timezone.now()
    quote.bump_version()
    quote.save()
    audit.record("quote.sent", actor=actor, obj=quote)
    outbox.emit("quote.sent", aggregate=quote, payload={"quote_id": str(quote.pk), "revision": quote.revision})
    return quote


def accept_quote(actor, quote: Quote, *, expected_version: int):
    """Accept a sent quote. Creates a *draft* contract; never activates it."""
    from apps.contracts.services import create_contract_from_quote

    expired = False
    with transaction.atomic():
        quote = Quote.objects.select_for_update().get(pk=quote.pk)
        check_version(quote, expected_version)
        QUOTE_MACHINE.assert_can(quote.status, Quote.Status.ACCEPTED)
        if quote.valid_until < timezone.localdate():
            quote.status = Quote.Status.EXPIRED
            quote.bump_version()
            quote.save()
            audit.record("quote.expired", actor=actor, obj=quote)
            expired = True
        else:
            quote.status = Quote.Status.ACCEPTED
            quote.decided_at = timezone.now()
            quote.decided_by = actor.user
            quote.bump_version()
            quote.save()
            contract = create_contract_from_quote(actor, quote)
            audit.record("quote.accepted", actor=actor, obj=quote, data={"contract_id": str(contract.pk)})
            outbox.emit("quote.accepted", aggregate=quote, payload={"contract_id": str(contract.pk)})
    if expired:
        raise DomainError(ErrorCode.QUOTE_EXPIRED, "The quote has expired; create a revision.", status_code=409)
    return quote, contract


@transaction.atomic
def reject_quote(actor, quote: Quote, *, expected_version: int, reason: str) -> Quote:
    quote = Quote.objects.select_for_update().get(pk=quote.pk)
    check_version(quote, expected_version)
    QUOTE_MACHINE.assert_can(quote.status, Quote.Status.REJECTED)
    quote.status = Quote.Status.REJECTED
    quote.decided_at = timezone.now()
    quote.decided_by = actor.user
    quote.decision_reason = reason
    quote.bump_version()
    quote.save()
    audit.record("quote.rejected", actor=actor, obj=quote, reason=reason)
    return quote


@transaction.atomic
def revise_quote(actor, quote: Quote, *, expected_version: int) -> Quote:
    """A revision is a new quote (revision+1) in draft; the original is superseded."""
    quote = Quote.objects.select_for_update().get(pk=quote.pk)
    check_version(quote, expected_version)
    QUOTE_MACHINE.assert_can(quote.status, Quote.Status.SUPERSEDED)
    new = Quote.objects.create(
        organization=quote.organization, client=quote.client, site=quote.site, lead=quote.lead,
        quote_group=quote.quote_group, revision=quote.revision + 1, supersedes=quote,
        valid_until=max(quote.valid_until, timezone.localdate()), notes=quote.notes,
    )
    for line in quote.lines.all():
        QuoteLine.objects.create(
            organization=quote.organization, quote=new, service=line.service, variant=line.variant,
            expected_qty=line.expected_qty, unit_price=line.unit_price, estimated_unit_cost=line.estimated_unit_cost,
        )
    quote.status = Quote.Status.SUPERSEDED
    quote.bump_version()
    quote.save()
    audit.record("quote.revised", actor=actor, obj=quote, data={"new_quote_id": str(new.pk), "revision": new.revision})
    return new


def expire_due_quotes(today=None) -> int:
    today = today or timezone.localdate()
    count = 0
    for quote in Quote.objects.filter(status=Quote.Status.SENT, valid_until__lt=today):
        with transaction.atomic():
            locked = Quote.objects.select_for_update().get(pk=quote.pk)
            if locked.status != Quote.Status.SENT:
                continue
            locked.status = Quote.Status.EXPIRED
            locked.bump_version()
            locked.save()
            audit.record("quote.expired", obj=locked, reason="valid_until elapsed")
            count += 1
    return count
