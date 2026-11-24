import datetime as dt
from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.utils import timezone

from apps.contracts.services import resolve_rate
from apps.core import audit, outbox
from apps.core.errors import DomainError, ErrorCode
from apps.core.state import StateMachine
from apps.core.timeutils import local_datetime
from apps.core.versioning import check_version

from .models import ChangeRequest, OrderLine, ServiceOrder

S = ServiceOrder.Status
ORDER_MACHINE = StateMachine(
    "order",
    {
        S.DRAFT: {S.SUBMITTED, S.CANCELLED},
        S.SUBMITTED: {S.ACCEPTED, S.REJECTED, S.CANCELLED},
        S.ACCEPTED: {S.PLANNED, S.CANCELLED},
        S.PLANNED: {S.IN_PROGRESS, S.CANCELLED},
        S.IN_PROGRESS: {S.DELIVERED},
        S.DELIVERED: {S.QUALITY_REVIEW},
        S.QUALITY_REVIEW: {S.ACCEPTED_RESULT, S.DISPUTED},
        S.DISPUTED: {S.QUALITY_REVIEW, S.ACCEPTED_RESULT},
        S.ACCEPTED_RESULT: {S.BILLABLE},
        S.BILLABLE: {S.INVOICED},
    },
)
CHANGEABLE = {S.DRAFT, S.SUBMITTED, S.ACCEPTED, S.PLANNED}

# Keys a client order must never carry (§8: workers are directed only by Daphne).
FORBIDDEN_ORDER_KEYS = frozenset({
    "worker", "worker_id", "worker_ids", "workers", "shift", "shift_id", "shift_ids", "shifts",
    "assignment", "assignment_id", "assignments", "employee", "employee_id",
})
CENT = Decimal("0.01")


def find_forbidden_keys(payload, path="") -> list[str]:
    found = []
    if isinstance(payload, dict):
        for key, value in payload.items():
            here = f"{path}.{key}" if path else str(key)
            if str(key).lower() in FORBIDDEN_ORDER_KEYS:
                found.append(here)
            found.extend(find_forbidden_keys(value, here))
    elif isinstance(payload, list):
        for i, item in enumerate(payload):
            found.extend(find_forbidden_keys(item, f"{path}[{i}]"))
    return found


def cutoff_at(order: ServiceOrder, contract_version=None) -> dt.datetime:
    cv = contract_version or order.contract_version
    hours = cv.cutoff_hours if cv else 24
    start_of_day = local_datetime(order.service_date, dt.time(0, 0), order.site.timezone)
    return start_of_day - dt.timedelta(hours=hours)


def _snapshot_rates(order: ServiceOrder) -> None:
    contract_version = None
    errors = {}
    for line in order.lines.filter(status=OrderLine.Status.ACTIVE).select_related("service"):
        try:
            cv, rate = resolve_rate(order.organization, order.site, line.service, line.variant, order.service_date)
        except DomainError as exc:
            if exc.code == ErrorCode.CONTRACT_INACTIVE:
                raise
            errors.setdefault(f"lines.{line.service.code}", []).append(exc.detail)
            continue
        contract_version = cv
        line.rate_line = rate
        line.unit_price = rate.amount
        line.vat_rule = rate.vat_rule
        line.standard_minutes = line.service.minutes_for(line.variant)
        line.save(update_fields=["rate_line", "unit_price", "vat_rule", "standard_minutes", "updated_at"])
    if errors:
        raise DomainError(ErrorCode.RATE_NOT_FOUND, "Some lines have no contractual rate.", fields=errors,
                          status_code=422)
    order.contract_version = contract_version


def _transition(actor, order: ServiceOrder, target: str, *, reason: str = "") -> None:
    ORDER_MACHINE.assert_can(order.status, target)
    previous = order.status
    order.status = target
    if reason:
        order.status_reason = reason
    order.bump_version()
    order.save()
    audit.record(f"order.{target}", actor=actor, obj=order, reason=reason, data={"from": previous, "to": target})
    outbox.emit(f"order.{target}", aggregate=order, payload={"order_id": str(order.pk), "from": previous})


@transaction.atomic
def create_order(actor, *, site, service_date, lines: list[dict], submit: bool = True, **fields) -> ServiceOrder:
    order = ServiceOrder.objects.create(
        organization=actor.organization, client=site.client, site=site, service_date=service_date,
        created_by=actor.user, **fields,
    )
    for line in lines:
        OrderLine.objects.create(organization=actor.organization, order=order, **line)
    # Validate the contract and rates immediately so the hotel gets a clear error.
    _snapshot_rates(order)
    order.save()
    audit.record("order.created", actor=actor, obj=order, data={"lines": len(lines)})
    if submit:
        _submit(actor, order)
    return order


def _submit(actor, order):
    if order.service_date < timezone.localdate():
        raise DomainError(ErrorCode.VALIDATION_ERROR, "service_date is in the past.", fields={"service_date": ["past"]})
    _snapshot_rates(order)
    order.submitted_at = timezone.now()
    _transition(actor, order, S.SUBMITTED)


@transaction.atomic
def submit_order(actor, order: ServiceOrder, *, expected_version: int) -> ServiceOrder:
    order = ServiceOrder.objects.select_for_update(of=("self",)).select_related("site").get(pk=order.pk)
    check_version(order, expected_version)
    ORDER_MACHINE.assert_can(order.status, S.SUBMITTED)
    _submit(actor, order)
    return order


@transaction.atomic
def accept_order(actor, order: ServiceOrder, *, expected_version: int) -> ServiceOrder:
    order = ServiceOrder.objects.select_for_update(of=("self",)).select_related("site").get(pk=order.pk)
    check_version(order, expected_version)
    ORDER_MACHINE.assert_can(order.status, S.ACCEPTED)
    _snapshot_rates(order)  # contract may have been suspended since submission
    order.accepted_at = timezone.now()
    order.accepted_by = actor.user
    _transition(actor, order, S.ACCEPTED)
    return order


@transaction.atomic
def reject_order(actor, order: ServiceOrder, *, expected_version: int, reason: str) -> ServiceOrder:
    if not reason:
        raise DomainError(ErrorCode.REASON_REQUIRED, "A reason is required.", fields={"reason": ["required"]})
    order = ServiceOrder.objects.select_for_update(of=("self",)).get(pk=order.pk)
    check_version(order, expected_version)
    _transition(actor, order, S.REJECTED, reason=reason)
    return order


@transaction.atomic
def cancel_order(actor, order: ServiceOrder, *, expected_version: int, reason: str, now=None) -> ServiceOrder:
    order = ServiceOrder.objects.select_for_update(of=("self",)).select_related("site", "contract_version").get(pk=order.pk)
    check_version(order, expected_version)
    now = now or timezone.now()
    if actor.is_hotel and order.status != S.DRAFT and now >= cutoff_at(order):
        raise DomainError(ErrorCode.CUTOFF_PASSED, "Cutoff passed: submit a cancellation change request.",
                          status_code=409)
    if actor.is_internal and not reason:
        raise DomainError(ErrorCode.REASON_REQUIRED, "A reason is required.", fields={"reason": ["required"]})
    _transition(actor, order, S.CANCELLED, reason=reason)
    return order


# ------------------------------------------------------------ change requests


def _parse_changes(order: ServiceOrder, kind: str, changes: list[dict]) -> list[dict]:
    lines = {str(l.pk): l for l in order.lines.all()}
    if kind == ChangeRequest.Kind.CANCEL:
        return [{"line_id": lid, "quantity": "0"} for lid, l in lines.items() if l.status == OrderLine.Status.ACTIVE]
    if not changes:
        raise DomainError(ErrorCode.VALIDATION_ERROR, "No changes provided.", fields={"changes": ["required"]})
    parsed = []
    for i, change in enumerate(changes):
        line_id = str(change.get("line_id", ""))
        if line_id not in lines:
            raise DomainError(ErrorCode.VALIDATION_ERROR, "Unknown line.", fields={f"changes[{i}].line_id": ["unknown"]})
        try:
            qty = Decimal(str(change.get("quantity")))
        except Exception:
            raise DomainError(ErrorCode.VALIDATION_ERROR, "Invalid quantity.", fields={f"changes[{i}].quantity": ["invalid"]})
        if qty < 0:
            raise DomainError(ErrorCode.VALIDATION_ERROR, "Quantity must be ≥ 0.", fields={f"changes[{i}].quantity": ["negative"]})
        parsed.append({"line_id": line_id, "quantity": str(qty)})
    return parsed


def compute_penalty(order: ServiceOrder, changes: list[dict]) -> Decimal:
    pct = order.contract_version.late_change_penalty_pct if order.contract_version else Decimal(0)
    if not pct:
        return Decimal("0.00")
    lines = {str(l.pk): l for l in order.lines.all()}
    total = Decimal(0)
    for change in changes:
        line = lines[change["line_id"]]
        reduction = max(Decimal(0), line.quantity - Decimal(change["quantity"]))
        total += reduction * (line.unit_price or 0) * pct / 100
    return total.quantize(CENT, rounding=ROUND_HALF_UP)


def _apply(actor, order: ServiceOrder, cr: ChangeRequest) -> None:
    lines = {str(l.pk): l for l in order.lines.all()}
    for change in cr.changes:
        line = lines[change["line_id"]]
        line.quantity = Decimal(change["quantity"])
        if line.quantity == 0:
            line.status = OrderLine.Status.CANCELLED
        line.save(update_fields=["quantity", "status", "updated_at"])
    if cr.kind == ChangeRequest.Kind.CANCEL or not order.lines.filter(status=OrderLine.Status.ACTIVE).exists():
        _transition(actor, order, S.CANCELLED, reason=cr.reason or "cancelled by change request")
    else:
        order.bump_version()
        order.save()
        outbox.emit("order.changed", aggregate=order, payload={"order_id": str(order.pk), "change_request_id": str(cr.pk)})


@transaction.atomic
def request_change(actor, order: ServiceOrder, *, kind: str, changes: list[dict], reason: str, now=None) -> ChangeRequest:
    order = ServiceOrder.objects.select_for_update(of=("self",)).select_related("site", "contract_version").get(pk=order.pk)
    if order.status not in CHANGEABLE:
        raise DomainError(ErrorCode.INVALID_TRANSITION, f"Order in status {order.status} cannot be changed.",
                          status_code=409)
    parsed = _parse_changes(order, kind, changes)
    now = now or timezone.now()
    deadline = cutoff_at(order)
    late = now >= deadline and order.status != S.DRAFT
    if late and not reason.strip():
        raise DomainError(ErrorCode.REASON_REQUIRED, "After cutoff a motivated request is required.",
                          fields={"reason": ["required after cutoff"]})
    cr = ChangeRequest.objects.create(
        organization=order.organization, order=order, kind=kind, changes=parsed, reason=reason,
        status=ChangeRequest.Status.PENDING if late else ChangeRequest.Status.APPLIED,
        after_cutoff=late, cutoff_at=deadline, requested_by=actor.user,
    )
    audit.record("order.change_requested", actor=actor, obj=order, reason=reason,
                 data={"change_request_id": str(cr.pk), "after_cutoff": late, "kind": kind})
    if late:
        outbox.emit("order.change_request_pending", aggregate=cr, payload={"order_id": str(order.pk)})
    else:
        _apply(actor, order, cr)
    return cr


@transaction.atomic
def decide_change(actor, cr: ChangeRequest, *, approve: bool, expected_version: int, reason: str = "") -> ChangeRequest:
    cr = ChangeRequest.objects.select_for_update().get(pk=cr.pk)
    check_version(cr, expected_version)
    if cr.status != ChangeRequest.Status.PENDING:
        raise DomainError(ErrorCode.INVALID_TRANSITION, f"Change request is {cr.status}.", status_code=409)
    if not approve and not reason:
        raise DomainError(ErrorCode.REASON_REQUIRED, "A reason is required to reject.", fields={"reason": ["required"]})
    order = ServiceOrder.objects.select_for_update(of=("self",)).select_related("site", "contract_version").get(pk=cr.order_id)
    cr.decided_by = actor.user
    cr.decided_at = timezone.now()
    cr.decision_reason = reason
    if approve:
        if order.status not in CHANGEABLE:
            raise DomainError(ErrorCode.INVALID_TRANSITION, f"Order is now {order.status}.", status_code=409)
        cr.penalty_amount = compute_penalty(order, cr.changes)
        cr.status = ChangeRequest.Status.APPROVED
        _apply(actor, order, cr)
    else:
        cr.status = ChangeRequest.Status.REJECTED
    cr.bump_version()
    cr.save()
    audit.record(f"order.change_{cr.status}", actor=actor, obj=order, reason=reason,
                 data={"change_request_id": str(cr.pk), "penalty_amount": str(cr.penalty_amount)})
    return cr


