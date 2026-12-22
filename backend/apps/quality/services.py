"""Execution, quality control and reconciliation of results (QA-01..03)."""

import csv
import datetime as dt
import io
import re
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone

from apps.core import audit, outbox
from apps.core.db import claim, lock_row
from apps.core.errors import DomainError, ErrorCode
from apps.orders import services as orders
from apps.orders.models import OrderLine, ServiceOrder

from .models import (
    ChecklistRun,
    ChecklistTemplate,
    Dispute,
    Inspection,
    ServiceAcceptance,
    WorkUnit,
)

O = ServiceOrder.Status
W = WorkUnit.Status
WORKABLE = {O.ACCEPTED, O.PLANNED, O.IN_PROGRESS}
ROOM_REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_./-]{0,19}$")
PMS_COLUMNS = {"room_ref", "service_code", "variant"}
DISPUTE_DUE = dt.timedelta(hours=48)


def _state(detail):
    return DomainError(ErrorCode.INVALID_TRANSITION, detail, status_code=409)


def _invalid(field, detail):
    return DomainError(ErrorCode.VALIDATION_ERROR, detail, fields={field: [detail]})


# ----------------------------------------------------------------- work units


def _check_new_units(line, refs) -> None:
    if line.order.status not in WORKABLE:
        raise _state(f"Order is {line.order.status}.")
    bad = [r for r in refs if not ROOM_REF.match(r) or not re.search(r"\d", r)]
    if bad:
        raise _invalid("room_refs", "Use room codes only (containing a digit, no spaces or names).")
    if len(set(refs)) != len(refs) or line.work_units.filter(room_ref__in=refs).exists():
        raise _invalid("room_refs", "Duplicate room in this order line.")
    planned = sum((u.quantity for u in line.work_units.all()), Decimal(0))
    if planned + len(refs) > line.quantity:
        raise _invalid("room_refs", f"More units than ordered for {line.service.code} ({line.quantity}).")


@transaction.atomic
def create_units(actor, line: OrderLine, refs: list[str]) -> list[WorkUnit]:
    order = lock_row(ServiceOrder, line.order_id)  # serialises the quantity check
    _check_new_units(line, refs)
    claim(order)
    order.save()
    minutes = line.standard_minutes or line.service.minutes_for(line.variant)
    units = [WorkUnit.objects.create(organization=line.organization, order_line=line, room_ref=r,
                                     estimated_minutes=minutes) for r in refs]
    audit.record("work_units.created", actor=actor, obj=line, data={"count": len(units)})
    return units


def import_pms_csv(actor, order: ServiceOrder, text: str) -> int:
    """Manual PMS import. Unknown columns are refused, so that guest data
    exported by mistake never enters the system."""
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    columns = set(reader.fieldnames or [])
    if not {"room_ref", "service_code"} <= columns or columns - PMS_COLUMNS:
        raise _invalid("file", f"Columns must be {', '.join(sorted(PMS_COLUMNS))}; remove any other data.")
    lines = {(l.service.code, l.variant): l
             for l in order.lines.filter(status=OrderLine.Status.ACTIVE).select_related("service", "order")}
    grouped: dict = {}
    for n, row in enumerate(reader, start=2):
        key = ((row["service_code"] or "").strip(), (row.get("variant") or "").strip())
        if key not in lines:
            raise _invalid("file", f"Row {n}: no order line for this service and variant.")
        grouped.setdefault(key, []).append((row["room_ref"] or "").strip())
    if not grouped or sum(map(len, grouped.values())) > 2000:
        raise _invalid("file", "The file must have 1 to 2000 rows.")
    for key, refs in grouped.items():
        _check_new_units(lines[key], refs)
    with transaction.atomic():
        for key, refs in grouped.items():
            create_units(actor, lines[key], refs)
    return sum(map(len, grouped.values()))


def current_template(service) -> ChecklistTemplate | None:
    return ChecklistTemplate.objects.filter(service=service, active=True).order_by("-created_at").first()


@transaction.atomic
def complete_unit(actor, unit: WorkUnit, *, expected_version, responses: dict, anomalies="") -> WorkUnit:
    unit = lock_row(WorkUnit, unit.pk, expected_version=expected_version, select_related=("order_line__service", "order_line__order"))
    if unit.status not in (W.PENDING, W.REWORK):
        raise _state(f"Work unit is {unit.status}.")
    if unit.order_line.order.status != O.IN_PROGRESS:
        raise _state("The order is not in progress (check in first).")
    template = current_template(unit.order_line.service)
    items = template.items if template else []
    unknown = set(responses) - {i["key"] for i in items}
    if unknown or not all(isinstance(v, bool) for v in responses.values()):
        raise _invalid("responses", "Answer the checklist items with true or false.")
    missing = [i["label"] for i in items if i.get("required", True) and i["key"] not in responses]
    if missing:
        raise DomainError(ErrorCode.VALIDATION_ERROR, "Checklist incomplete.", fields={"responses": missing})
    if any(v is False for v in responses.values()) and not anomalies.strip():
        raise _invalid("anomalies", "Describe the items that were not done.")
    claim(unit)
    ChecklistRun.objects.create(organization=unit.organization, work_unit=unit, template=template,
                                items_snapshot=items, responses=responses, anomalies=anomalies, completed_by=actor.user)
    unit.status, unit.completed_at, unit.completed_by = W.COMPLETED, timezone.now(), actor.user
    unit.bump_version()
    unit.save()
    audit.record("work_unit.completed", actor=actor, obj=unit, data={"anomalies": bool(anomalies)})
    return unit


@transaction.atomic
def inspect_unit(actor, unit: WorkUnit, *, expected_version, outcome, severity="", notes="") -> WorkUnit:
    unit = lock_row(WorkUnit, unit.pk, expected_version=expected_version, select_related=("order_line__order",))
    if unit.status not in WorkUnit.DONE:
        raise _state("Only completed units can be inspected.")
    if unit.order_line.order.status != O.IN_PROGRESS:
        raise _state("The order has already been delivered.")
    if unit.completed_by_id == actor.user.pk:
        raise DomainError(ErrorCode.FORBIDDEN, "You cannot inspect your own work.", status_code=403)
    failed = outcome == Inspection.Outcome.FAIL
    if failed and not (severity and notes):
        raise _invalid("notes", "A failed inspection needs a severity and notes.")
    claim(unit)
    Inspection.objects.create(organization=unit.organization, work_unit=unit, outcome=outcome,
                              severity=severity if failed else "", notes=notes, inspector=actor.user)
    unit.status = W.REWORK if failed else W.PASSED
    unit.bump_version()
    unit.save()
    audit.record("work_unit.inspected", actor=actor, obj=unit, data={"outcome": outcome})
    if failed:
        outbox.emit("work_unit.rework", aggregate=unit, payload={"work_unit_id": str(unit.pk)})
    return unit


# ------------------------------------------------------- delivery, acceptance


def _active_lines(order):
    return list(order.lines.filter(status=OrderLine.Status.ACTIVE).select_related("service"))


@transaction.atomic
def deliver_order(actor, order: ServiceOrder, *, expected_version, delivered: dict) -> ServiceOrder:
    """Declare completed quantities. Lines tracked by room use their completed
    units; the others need an explicit quantity."""
    order = lock_row(ServiceOrder, order.pk, expected_version=expected_version)
    if order.status != O.IN_PROGRESS:
        raise _state(f"Order is {order.status}.")
    lines = _active_lines(order)
    if set(delivered) - {str(l.pk) for l in lines}:
        raise _invalid("delivered", "Unknown order line.")
    quantities = {}
    for line in lines:
        units = list(line.work_units.all())
        if units:
            if any(u.status == W.REWORK for u in units):
                raise _state(f"{line.service.code}: some units still need rework.")
            qty = sum((u.quantity for u in units if u.status in WorkUnit.DONE), Decimal(0))
            if delivered.get(str(line.pk), qty) != qty:
                raise _invalid("delivered", f"{line.service.code}: {qty} units are completed.")
        elif str(line.pk) in delivered:
            qty = delivered[str(line.pk)]
        else:
            raise _invalid("delivered", f"{line.service.code}: delivered quantity required.")
        if qty > line.quantity:
            raise _invalid("delivered", f"{line.service.code}: more than ordered.")
        quantities[line] = qty
    claim(order)
    for line, qty in quantities.items():
        line.delivered_qty = qty
        line.save(update_fields=["delivered_qty", "updated_at"])
    orders._transition(actor, order, O.DELIVERED)
    orders._transition(actor, order, O.QUALITY_REVIEW)
    return order


def _open_disputes(order):
    return order.disputes.filter(status=Dispute.Status.OPEN)


def _finish_if_reconciled(actor, order) -> None:
    """Every line accepted and no open dispute ⇒ the order can be billed."""
    if _open_disputes(order).exists() or any(l.accepted_qty is None for l in _active_lines(order)):
        return
    orders._transition(actor, order, O.ACCEPTED_RESULT)
    orders._transition(actor, order, O.BILLABLE)


@transaction.atomic
def accept_line(actor, line: OrderLine, *, accepted_qty, rejected_qty, note="", evidence=None) -> ServiceAcceptance:
    order = lock_row(ServiceOrder, line.order_id)
    line = OrderLine.objects.get(pk=line.pk)
    if order.status not in (O.QUALITY_REVIEW, O.DISPUTED) or line.status != OrderLine.Status.ACTIVE:
        raise _state(f"Order is {order.status}: results cannot be accepted now.")
    if _open_disputes(order).filter(order_line=line).exists():
        raise _state("This line has an open dispute.")
    if accepted_qty + rejected_qty > line.delivered_qty:
        raise DomainError(ErrorCode.ACCEPTANCE_EXCEEDS_DELIVERY,
                          f"Only {line.delivered_qty} were delivered.", status_code=422)
    if accepted_qty + rejected_qty != line.delivered_qty:
        raise _invalid("accepted_qty", f"Accepted and rejected must add up to {line.delivered_qty}.")
    if rejected_qty > 0 and not note.strip():
        raise DomainError(ErrorCode.REASON_REQUIRED, "Explain the rejected quantity.", fields={"note": ["required"]})
    claim(order)
    acceptance = ServiceAcceptance.objects.create(
        organization=line.organization, order_line=line, number=line.acceptances.count() + 1,
        accepted_qty=accepted_qty, rejected_qty=rejected_qty, note=note, evidence=evidence, approver=actor.user)
    line.accepted_qty = accepted_qty
    line.save(update_fields=["accepted_qty", "updated_at"])
    order.bump_version()
    order.save()
    audit.record("order_line.accepted", actor=actor, obj=line, reason=note,
                 data={"accepted": str(accepted_qty), "rejected": str(rejected_qty)})
    _finish_if_reconciled(actor, order)
    return acceptance


# ------------------------------------------------------------------- disputes


@transaction.atomic
def open_dispute(actor, *, order: ServiceOrder, order_line=None, severity, description) -> Dispute:
    if order_line is not None and order_line.order_id != order.pk:
        raise _invalid("order_line", "The line belongs to another order.")
    order = lock_row(ServiceOrder, order.pk)
    if order.status not in (O.QUALITY_REVIEW, O.DISPUTED, O.BILLABLE, O.INVOICED):
        raise _state("Only delivered results can be disputed.")
    claim(order)
    dispute = Dispute.objects.create(organization=order.organization, order=order, order_line=order_line,
                                     severity=severity, description=description, opened_by=actor.user,
                                     due_at=timezone.now() + DISPUTE_DUE)
    if order.status == O.QUALITY_REVIEW:
        orders._transition(actor, order, O.DISPUTED)
    # After acceptance it stays a ticket: a refund is a credit note, not a state change.
    audit.record("dispute.opened", actor=actor, obj=dispute, data={"order_id": str(order.pk)})
    outbox.emit("dispute.opened", aggregate=dispute, payload={"dispute_id": str(dispute.pk)})
    return dispute


@transaction.atomic
def resolve_dispute(actor, dispute: Dispute, *, expected_version, status, outcome) -> Dispute:
    dispute = lock_row(Dispute, dispute.pk, expected_version=expected_version)
    if dispute.status != Dispute.Status.OPEN:
        raise _state(f"Dispute is {dispute.status}.")
    dispute.status, dispute.outcome, dispute.decided_by = status, outcome, actor.user
    dispute.bump_version()
    dispute.save()
    audit.record(f"dispute.{status}", actor=actor, obj=dispute, reason=outcome)
    outbox.emit("dispute.closed", aggregate=dispute, payload={"dispute_id": str(dispute.pk)})
    order = lock_row(ServiceOrder, dispute.order_id)
    if order.status == O.DISPUTED and not _open_disputes(order).exists():
        orders._transition(actor, order, O.QUALITY_REVIEW)
        _finish_if_reconciled(actor, order)
    return dispute


def parse_quantities(rows) -> dict:
    try:
        return {str(r["line_id"]): Decimal(str(r["quantity"])) for r in rows}
    except (InvalidOperation, KeyError) as exc:
        raise _invalid("delivered", "Each row needs line_id and quantity.") from exc
