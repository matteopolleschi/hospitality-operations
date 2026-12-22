"""Working-time and eligibility rules (HR-02, PLN-02).

``evaluate`` is pure with respect to its inputs except for reading the
worker's file and active assignments. ``record`` persists the decision log.
Legal limits come from an HR-validated ruleset; only rules listed in
``ruleset.derogable_rules`` can be relaxed, and only by an HR derogation.
"""

import datetime as dt
from dataclasses import asdict, dataclass, field
from zoneinfo import ZoneInfo

from django.db.models import Q

from apps.core.errors import DomainError, ErrorCode
from apps.core.timeutils import duration_minutes

from .models import (
    Absence,
    Availability,
    EmploymentContract,
    RuleCheck,
    RuleDerogation,
    SiteTravelTime,
    WorkerQualification,
    WorkRuleSet,
)

PASS, FAIL, DEROGATED = "pass", "fail", "derogated"
# Rule codes surfaced by the API as dedicated error codes (§8).
SPEC_CODES = {"SHIFT_OVERLAP", "QUALIFICATION_EXPIRED", "CALL_NOTICE_REQUIRED"}


@dataclass
class Finding:
    code: str
    outcome: str
    detail: str = ""
    data: dict = field(default_factory=dict)


@dataclass
class Evaluation:
    worker_id: str
    starts_at: dt.datetime
    ends_at: dt.datetime
    findings: list[Finding]
    contract: EmploymentContract | None = None
    ruleset: WorkRuleSet | None = None

    @property
    def passed(self) -> bool:
        return all(f.outcome != FAIL for f in self.findings)

    @property
    def failures(self) -> list[Finding]:
        return [f for f in self.findings if f.outcome == FAIL]

    def as_json(self) -> list[dict]:
        return [asdict(f) for f in self.findings]

    def raise_if_failed(self):
        if self.passed:
            return
        first = self.failures[0]
        code = first.code if first.code in SPEC_CODES else "RULE_VIOLATION"
        raise DomainError(
            code, first.detail or first.code,
            fields={"rules": [f"{f.code}: {f.detail}" for f in self.failures]},
            status_code=409 if code == ErrorCode.SHIFT_OVERLAP else 422,
        )


def _minutes(a: dt.datetime, b: dt.datetime) -> int:
    return duration_minutes(a, b)  # on UTC: correct across DST


def _limit(ruleset, worker, code, base, day):
    """Base limit, or an HR derogation for a derogable rule valid on ``day``."""
    if code not in (ruleset.derogable_rules or []):
        return base, None
    der = (RuleDerogation.objects.filter(ruleset=ruleset, worker=worker, rule_code=code, revoked=False,
                                         valid_from__lte=day, valid_to__gte=day).order_by("-value").first())
    return (der.value, der) if der else (base, None)


def active_contract(worker, day):
    for contract in worker.employment_contracts.filter(terminated=False, start_date__lte=day).select_related("ruleset"):
        if contract.covers(day):
            return contract
    return None


def busy_intervals(worker, around_start, around_end, exclude_assignment_ids=()):
    from apps.planning.models import Assignment

    qs = (Assignment.objects.filter(worker=worker, status__in=Assignment.OCCUPYING,
                                    starts_at__lt=around_end, ends_at__gt=around_start)
          .exclude(pk__in=list(exclude_assignment_ids)))
    return [(a.starts_at, a.ends_at, str(a.pk), a.shift.site_id) for a in qs.select_related("shift")]


def travel_minutes(site_x, site_y) -> int | None:
    """None when the time between two different sites has not been configured."""
    if site_x is None or site_y is None or site_x == site_y:
        return 0
    row = SiteTravelTime.objects.filter(Q(site_a=site_x, site_b=site_y) | Q(site_a=site_y, site_b=site_x)).first()
    return row.minutes if row else None


def evaluate(worker, *, tz_name: str, site_id=None, starts_at: dt.datetime, ends_at: dt.datetime, required_qualifications=(),
             exclude_assignment_ids=(), extra_intervals=()) -> Evaluation:
    tz = ZoneInfo(tz_name)
    findings: list[Finding] = []
    day = starts_at.astimezone(tz).date()
    end_day = (ends_at - dt.timedelta(microseconds=1)).astimezone(tz).date()
    duration = _minutes(starts_at, ends_at)
    ev = Evaluation(str(worker.pk), starts_at, ends_at, findings)

    if ends_at <= starts_at:
        findings.append(Finding("INVALID_INTERVAL", FAIL, "Shift end must be after start."))
        return ev
    if not worker.active:
        findings.append(Finding("WORKER_INACTIVE", FAIL, "Worker is not active."))

    contract = active_contract(worker, day)
    ev.contract = contract
    if contract is None or not contract.covers(end_day):
        findings.append(Finding("NO_EMPLOYMENT_CONTRACT", FAIL, f"No employment contract covering {day}."))
    ruleset = contract.ruleset if contract else None
    ev.ruleset = ruleset
    if contract is not None and (ruleset is None or ruleset.status != WorkRuleSet.Status.VALIDATED):
        findings.append(Finding("RULESET_NOT_VALIDATED", FAIL, "The working-time ruleset is not validated by HR."))
        ruleset = None

    # Qualifications (training, safety, fitness status).
    for q in required_qualifications:
        holdings = [h for h in WorkerQualification.objects.filter(worker=worker, qualification=q)]
        if any(h.valid_on(end_day) for h in holdings):
            findings.append(Finding(f"QUALIFICATION:{q.code}", PASS))
        elif holdings:
            findings.append(Finding("QUALIFICATION_EXPIRED", FAIL, f"{q.code} expired or revoked.", {"qualification": q.code}))
        else:
            findings.append(Finding("QUALIFICATION_MISSING", FAIL, f"{q.code} missing.", {"qualification": q.code}))

    # Absences and declared unavailability (reasons are never exposed here).
    if Absence.objects.filter(worker=worker, status__in=Absence.BLOCKING, starts_at__lt=ends_at, ends_at__gt=starts_at).exists():
        findings.append(Finding("WORKER_UNAVAILABLE", FAIL, "Worker is absent in this period."))
    avail = Availability.objects.filter(worker=worker, starts_at__lt=ends_at, ends_at__gt=starts_at)
    if avail.filter(kind=Availability.Kind.UNAVAILABLE).exists():
        findings.append(Finding("WORKER_UNAVAILABLE", FAIL, "Worker declared unavailability."))
    if contract and contract.requires_declared_availability and not avail.filter(
            kind=Availability.Kind.AVAILABLE, starts_at__lte=starts_at, ends_at__gte=ends_at).exists():
        findings.append(Finding("NOT_DECLARED_AVAILABLE", FAIL, "Outside the availability declared by the worker."))

    # Time rules against the worker's other shifts.
    horizon = dt.timedelta(days=15)
    others = busy_intervals(worker, starts_at - horizon, ends_at + horizon, exclude_assignment_ids)
    others += [(s, e, "planned", site_id) for s, e in extra_intervals]
    overlapping = [o for o in others if o[0] < ends_at and o[1] > starts_at]
    if overlapping:
        findings.append(Finding("SHIFT_OVERLAP", FAIL, "Overlaps another shift of the worker.",
                                {"with": [o[2] for o in overlapping]}))

    if ruleset is not None:
        def local_day(t):
            return t.astimezone(tz).date()

        min_rest = ruleset.min_rest_minutes
        rest_ok = True
        for s, e, ref, other_site in others:
            gap = _minutes(e, starts_at) if e <= starts_at else (_minutes(ends_at, s) if s >= ends_at else None)
            if gap is None:
                continue
            if ruleset.allow_split_shifts and local_day(s) == day:
                travel = travel_minutes(site_id, other_site)
                if travel is None:
                    findings.append(Finding("TRAVEL_TIME_UNKNOWN", FAIL, "Travel time between the two sites is not set.",
                                            {"with": ref}))
                elif gap < travel:
                    findings.append(Finding("TRAVEL_TIME", FAIL, f"Only {gap} min to travel, {travel} needed.", {"with": ref}))
            elif gap < min_rest and rest_ok:
                rest_ok = False
                findings.append(Finding("REST_PERIOD", FAIL, f"Only {gap} min rest, {min_rest} required.", {"with": ref}))
        if rest_ok:
            findings.append(Finding("REST_PERIOD", PASS))

        intervals = others + [(starts_at, ends_at, "new", site_id)]
        daily = sum(_minutes(s, e) for s, e, *_ in intervals if local_day(s) == day)
        limit, der = _limit(ruleset, worker, "MAX_DAILY_MINUTES", ruleset.max_daily_minutes, day)
        findings.append(_cap("MAX_DAILY_MINUTES", daily, ruleset.max_daily_minutes, limit, der))

        week = day.isocalendar()[:2]
        weekly = sum(_minutes(s, e) for s, e, *_ in intervals if local_day(s).isocalendar()[:2] == week)
        findings.append(_cap("MAX_WEEKLY_MINUTES", weekly, ruleset.max_weekly_minutes, ruleset.max_weekly_minutes, None))

        worked = {local_day(s) for s, *_ in intervals}
        run, d = 1, day - dt.timedelta(days=1)
        while d in worked:
            run, d = run + 1, d - dt.timedelta(days=1)
        d = day + dt.timedelta(days=1)
        while d in worked:
            run, d = run + 1, d + dt.timedelta(days=1)
        limit, der = _limit(ruleset, worker, "MAX_CONSECUTIVE_DAYS", ruleset.max_consecutive_days, day)
        findings.append(_cap("MAX_CONSECUTIVE_DAYS", run, ruleset.max_consecutive_days, limit, der))

        if ruleset.min_shift_minutes:
            limit, der = _limit(ruleset, worker, "MIN_SHIFT_MINUTES", ruleset.min_shift_minutes, day)
            if duration >= ruleset.min_shift_minutes:
                findings.append(Finding("MIN_SHIFT_MINUTES", PASS))
            elif duration >= limit:
                findings.append(Finding("MIN_SHIFT_MINUTES", DEROGATED, f"{duration} < {ruleset.min_shift_minutes}",
                                        {"derogation_id": str(der.pk)}))
            else:
                findings.append(Finding("MIN_SHIFT_MINUTES", FAIL, f"Shift of {duration} min is below the minimum."))
    return ev


def _cap(code, value, base, limit, derogation):
    if value <= base:
        return Finding(code, PASS, data={"value": value, "limit": base})
    if value <= limit:
        return Finding(code, DEROGATED, f"{value} > {base}, within HR derogation",
                       {"value": value, "limit": limit, "derogation_id": str(derogation.pk)})
    return Finding(code, FAIL, f"{value} exceeds the limit of {limit}.", {"value": value, "limit": limit})


def record(evaluation: Evaluation, worker, *, context: str, actor=None) -> RuleCheck:
    rs = evaluation.ruleset
    return RuleCheck.objects.create(
        organization_id=worker.organization_id, worker=worker, ruleset=rs, ruleset_version=rs.version if rs else None,
        starts_at=evaluation.starts_at, ends_at=evaluation.ends_at, context=context, passed=evaluation.passed,
        results=evaluation.as_json(), checked_by=getattr(actor, "user", None),
    )
