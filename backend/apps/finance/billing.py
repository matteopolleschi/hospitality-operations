"""Pre-invoices, fiscal submission, credit notes, payments (FIN-02..04)."""

import calendar
import datetime as dt
import uuid
from collections import defaultdict
from decimal import Decimal

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.contracts.models import ContractVersion
from apps.core import audit, outbox
from apps.core.db import lock_row
from apps.core.errors import DomainError, ErrorCode
from apps.core.locks import named_lock
from apps.core.state import StateMachine
from apps.orders import services as orders
from apps.orders.models import ChangeRequest, OrderLine, ServiceOrder

from .costing import q2, summed
from .models import (
    BillingAllocation,
    BillingBatch,
    Invoice,
    InvoiceLine,
    Payment,
    PaymentAllocation,
    TaxRule,
)
from .providers import ProviderTimeout, get_provider

I = Invoice.Status
AL = BillingAllocation.Status
INVOICE_MACHINE = StateMachine("invoice", {
    I.DRAFT: {I.APPROVED, I.DISCARDED},
    I.APPROVED: {I.SUBMITTED},
    I.SUBMITTED: {I.ACCEPTED, I.REJECTED, I.RECONCILING},
    I.RECONCILING: {I.ACCEPTED, I.REJECTED, I.APPROVED},
    I.REJECTED: {I.APPROVED, I.DISCARDED},
    I.ACCEPTED: {I.SENT},
})


def _state(detail):
    return DomainError(ErrorCode.INVALID_TRANSITION, detail, status_code=409)


def _transition(actor, invoice, target, *, reason="", **fields):
    INVOICE_MACHINE.assert_can(invoice.status, target)
    previous, invoice.status = invoice.status, target
    for k, v in fields.items():
        setattr(invoice, k, v)
    invoice.bump_version()
    invoice.save()
    audit.record(f"invoice.{target}", actor=actor, obj=invoice, reason=reason, data={"from": previous})
    outbox.emit(f"invoice.{target}", aggregate=invoice, payload={"invoice_id": str(invoice.pk)})


# ------------------------------------------------------------------ drafting


def _tax_rules(org, codes: set, purposes: set) -> tuple[dict, dict]:
    rules = {r.code: r for r in TaxRule.objects.filter(organization=org, validated_at__isnull=False)}
    by_purpose = {r.purpose: r for r in rules.values()}
    missing = sorted(c or "(empty)" for c in codes if c not in rules) + sorted(p for p in purposes if p not in by_purpose)
    if missing:
        raise DomainError("TAX_RULE_NOT_VALIDATED", "VAT treatment missing or not validated by the fiscal advisor.",
                          fields={"vat_rule": missing}, status_code=422)
    return rules, by_purpose


def _set_totals(invoice) -> None:
    """Round per line, then VAT on the total of each VAT treatment."""
    nets: dict = defaultdict(Decimal)
    for l in invoice.lines.all():
        nets[(l.tax_code, l.tax_rate)] += l.net
    invoice.net = sum(nets.values(), Decimal(0))
    invoice.tax = sum((q2(net * rate / 100) for (_, rate), net in nets.items()), Decimal(0))
    invoice.total = invoice.net + invoice.tax


def _full_month(start, end) -> bool:
    return start.day == 1 and (start.year, start.month) == (end.year, end.month) \
        and end.day == calendar.monthrange(end.year, end.month)[1]


def _minimum_due(contract, start, end, billed_now) -> tuple[Decimal, ContractVersion | None]:
    version = (contract.versions.filter(status__in=["active", "suspended", "ended"], valid_from__lte=end)
               .exclude(valid_to__lt=start).order_by("-valid_from").first())
    if version is None or not version.minimum_charge:
        return Decimal(0), version
    S = ServiceOrder.Status
    final = [S.BILLABLE, S.INVOICED, S.CANCELLED, S.REJECTED, S.DRAFT]
    if ServiceOrder.objects.filter(contract_version__contract=contract, service_date__range=(start, end)).exclude(
            status__in=final).exists():
        raise DomainError("ORDERS_STILL_OPEN", "Close every order of the month before billing the minimum.", status_code=409)
    already = summed(InvoiceLine.objects.filter(invoice__contract=contract, invoice__kind=Invoice.Kind.INVOICE,
                                          kind=InvoiceLine.Kind.SERVICE, order_line__order__service_date__range=(start, end),
                                                allocations__status__in=[AL.RESERVED, AL.ISSUED]), "net")
    return max(Decimal(0), version.minimum_charge - already - billed_now), version


def create_batch(actor, *, contract, period_start, period_end, include_minimum=False) -> Invoice:
    org = actor.organization
    if period_end < period_start or period_end >= timezone.localdate():
        raise DomainError(ErrorCode.VALIDATION_ERROR, "The period must be over.", fields={"period_end": ["invalid"]})
    if include_minimum and not _full_month(period_start, period_end):
        raise DomainError(ErrorCode.VALIDATION_ERROR, "The monthly minimum needs a full calendar month.",
                          fields={"include_minimum": ["full month required"]})
    with named_lock(org, f"billing:{contract.pk}") as lease:
        # A run interrupted on D1 left unpublished rows: allocations go with their lines.
        Invoice.objects.filter(contract=contract, status=I.BUILDING).delete()
        BillingBatch.objects.filter(contract=contract, status="building").delete()

        live = set(BillingAllocation.objects.filter(organization=org, status__in=[AL.RESERVED, AL.ISSUED])
                   .values_list("source_key", flat=True))
        lines = [l for l in OrderLine.objects.filter(
            order__contract_version__contract=contract, order__status=ServiceOrder.Status.BILLABLE,
            order__service_date__range=(period_start, period_end), status=OrderLine.Status.ACTIVE, accepted_qty__gt=0,
        ).select_related("order", "service").order_by("order__service_date", "service__code", "pk") if f"line:{l.pk}" not in live]
        penalties = [c for c in ChangeRequest.objects.filter(
            order__contract_version__contract=contract, status=ChangeRequest.Status.APPROVED, penalty_amount__gt=0,
            order__service_date__range=(period_start, period_end),
        ).select_related("order").order_by("created_at") if f"penalty:{c.pk}" not in live]

        services_net = sum((q2(l.accepted_qty * l.unit_price) for l in lines), Decimal(0))
        minimum, version = Decimal(0), None
        minimum_key = f"minimum:{contract.pk}:{period_start:%Y-%m}"
        if include_minimum and minimum_key not in live:
            minimum, version = _minimum_due(contract, period_start, period_end, services_net)
        if not lines and not penalties and not minimum:
            billed = InvoiceLine.objects.filter(
                invoice__contract=contract, allocations__status__in=[AL.RESERVED, AL.ISSUED],
                order_line__order__service_date__range=(period_start, period_end)).exists()
            raise DomainError(ErrorCode.ALREADY_BILLED if billed else "NOTHING_TO_BILL",
                              "No accepted result left to bill in this period.", status_code=409)
        purposes = ({"penalty"} if penalties else set()) | ({"minimum"} if minimum else set())
        rules, by_purpose = _tax_rules(org, {l.vat_rule for l in lines}, purposes)
        version = version or (lines[0].order if lines else penalties[0].order).contract_version

        try:
            with transaction.atomic():
                batch = BillingBatch.objects.create(organization=org, contract=contract, period_start=period_start,
                                                    period_end=period_end, include_minimum=include_minimum,
                                                    created_by=actor.user)
                invoice = Invoice.objects.create(organization=org, client=contract.client, contract=contract, batch=batch,
                                                 period_start=period_start, period_end=period_end,
                                                 payment_terms_days=version.payment_terms_days)
                sort = 0

                def add(kind, description, quantity, price, rule, key, order_line=None):
                    nonlocal sort
                    sort += 1
                    row = InvoiceLine.objects.create(
                        organization=org, invoice=invoice, kind=kind, description=description[:255], quantity=quantity,
                        unit_price=price, net=q2(quantity * price), tax_code=rule.code, tax_rate=rule.rate,
                        tax_nature=rule.nature, order_line=order_line, sort=sort)
                    BillingAllocation.objects.create(organization=org, source_key=key, invoice_line=row, quantity=quantity)

                for l in lines:
                    add("service", f"{l.service.name} {l.variant} {l.order.service_date:%d/%m/%Y}".replace("  ", " "),
                        l.accepted_qty, l.unit_price, rules[l.vat_rule], f"line:{l.pk}", l)
                for c in penalties:
                    add("penalty", f"Penale variazione tardiva ordine del {c.order.service_date:%d/%m/%Y}", Decimal(1),
                        c.penalty_amount, by_purpose["penalty"], f"penalty:{c.pk}")
                if minimum:
                    add("minimum", f"Integrazione minimo mensile {period_start:%m/%Y}", Decimal(1), minimum,
                        by_purpose["minimum"], minimum_key)
                _set_totals(invoice)
                lease.check()
                batch.status = "ready"
                batch.save()
                invoice.status = I.DRAFT
                invoice.save()
        except IntegrityError as exc:
            raise DomainError(ErrorCode.ALREADY_BILLED, "Part of this work is already on another invoice.",
                              status_code=409) from exc
    audit.record("billing.batch_created", actor=actor, obj=invoice,
                 data={"batch_id": str(batch.pk), "total": str(invoice.total)})
    return invoice


def _allocations(invoice):
    return BillingAllocation.objects.filter(invoice_line__invoice=invoice)


@transaction.atomic
def approve(actor, invoice, *, expected_version):
    invoice = lock_row(Invoice, invoice.pk, expected_version=expected_version)
    _transition(actor, invoice, I.APPROVED, approved_by=actor.user)
    if invoice.kind == Invoice.Kind.INVOICE:
        _allocations(invoice).filter(status=AL.RESERVED).update(status=AL.ISSUED)
        for pk in set(invoice.lines.filter(order_line__isnull=False).values_list("order_line__order", flat=True)):
            order = lock_row(ServiceOrder, pk)
            if order.status == ServiceOrder.Status.BILLABLE:
                orders._transition(actor, order, ServiceOrder.Status.INVOICED)
    return invoice


@transaction.atomic
def discard(actor, invoice, *, expected_version, reason):
    """Drop a draft or a rejected document. Its results become billable again."""
    invoice = lock_row(Invoice, invoice.pk, expected_version=expected_version)
    _transition(actor, invoice, I.DISCARDED, reason=reason)
    if invoice.kind == Invoice.Kind.INVOICE:
        _reopen(actor, invoice)
    return invoice


def _reopen(actor, invoice):
    _allocations(invoice).exclude(status=AL.RELEASED).update(status=AL.RELEASED)
    for pk in set(invoice.lines.filter(order_line__isnull=False).values_list("order_line__order", flat=True)):
        order = lock_row(ServiceOrder, pk)
        if order.status == ServiceOrder.Status.INVOICED:
            order.status = ServiceOrder.Status.BILLABLE  # approved commercial adjustment, not a normal transition
            order.bump_version()
            order.save()
            audit.record("order.reopened_for_billing", actor=actor, obj=order, data={"invoice_id": str(invoice.pk)})


# --------------------------------------------------------- fiscal submission


def document(invoice) -> dict:
    return {
        "kind": invoice.kind, "currency": invoice.currency, "client": {
            "legal_name": invoice.client.legal_name, "tax_id": invoice.client.tax_id, **invoice.client.billing_profile},
        "original_number": invoice.original.fiscal_number if invoice.original else "",
        "net": str(invoice.net), "tax": str(invoice.tax), "total": str(invoice.total),
        "lines": [{"description": l.description, "quantity": str(l.quantity), "unit_price": str(l.unit_price),
                   "net": str(l.net), "tax_rate": str(l.tax_rate), "nature": l.tax_nature} for l in invoice.lines.all()],
    }


@transaction.atomic
def apply_result(actor, invoice, result) -> Invoice:
    invoice = lock_row(Invoice, invoice.pk)
    if result.status == "pending" or invoice.status in (*Invoice.ISSUED, I.REJECTED):
        return invoice
    if result.status == "rejected":
        _transition(actor, invoice, I.REJECTED, provider_message=result.message)
        return invoice
    if not (result.external_id and result.fiscal_number):
        raise DomainError(ErrorCode.VALIDATION_ERROR, "The fiscal number and external id are required.",
                          fields={"fiscal_number": ["required"]})
    duplicate = Invoice.objects.filter(organization=invoice.organization, fiscal_number=result.fiscal_number)
    if duplicate.exclude(pk=invoice.pk).exists():
        raise DomainError(ErrorCode.VALIDATION_ERROR, "Fiscal number already used.", fields={"fiscal_number": ["duplicate"]})
    today = timezone.localdate()
    _transition(actor, invoice, I.ACCEPTED, external_id=result.external_id, fiscal_number=result.fiscal_number,
                provider_message=result.message, issue_date=today,
                due_date=today + dt.timedelta(days=invoice.payment_terms_days))
    if invoice.kind == Invoice.Kind.CREDIT_NOTE:
        refresh_payment_status(invoice.original)
        if invoice.release_for_rebilling:
            _reopen(actor, invoice.original)
    return invoice


def submit(actor, invoice, *, expected_version) -> Invoice:
    """The state is saved before the call, so a crash or a timeout can never
    lead to a second submission: the outcome is looked up by key instead."""
    provider = get_provider()
    with transaction.atomic():
        invoice = lock_row(Invoice, invoice.pk, expected_version=expected_version, select_related=("client",))
        _transition(actor, invoice, I.SUBMITTED, provider=provider.name)
    try:
        result = provider.submit(document(invoice), str(invoice.submission_key))
    except Exception as exc:  # noqa: BLE001 - whatever failed, the outcome is unknown
        message = "Timeout" if isinstance(exc, ProviderTimeout) else f"Error: {type(exc).__name__}"
        with transaction.atomic():
            invoice = lock_row(Invoice, invoice.pk)
            _transition(actor, invoice, I.RECONCILING, provider_message=message)
        return invoice
    return apply_result(actor, invoice, result)


def reconcile(actor, invoice) -> Invoice:
    if invoice.status not in (I.RECONCILING, I.SUBMITTED):
        raise _state(f"Invoice is {invoice.status}.")
    result = get_provider().find(str(invoice.submission_key))
    if result is None:  # the provider never received it: it may be submitted again, with the same key
        if invoice.status == I.SUBMITTED:
            if invoice.updated_at > timezone.now() - dt.timedelta(minutes=15):
                return invoice  # the call may still be running
            with transaction.atomic():
                invoice = lock_row(Invoice, invoice.pk)
                _transition(actor, invoice, I.RECONCILING, provider_message="Interrupted submission")
        with transaction.atomic():
            invoice = lock_row(Invoice, invoice.pk)
            _transition(actor, invoice, I.APPROVED, provider_message="Not found at the provider")
        return invoice
    return apply_result(actor, invoice, result)


@transaction.atomic
def mark_sent(actor, invoice, *, expected_version):
    invoice = lock_row(Invoice, invoice.pk, expected_version=expected_version)
    _transition(actor, invoice, I.SENT)
    return invoice


@transaction.atomic
def resume_rejected(actor, invoice, *, expected_version):
    """After fixing the cause (e.g. client billing data) a rejected invoice can be resubmitted."""
    invoice = lock_row(Invoice, invoice.pk, expected_version=expected_version)
    if invoice.status != I.REJECTED:
        raise _state(f"Invoice is {invoice.status}.")
    _transition(actor, invoice, I.APPROVED, submission_key=uuid.uuid4())
    return invoice


# -------------------------------------------------------------- credit notes


def credited(line) -> Decimal:
    """Quantity already on credit notes (discarded ones do not count)."""
    return summed(line.credit_lines.exclude(invoice__status__in=[I.DISCARDED, I.BUILDING]), "quantity")


def create_credit_note(actor, invoice, *, lines, reason, release_for_rebilling=False) -> Invoice:
    if invoice.kind != Invoice.Kind.INVOICE or invoice.status not in Invoice.ISSUED:
        raise _state("Only issued invoices can be credited.")
    with named_lock(invoice.organization, f"billing:{invoice.contract_id}") as lease:
        Invoice.objects.filter(contract=invoice.contract, status=I.BUILDING).delete()
        originals = {str(l.pk): l for l in invoice.lines.all()}
        wanted = []
        for row in lines:
            line = originals.pop(str(row["line_id"]), None)
            if line is None:
                raise DomainError(ErrorCode.VALIDATION_ERROR, "Unknown or repeated invoice line.", fields={"lines": ["invalid"]})
            if row["quantity"] > line.quantity - credited(line):
                raise DomainError(ErrorCode.VALIDATION_ERROR, "More than what is left to credit.",
                                  fields={"lines": [str(line.pk)]})
            wanted.append((line, row["quantity"]))
        full = not originals and all(q == l.quantity for l, q in wanted)
        if release_for_rebilling and not full:
            raise DomainError(ErrorCode.VALIDATION_ERROR, "Only a full credit can release the work for a new invoice.",
                              fields={"release_for_rebilling": ["full credit required"]})
        note = Invoice.objects.create(
            organization=invoice.organization, kind=Invoice.Kind.CREDIT_NOTE, client=invoice.client,
            contract=invoice.contract, original=invoice, period_start=invoice.period_start, period_end=invoice.period_end,
            payment_terms_days=0, reason=reason, release_for_rebilling=release_for_rebilling)
        for n, (line, quantity) in enumerate(wanted, start=1):
            InvoiceLine.objects.create(
                organization=note.organization, invoice=note, kind=line.kind, description=line.description,
                order_line=line.order_line, original_line=line, quantity=quantity, unit_price=line.unit_price,
                net=q2(quantity * line.unit_price), tax_code=line.tax_code, tax_rate=line.tax_rate,
                tax_nature=line.tax_nature, sort=n)
        _set_totals(note)
        if full:  # avoid cent differences between line and total rounding
            note.net, note.tax, note.total = invoice.net, invoice.tax, invoice.total
        lease.check()
        note.status = I.DRAFT
        note.save()
    audit.record("credit_note.created", actor=actor, obj=note, reason=reason,
                 data={"original_id": str(invoice.pk), "total": str(note.total)})
    return note


# ------------------------------------------------------------------ payments


def balance(invoice) -> Decimal:
    paid = summed(invoice.payment_allocations, "amount")
    credited = summed(invoice.credit_notes.filter(status__in=Invoice.ISSUED), "total")
    return invoice.total - paid - credited


def refresh_payment_status(invoice) -> None:
    left = balance(invoice)
    P = Invoice.PaymentStatus
    status = P.PAID if left <= 0 else (P.PARTIAL if left < invoice.total else P.UNPAID)
    Invoice.objects.filter(pk=invoice.pk).update(payment_status=status)
    invoice.payment_status = status


def import_payments(actor, rows) -> dict:
    """Bank movements; ``bank_ref`` makes a repeated import harmless."""
    created = duplicates = 0
    for row in rows:
        payment, new = Payment.objects.get_or_create(
            organization=actor.organization, bank_ref=row["bank_ref"],
            defaults={k: row.get(k) for k in ("amount", "date", "client")} | {"description": row.get("description", "")})
        if not new and (payment.amount, payment.date) != (row["amount"], row["date"]):
            raise DomainError(ErrorCode.VALIDATION_ERROR, "This bank reference exists with other data.",
                              fields={"bank_ref": [row["bank_ref"]]}, status_code=409)
        created, duplicates = created + new, duplicates + (not new)
    audit.record("payments.imported", actor=actor, object_type="finance.Payment",
                 data={"created": created, "duplicates": duplicates})
    return {"created": created, "duplicates": duplicates}


def allocate_payment(actor, payment, *, invoice, amount) -> PaymentAllocation:
    if invoice.kind != Invoice.Kind.INVOICE or invoice.status not in Invoice.ISSUED:
        raise _state("Payments can only be matched to issued invoices.")
    if payment.client_id and payment.client_id != invoice.client_id:
        raise DomainError(ErrorCode.VALIDATION_ERROR, "The payment belongs to another client.", fields={"invoice": ["client"]})
    with named_lock(actor.organization, "payments"):
        used = summed(payment.allocations, "amount")
        if amount > payment.amount - used:
            raise DomainError(ErrorCode.VALIDATION_ERROR, f"Only {payment.amount - used} left on this payment.",
                              fields={"amount": ["exceeds payment"]})
        if amount > balance(invoice):
            raise DomainError(ErrorCode.VALIDATION_ERROR, f"Only {balance(invoice)} left to pay.",
                              fields={"amount": ["exceeds invoice balance"]})
        if payment.allocations.filter(invoice=invoice).exists():
            raise _state("This payment is already matched to this invoice.")
        allocation = PaymentAllocation.objects.create(organization=actor.organization, payment=payment, invoice=invoice,
                                                      amount=amount)
        refresh_payment_status(invoice)
    audit.record("payment.allocated", actor=actor, obj=invoice, data={"payment_id": str(payment.pk), "amount": str(amount)})
    return allocation


