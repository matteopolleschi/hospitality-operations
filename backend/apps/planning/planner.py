"""Planning runs (§7): greedy MVP with deterministic tie-breaks.

1. Demand: accepted order lines × standard minutes × (1 + buffer), each with
   its service window (deadline if set) and required qualifications.
2. Candidates: active workers deployed to the site with an employment
   contract and an HR-validated ruleset; excluded workers are reported.
3. Greedy: lines by (deadline, priority, window start); each chunk goes to
   the worker who can start earliest, preferring workers already in the plan
   (fewer people, continuity), then those who recently worked at the site,
   then lower cost, then HR code. Each worker gets one contiguous shift.
4. Every proposed shift is checked by the rules engine; a failing worker is
   excluded and the greedy is re-run. Gaps make the run non-approvable.
The coordinator may reassign items (with a reason) and approves the run.
"""

import datetime as dt
import math
from dataclasses import dataclass, field
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.core import audit, outbox
from apps.core.db import claim, lock_row
from apps.core.errors import DomainError, ErrorCode
from apps.core.timeutils import duration_minutes, local_datetime
from apps.orders.models import OrderLine, ServiceOrder
from apps.workforce import rules
from apps.workforce.models import Worker, WorkerCostVersion, WorkRuleSet

from .models import Assignment, PlanningRun, PlanningRunItem, Shift

SLOT = 15  # minutes; shifts end on a quarter hour
MIN_CHUNK = 15
PRIORITY_RANK = {"urgent": 0, "high": 1, "normal": 2, "low": 3}


@dataclass
class Demand:
    line: OrderLine
    minutes: int
    start: dt.datetime
    end: dt.datetime
    qualifications: list
    remaining: int = 0


@dataclass
class Candidate:
    worker: Worker
    key: tuple
    window_start: dt.datetime
    window_end: dt.datetime
    cap_minutes: int
    shift_start: dt.datetime | None = None
    cursor: dt.datetime | None = None
    allocations: dict = field(default_factory=dict)

    @property
    def opened(self):
        return self.shift_start is not None


def _round_up(t: dt.datetime) -> dt.datetime:
    minute = math.ceil((t.minute + t.second / 60) / SLOT) * SLOT
    return t.replace(minute=0, second=0, microsecond=0) + dt.timedelta(minutes=minute)


def build_demand(site, service_date, buffer_pct: Decimal) -> list[Demand]:
    lines = (OrderLine.objects.filter(order__site=site, order__service_date=service_date,
                                      order__status=ServiceOrder.Status.ACCEPTED, status=OrderLine.Status.ACTIVE)
             .select_related("service", "order").prefetch_related("service__required_qualifications"))
    demand = []
    for line in lines:
        std = line.standard_minutes or line.service.minutes_for(line.variant)
        minutes = math.ceil(line.quantity * std * (1 + buffer_pct / 100))
        end_time = line.deadline or line.window_end
        demand.append(Demand(line, minutes, local_datetime(service_date, line.window_start, site.timezone),
                             local_datetime(service_date, end_time, site.timezone),
                             list(line.service.required_qualifications.all()), minutes))
    demand.sort(key=lambda d: (d.end, PRIORITY_RANK.get(d.line.priority, 9), PRIORITY_RANK.get(d.line.order.priority, 9),
                               d.start, d.line.service.code, str(d.line.pk)))
    return demand


def _cost(worker, day):
    cv = (WorkerCostVersion.objects.filter(worker=worker, valid_from__lte=day)
          .filter(Q(valid_to__isnull=True) | Q(valid_to__gte=day)).order_by("-valid_from").first())
    return cv.hourly_cost if cv else Decimal("999999")


def candidates(site, service_date, day_start, day_end, *, worker_ids=None):
    qs = Worker.objects.filter(organization=site.organization, active=True)
    qs = qs.filter(Q(preferred_sites=site) | Q(preferred_sites__isnull=True)).distinct()
    if worker_ids:
        qs = qs.filter(pk__in=worker_ids)
    since = service_date - dt.timedelta(days=30)
    result, excluded = [], []
    for worker in qs.order_by("hr_code"):
        contract = rules.active_contract(worker, service_date)
        if contract is None:
            excluded.append({"worker_id": str(worker.pk), "reason": "NO_EMPLOYMENT_CONTRACT"})
            continue
        if contract.ruleset is None or contract.ruleset.status != WorkRuleSet.Status.VALIDATED:
            excluded.append({"worker_id": str(worker.pk), "reason": "RULESET_NOT_VALIDATED"})
            continue
        worked_here = Assignment.objects.filter(worker=worker, shift__site=site, shift__service_date__gte=since,
                                                status__in=Assignment.OCCUPYING).exists()
        busy = rules.busy_intervals(worker, day_start - dt.timedelta(days=1), day_end + dt.timedelta(days=1))
        if any(s < day_end and e > day_start for s, e, *_ in busy):
            excluded.append({"worker_id": str(worker.pk), "reason": "ALREADY_SCHEDULED"})
            continue
        day_minutes = sum(duration_minutes(s, e) for s, e, *_ in busy
                          if s.astimezone(ZoneInfo(site.timezone)).date() == service_date)
        cap = contract.ruleset.max_daily_minutes - day_minutes
        if cap < MIN_CHUNK:
            excluded.append({"worker_id": str(worker.pk), "reason": "DAILY_LIMIT_REACHED"})
            continue
        key = (0 if worked_here else 1, _cost(worker, service_date), worker.hr_code)
        result.append(Candidate(worker, key, day_start, day_end, cap))
    result.sort(key=lambda c: c.key)
    return result, excluded


def _has_quals(worker, quals, day) -> bool:
    if not quals:
        return True
    held = {wq.qualification_id for wq in worker.qualifications.all() if wq.valid_on(day)}
    return all(q.pk in held for q in quals)


def greedy(demand: list[Demand], pool: list[Candidate], service_date):
    for d in demand:
        d.remaining = d.minutes
    for c in pool:
        c.shift_start, c.cursor, c.allocations = None, None, {}
    gaps = []
    for d in demand:
        while d.remaining > 0:
            best, best_start, best_room = None, None, 0
            for c in pool:
                if not _has_quals(c.worker, d.qualifications, service_date):
                    continue
                start = max(c.cursor or c.window_start, d.start)
                shift_start = c.shift_start or start
                latest = min(d.end, c.window_end, shift_start + dt.timedelta(minutes=c.cap_minutes))
                room = duration_minutes(start, latest)
                if room < MIN_CHUNK and room < d.remaining:
                    continue
                if room <= 0:
                    continue
                rank = (0 if c.opened else 1, start, c.key)
                if best is None or rank < (0 if best.opened else 1, best_start, best.key):
                    best, best_start, best_room = c, start, room
            if best is None:
                gaps.append({"order_line_id": str(d.line.pk), "service_code": d.line.service.code,
                             "uncovered_minutes": d.remaining})
                break
            take = min(d.remaining, best_room)
            best.shift_start = best.shift_start or best_start
            best.cursor = best_start + dt.timedelta(minutes=take)
            best.allocations[str(d.line.pk)] = best.allocations.get(str(d.line.pk), 0) + take
            d.remaining -= take
    return gaps


@transaction.atomic
def propose(actor, *, site, service_date, buffer_pct=None, worker_ids=None) -> PlanningRun:
    buffer_pct = Decimal(str(site.default_buffer_pct if buffer_pct is None else buffer_pct))
    demand = build_demand(site, service_date, buffer_pct)
    if not demand:
        raise DomainError("NO_DEMAND", "No accepted orders to plan for this site and date.", status_code=422)
    day_start = min(d.start for d in demand)
    day_end = max(d.end for d in demand)
    pool, excluded = candidates(site, service_date, day_start, day_end, worker_ids=worker_ids)
    quals_by_line = {str(d.line.pk): d.qualifications for d in demand}

    # Greedy + rule checks; a worker whose shift fails is excluded and the plan recomputed.
    while True:
        gaps = greedy(demand, pool, service_date)
        evaluations, failed = {}, None
        for c in pool:
            if not c.opened:
                continue
            quals = {q.pk: q for line_id in c.allocations for q in quals_by_line[line_id]}.values()
            ev = rules.evaluate(c.worker, tz_name=site.timezone, site_id=site.pk, starts_at=c.shift_start, ends_at=_round_up(c.cursor),
                                required_qualifications=list(quals))
            evaluations[c.worker.pk] = (ev, list(quals))
            if not ev.passed:
                failed = c
                break
        if failed is None:
            break
        excluded.append({"worker_id": str(failed.worker.pk), "reason": ",".join(f.code for f in evaluations[failed.worker.pk][0].failures)})
        pool = [c for c in pool if c is not failed]

    run = PlanningRun.objects.create(
        organization=site.organization, site=site, service_date=service_date, buffer_pct=buffer_pct,
        demand_minutes=sum(d.minutes for d in demand), gaps=gaps, excluded_workers=excluded, created_by=actor.user,
    )
    planned = 0
    for seq, c in enumerate([c for c in pool if c.opened], start=1):
        ev, quals = evaluations[c.worker.pk]
        check = rules.record(ev, c.worker, context=f"planning_run:{run.pk}", actor=actor)
        end = _round_up(c.cursor)
        minutes = duration_minutes(c.shift_start, end)
        planned += sum(c.allocations.values())
        PlanningRunItem.objects.create(
            organization=site.organization, run=run, sequence=seq, worker=c.worker, starts_at=c.shift_start,
            ends_at=end, minutes=minutes, allocations=[{"order_line_id": k, "minutes": v} for k, v in c.allocations.items()],
            qualification_ids=[str(q.pk) for q in quals], rule_check=check, passed=ev.passed,
        )
    run.planned_minutes = planned
    run.gap_minutes = sum(g["uncovered_minutes"] for g in gaps)
    run.approvable = not gaps
    run.save()
    audit.record("planning.run_proposed", actor=actor, obj=run,
                 data={"items": run.items.count(), "gap_minutes": run.gap_minutes, "excluded": len(excluded)})
    if gaps:
        outbox.emit("planning.coverage_gap", aggregate=run, payload={"run_id": str(run.pk), "gap_minutes": run.gap_minutes})
    return run


def _item_evaluation(item, worker):
    from apps.workforce.models import Qualification

    others = [(i.starts_at, i.ends_at) for i in item.run.items.filter(worker=worker).exclude(pk=item.pk)]
    return rules.evaluate(worker, tz_name=item.run.site.timezone, site_id=item.run.site_id, starts_at=item.starts_at, ends_at=item.ends_at,
                          required_qualifications=list(Qualification.objects.filter(pk__in=item.qualification_ids)),
                          extra_intervals=others)


@transaction.atomic
def reassign_item(actor, run, item, worker, *, expected_version, reason):
    if not reason:
        raise DomainError(ErrorCode.REASON_REQUIRED, "Changes to a proposal need a reason.", fields={"reason": ["required"]})
    run = lock_row(PlanningRun, run.pk, expected_version=expected_version)
    if run.status != PlanningRun.Status.PROPOSED:
        raise DomainError(ErrorCode.INVALID_TRANSITION, f"Run is {run.status}.", status_code=409)
    ev = _item_evaluation(item, worker)
    check = rules.record(ev, worker, context=f"planning_run:{run.pk}:reassign", actor=actor)
    ev.raise_if_failed()
    claim(run)
    previous = item.worker_id
    item.worker, item.rule_check, item.passed, item.modified_reason = worker, check, True, reason
    item.save()
    run.bump_version()
    run.save()
    audit.record("planning.item_reassigned", actor=actor, obj=run, reason=reason,
                 data={"item_id": str(item.pk), "from": str(previous), "to": str(worker.pk)})
    return run


@transaction.atomic
def approve(actor, run, *, expected_version, reason=""):
    """Apply the plan: shifts + assignments, orders → planned.

    PostgreSQL: one transaction. D1: resumable — the run moves to 'applying'
    and each item is applied at most once (Shift.planning_item is unique), so
    re-approving after an interruption completes the remaining items.
    """
    from . import scheduling

    run = lock_row(PlanningRun, run.pk, expected_version=expected_version, select_related=("site",))
    if run.status not in (PlanningRun.Status.PROPOSED, PlanningRun.Status.APPLYING):
        raise DomainError(ErrorCode.INVALID_TRANSITION, f"Run is {run.status}.", status_code=409)
    if not run.approvable:
        raise DomainError(ErrorCode.CAPACITY_GAP, "The proposal leaves demand uncovered and cannot be approved.",
                          fields={"gaps": [f"{g['service_code']}: {g['uncovered_minutes']} min" for g in run.gaps]},
                          status_code=422)
    items = list(run.items.select_related("worker"))
    pending = [i for i in items if not Shift.objects.filter(planning_item=i).exists()]
    for item in pending:  # validate everything before the first write
        _item_evaluation(item, item.worker).raise_if_failed()
    lines = {str(l.pk): l for l in OrderLine.objects.filter(order__site=run.site, order__service_date=run.service_date)
             .select_related("order")}
    with transaction.atomic():
        claim(run)
        if run.status == PlanningRun.Status.PROPOSED:
            run.status = PlanningRun.Status.APPLYING
            run.approved_by, run.approved_at, run.approval_reason = actor.user, timezone.now(), reason
            run.bump_version()
            run.save()
        from apps.workforce.models import Qualification

        for item in items:
            shift = Shift.objects.filter(planning_item=item).first()
            if shift is None:
                shift = scheduling.create_shift(
                    actor, site=run.site, starts_at=item.starts_at, ends_at=item.ends_at, planning_item=item,
                    qualifications=list(Qualification.objects.filter(pk__in=item.qualification_ids)),
                    allocations=[(lines[a["order_line_id"]], a["minutes"]) for a in item.allocations],
                )
            if not shift.assignments.filter(status__in=Assignment.OCCUPYING).exists():
                scheduling.assign_worker(actor, shift, item.worker, context=f"planning_run:{run.pk}")
        from apps.orders import services as order_services

        for order in {l.order for l in lines.values() if l.order.status == ServiceOrder.Status.ACCEPTED}:
            order = lock_row(ServiceOrder, order.pk)
            if order.status == ServiceOrder.Status.ACCEPTED:
                order_services._transition(actor, order, ServiceOrder.Status.PLANNED, reason=f"planning run {run.pk}")
        run.status = PlanningRun.Status.APPLIED
        run.bump_version()
        run.save()
        audit.record("planning.run_applied", actor=actor, obj=run, reason=reason, data={"items": len(items)})
    return run


@transaction.atomic
def discard(actor, run, *, expected_version, reason=""):
    run = lock_row(PlanningRun, run.pk, expected_version=expected_version)
    if run.status != PlanningRun.Status.PROPOSED:
        raise DomainError(ErrorCode.INVALID_TRANSITION, f"Run is {run.status}.", status_code=409)
    run.status = PlanningRun.Status.DISCARDED
    run.approval_reason = reason
    run.bump_version()
    run.save()
    audit.record("planning.run_discarded", actor=actor, obj=run, reason=reason)
    return run
