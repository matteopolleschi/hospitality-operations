"""Costing (FIN-01): approved minutes × the cost version valid on the day."""

from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal

from django.db.models import Q, Sum

from apps.core.errors import DomainError, ErrorCode
from apps.core.locks import named_lock

from .models import CostEntry

CENT = Decimal("0.01")


def q2(value) -> Decimal:
    return Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


def summed(queryset, field) -> Decimal:
    """Exact sum of a two-decimal column: SQLite and D1 add them as floats."""
    return q2(queryset.aggregate(s=Sum(field))["s"] or 0)


def split(total: Decimal, weights: dict) -> dict:
    """Split ``total`` by weight to the cent; the last key takes the remainder."""
    keys, whole = list(weights), sum(weights.values())
    shares, left = {}, total
    for key in keys[:-1]:
        shares[key] = q2(total * weights[key] / whole)
        left -= shares[key]
    shares[keys[-1]] = left
    return shares


def hourly_cost(worker, day) -> Decimal | None:
    version = (worker.cost_versions.filter(valid_from__lte=day)
               .filter(Q(valid_to__isnull=True) | Q(valid_to__gte=day)).order_by("-valid_from").first())
    return version.hourly_cost if version else None


def sync_labour_cost(timesheet) -> bool:
    """Bring the ledger to the approved minutes by adding the difference, so it
    is safe to repeat. The rate stays the one first used. Returns False when the
    worker has no cost version: the report lists these timesheets."""
    entries = list(CostEntry.objects.filter(timesheet=timesheet))
    rate = entries[0].rate_snapshot if entries else hourly_cost(timesheet.worker, timesheet.service_date)
    if rate is None:
        return False
    shift = timesheet.assignment.shift
    weights: dict = defaultdict(Decimal)
    for allocation in shift.allocations.select_related("order_line").order_by("pk"):
        weights[allocation.order_line.order_id] += allocation.minutes
    if not sum(weights.values()):
        weights = {None: Decimal(1)}
    minutes = Decimal(timesheet.approved_minutes)
    target_amount, target_minutes = split(q2(minutes * rate / 60), weights), split(minutes, weights)
    done_amount, done_minutes = defaultdict(Decimal), defaultdict(Decimal)
    for e in entries:
        done_amount[e.order_id] += e.amount
        done_minutes[e.order_id] += e.quantity
    for order_id in weights:
        amount = target_amount[order_id] - done_amount[order_id]
        delta_minutes = target_minutes[order_id] - done_minutes[order_id]
        if amount or delta_minutes:
            key = f"labour:{timesheet.pk}:{timesheet.revision}:{order_id or 'site'}"
            CostEntry.objects.get_or_create(
                organization=timesheet.organization, source_key=key,
                defaults=dict(type=CostEntry.Type.LABOUR, site=shift.site, order_id=order_id, timesheet=timesheet,
                              service_date=timesheet.service_date, quantity=delta_minutes, rate_snapshot=rate,
                              amount=amount))
    return True


def allocate_fixed(actor, *, period_start, period_end, amount, driver) -> list[CostEntry]:
    """Spread fixed costs over the sites by a declared driver, once per period."""
    from apps.attendance.models import Timesheet
    from apps.orders.models import OrderLine

    org = actor.organization
    if driver == "minutes":
        rows = (Timesheet.objects.filter(organization=org, status="approved", service_date__range=(period_start, period_end))
                .values("assignment__shift__site").annotate(w=Sum("approved_minutes")).order_by("assignment__shift__site"))
        weights = {r["assignment__shift__site"]: Decimal(r["w"] or 0) for r in rows}
    else:
        weights = defaultdict(Decimal)
        for l in OrderLine.objects.filter(organization=org, order__service_date__range=(period_start, period_end),
                                          accepted_qty__isnull=False).select_related("order").order_by("order__site"):
            weights[l.order.site_id] += l.accepted_qty * (l.unit_price or 0)
    weights = {k: v for k, v in weights.items() if v > 0}
    if not weights:
        raise DomainError(ErrorCode.VALIDATION_ERROR, f"No {driver} in this period to allocate on.",
                          fields={"driver": ["no data"]}, status_code=422)
    with named_lock(org, "fixed-costs"):
        prefix = f"fixed:{period_start}:{period_end}:"
        if CostEntry.objects.filter(organization=org, type=CostEntry.Type.FIXED, source_key__startswith=prefix).exists():
            raise DomainError("ALREADY_ALLOCATED", "Fixed costs were already allocated for this period.", status_code=409)
        total = sum(weights.values())
        return [CostEntry.objects.create(
            organization=org, type=CostEntry.Type.FIXED, site_id=site_id, service_date=period_end, quantity=1,
            rate_snapshot=share, amount=share, source_key=f"{prefix}{site_id}",
            note=f"driver={driver} {q2(weights[site_id] / total * 100)}% ({period_start}..{period_end})")
            for site_id, share in split(amount, weights).items()]
