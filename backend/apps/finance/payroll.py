"""Payroll export (PAY-01): hours by code for the consultant, never payslips.

Each export contains what has not been exported yet. For a timesheet corrected
after an export it contains only the difference, marked as an adjustment.
"""

import csv
import datetime as dt
import hashlib
import io
from collections import defaultdict
from zoneinfo import ZoneInfo

from django.db import transaction
from django.utils import timezone

from apps.attendance.models import Timesheet
from apps.core import audit, outbox
from apps.core.db import lock_row
from apps.core.errors import DomainError, ErrorCode
from apps.core.locks import named_lock
from apps.planning import scheduling
from apps.planning.models import Assignment
from apps.workforce.models import Absence

from .models import PayrollBatch, PayrollLine, PayrollRuleSet

B = PayrollBatch.Status


def classify(ruleset, started_at, minutes: int, tz: ZoneInfo, already_today: int) -> dict[str, int]:
    """Give every minute exactly one kind, in this order of precedence:
    overtime, holiday, night, ordinary."""
    out: dict = defaultdict(int)
    holidays = set(ruleset.holidays)
    start_utc = started_at.astimezone(dt.UTC)
    ns, ne = ruleset.night_start, ruleset.night_end
    for i in range(minutes):
        local = (start_utc + dt.timedelta(minutes=i)).astimezone(tz)
        clock = local.time()
        night = (ns <= clock or clock < ne) if ns > ne else ns <= clock < ne
        if already_today + i >= ruleset.daily_overtime_after:
            out["overtime"] += 1
        elif local.date().isoformat() in holidays or (ruleset.sunday_is_holiday and local.weekday() == 6):
            out["holiday"] += 1
        elif night:
            out["night"] += 1
        else:
            out["ordinary"] += 1
    return dict(out)


def _timesheet_deltas(ruleset, org, period_end):
    """(timesheet, ruleset, kind, minutes difference, is adjustment) not exported
    yet. Corrections use the ruleset of the original export."""
    exported: dict = defaultdict(lambda: defaultdict(int))
    revision: dict = {}
    original: dict = {}
    for l in (PayrollLine.objects.filter(organization=org, timesheet__isnull=False).select_related("batch__ruleset")
              .order_by("-created_at")):
        exported[l.timesheet_id][l.kind] += l.minutes
        revision[l.timesheet_id] = max(revision.get(l.timesheet_id, 0), l.timesheet_revision)
        original[l.timesheet_id] = l.batch.ruleset  # ends on the oldest
    approved = list(Timesheet.objects.filter(organization=org, status=Timesheet.Status.APPROVED,
                                             service_date__lte=period_end)
                    .select_related("worker", "assignment__shift__site"))
    # A change moves the overtime threshold for the worker's whole day.
    days = {(t.worker_id, t.service_date) for t in approved if revision.get(t.pk) != t.revision}
    worked: dict = defaultdict(int)
    for ts in sorted(approved, key=lambda t: (t.worker.hr_code, t.started_at)):
        day = (ts.worker_id, ts.service_date)
        if day not in days:
            continue
        rules = original.get(ts.pk, ruleset)
        now = classify(rules, ts.started_at, ts.approved_minutes, ZoneInfo(ts.assignment.shift.site.timezone), worked[day])
        worked[day] += ts.approved_minutes
        before = exported.get(ts.pk, {})
        for kind in sorted(set(now) | set(before)):
            delta = now.get(kind, 0) - before.get(kind, 0)
            if delta:
                yield ts, rules, kind, delta, bool(before)


def _absence_days(org, start, end):
    rows = Absence.objects.filter(organization=org, status=Absence.Status.APPROVED).select_related("worker")
    done = set(PayrollLine.objects.filter(organization=org, absence__isnull=False).values_list("absence_id", "service_date"))
    tz = ZoneInfo("Europe/Rome")
    for absence in rows:
        first = absence.starts_at.astimezone(tz).date()
        last = (absence.ends_at - dt.timedelta(microseconds=1)).astimezone(tz).date()
        day = max(first, start)
        while day <= min(last, end):
            if (absence.pk, day) not in done:
                yield absence, day
            day += dt.timedelta(days=1)


@transaction.atomic
def _finish_assignment(actor, batch):
    ids = batch.lines.filter(timesheet__isnull=False).values_list("timesheet__assignment", flat=True).distinct()
    for pk in list(ids):
        assignment = lock_row(Assignment, pk)
        if assignment.status == Assignment.Status.APPROVED:
            scheduling._transition(actor, assignment, Assignment.Status.PAYROLL_EXPORTED)


def generate(actor, *, period_start, period_end, ruleset: PayrollRuleSet) -> PayrollBatch:
    org = actor.organization
    if period_end < period_start or period_end >= timezone.localdate():
        raise DomainError(ErrorCode.VALIDATION_ERROR, "The period must be over.", fields={"period_end": ["invalid"]})
    if ruleset.validated_at is None:
        raise DomainError("RULESET_NOT_VALIDATED", "The payroll mapping is not validated by HR.", status_code=422)
    with named_lock(org, "payroll") as lease:
        PayrollBatch.objects.filter(organization=org, status=B.BUILDING).delete()  # interrupted run (D1)
        hours = list(_timesheet_deltas(ruleset, org, period_end))
        absences = list(_absence_days(org, period_start, period_end))
        needed = {(r, k) for _, r, k, _, _ in hours} | {(ruleset, a.category) for a, _ in absences}
        missing = sorted({k for r, k in needed if not r.codes.get(k)})
        if missing:
            raise DomainError("PAYROLL_CODE_MISSING", "Some kinds of hours have no payroll code.",
                              fields={"codes": missing}, status_code=422)
        if not hours and not absences:
            raise DomainError("NOTHING_TO_EXPORT", "Nothing new to export.", status_code=422)
        number = PayrollBatch.objects.filter(organization=org, period_start=period_start, period_end=period_end).count() + 1
        batch = PayrollBatch.objects.create(organization=org, period_start=period_start, period_end=period_end,
                                            number=number, ruleset=ruleset, created_by=actor.user)
        for ts, rules, kind, minutes, adjustment in hours:
            PayrollLine.objects.create(organization=org, batch=batch, worker=ts.worker, service_date=ts.service_date,
                                       kind=kind, code=rules.codes[kind], minutes=minutes, adjustment=adjustment,
                                       timesheet=ts, timesheet_revision=ts.revision)
        for absence, day in absences:
            PayrollLine.objects.create(organization=org, batch=batch, worker=absence.worker, service_date=day,
                                       kind=absence.category, code=ruleset.codes[absence.category], days=1, absence=absence)
        batch.export_hash = hashlib.sha256(render_csv(batch).encode()).hexdigest()
        lease.check()
        batch.status = B.GENERATED
        batch.bump_version()
        batch.save()
        audit.record("payroll.exported", actor=actor, obj=batch, data={"lines": batch.lines.count(), "number": number,
                                                                      "sha256": batch.export_hash})
    _finish_assignment(actor, batch)
    return batch


def csv_cell(value) -> str:
    """Neutralise spreadsheet formulas in text cells."""
    text = str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def render_csv(batch) -> str:
    out = io.StringIO()
    writer = csv.writer(out, delimiter=";", lineterminator="\r\n")
    writer.writerow(["hr_code", "date", "code", "minutes", "days", "adjustment"])
    for l in batch.lines.select_related("worker").order_by("worker__hr_code", "service_date", "kind", "pk"):
        writer.writerow([csv_cell(l.worker.hr_code), l.service_date.isoformat(), csv_cell(l.code), l.minutes, l.days,
                         "1" if l.adjustment else "0"])
    return out.getvalue()


@transaction.atomic
def advance(actor, batch, *, expected_version, target, external_ref=""):
    batch = lock_row(PayrollBatch, batch.pk, expected_version=expected_version)
    required = {B.APPROVED: B.GENERATED, B.ACKNOWLEDGED: B.APPROVED}[target]
    if batch.status != required:
        raise DomainError(ErrorCode.INVALID_TRANSITION, f"Batch is {batch.status}.", status_code=409)
    batch.status = target
    if target == B.APPROVED:
        batch.approved_by = actor.user
    else:
        batch.external_ref = external_ref
    batch.bump_version()
    batch.save()
    audit.record(f"payroll.{target}", actor=actor, obj=batch)
    outbox.emit(f"payroll.{target}", aggregate=batch, payload={"batch_id": str(batch.pk)})
    return batch
