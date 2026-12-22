"""Check-in/out, timesheets and their approval (WRK-02)."""

import datetime as dt
import hmac

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.core import audit
from apps.core.db import claim, lock_row
from apps.core.errors import DomainError, ErrorCode
from apps.core.timeutils import duration_minutes
from apps.planning import scheduling
from apps.planning.models import Assignment

from .models import AttendanceEvent, SiteCheckinCode, Timesheet, TimesheetRevision

A = Assignment.Status
IN, OUT = AttendanceEvent.Type.CHECK_IN, AttendanceEvent.Type.CHECK_OUT
EARLY = dt.timedelta(minutes=60)
LATE = dt.timedelta(hours=6)
OFFLINE_MAX_AGE = dt.timedelta(hours=72)


def _bad(field, detail, status=400):
    return DomainError(ErrorCode.VALIDATION_ERROR, detail, fields={field: [detail]}, status_code=status)


def _site_code(assignment, supplied: str) -> tuple[bool, str]:
    row = SiteCheckinCode.objects.filter(site=assignment.shift.site_id).first()
    if row is None:
        return True, ""
    if supplied and hmac.compare_digest(row.code.encode(), supplied.encode()):
        return True, ""
    if supplied:
        raise _bad("site_code", "The site code is not valid.")
    if row.required:
        raise _bad("site_code", "This site requires its code to check in or out.")
    return False, "site code missing"


def record_event(actor, *, assignment, event_uuid, type, offline=False, client_time=None, site_code=""):
    """Idempotent on ``event_uuid``. Online events use the server clock; offline
    ones use the declared time and stay unverified until a coordinator approves."""
    org = actor.organization
    existing = AttendanceEvent.objects.filter(organization=org, event_uuid=event_uuid).first()
    if existing is not None:
        if existing.assignment_id != assignment.pk or existing.type != type:
            raise DomainError(ErrorCode.IDEMPOTENCY_KEY_REUSED, "event_uuid already used for another event.",
                              status_code=422)
        return existing, False

    now = timezone.now()
    if offline:
        if client_time is None:
            raise _bad("client_time", "Required for offline events.")
        if client_time > now + dt.timedelta(minutes=5) or client_time < now - OFFLINE_MAX_AGE:
            raise _bad("client_time", "Must be within the last 72 hours.")
        occurred = min(client_time, now)
    else:
        occurred = now
    if not assignment.starts_at - EARLY <= occurred <= assignment.ends_at + LATE:
        raise _bad("assignment", "Outside the time window of this shift.", 409)
    if assignment.attendance_events.filter(type=type).exists():
        raise DomainError(ErrorCode.INVALID_TRANSITION, f"{type} already recorded for this shift.", status_code=409)
    code_ok, note = _site_code(assignment, site_code)

    timesheet = Timesheet.objects.filter(assignment=assignment).first()
    if type == IN:
        if assignment.status != A.STARTED:  # already started: a coordinator did it, or a D1 retry
            scheduling.check_start_allowed(actor, assignment)
    else:
        check_in = assignment.attendance_events.filter(type=IN).first()
        if check_in is None or assignment.status not in (A.STARTED, A.COMPLETED):
            raise DomainError(ErrorCode.INVALID_TRANSITION, "Check in first.", status_code=409)
        if occurred < check_in.occurred_at:
            raise _bad("client_time", "Check-out is before check-in.")

    verified = not offline and code_ok
    try:
        with transaction.atomic():
            locked = lock_row(Assignment, assignment.pk)
            if type == IN:
                if locked.status == A.CONFIRMED:
                    scheduling._transition(actor, locked, A.STARTED)
                if timesheet is None:
                    Timesheet.objects.create(
                        organization=org, assignment=locked, worker=assignment.worker,
                        service_date=assignment.shift.service_date, started_at=occurred, needs_review=not verified)
                _orders_in_progress(actor, assignment)
            else:
                if locked.status == A.STARTED:
                    scheduling._transition(actor, locked, A.COMPLETED)
                ts = lock_row(Timesheet, timesheet.pk)
                ts.ended_at, ts.worked_minutes = occurred, duration_minutes(ts.started_at, occurred)
                ts.status = Timesheet.Status.SUBMITTED
                ts.needs_review = ts.needs_review or not verified
                ts.bump_version()
                ts.save()
            # Written last: on D1 an interrupted event can be sent again and completes.
            event = AttendanceEvent.objects.create(
                organization=org, event_uuid=event_uuid, assignment=assignment, worker=assignment.worker, type=type,
                source=AttendanceEvent.Source.OFFLINE if offline else AttendanceEvent.Source.ONLINE,
                occurred_at=occurred, received_at=now, verified=verified, note=note)
            audit.record(f"attendance.{type}", actor=actor, obj=event, data={"verified": verified, "offline": offline})
    except IntegrityError:
        existing = AttendanceEvent.objects.filter(organization=org, event_uuid=event_uuid).first()
        if existing is None:
            raise
        return existing, False
    return event, True


def _orders_in_progress(actor, assignment):
    from apps.orders import services as orders
    from apps.orders.models import ServiceOrder

    ids = assignment.shift.allocations.values_list("order_line__order_id", flat=True).distinct()
    for order_id in list(ids):
        order = lock_row(ServiceOrder, order_id)
        if order.status == ServiceOrder.Status.PLANNED:
            orders._transition(actor, order, ServiceOrder.Status.IN_PROGRESS)


def _not_self(actor, worker):
    if worker.user_id and worker.user_id == actor.user.pk:
        raise DomainError(ErrorCode.FORBIDDEN, "You cannot approve your own hours.", status_code=403)


def manual_entry(actor, *, assignment, started_at, ended_at, reason):
    """Coordinator entry when an event is missing. It still needs approval."""
    _not_self(actor, assignment.worker)
    if ended_at <= started_at or duration_minutes(started_at, ended_at) > 24 * 60:
        raise _bad("ended_at", "Must be after started_at, within 24 hours.")
    if ended_at > timezone.now():
        raise _bad("ended_at", "Cannot be in the future.")
    if started_at < assignment.starts_at - LATE or ended_at > assignment.ends_at + LATE:
        raise _bad("started_at", "Too far from the planned shift.")
    timesheet = Timesheet.objects.filter(assignment=assignment).first()
    if timesheet and timesheet.status == Timesheet.Status.APPROVED:
        raise DomainError(ErrorCode.INVALID_TRANSITION, "Already approved: use an adjustment.", status_code=409)
    if assignment.status == A.CONFIRMED:
        scheduling.check_start_allowed(actor, assignment)
    elif assignment.status not in (A.STARTED, A.COMPLETED):
        raise DomainError(ErrorCode.INVALID_TRANSITION, f"Assignment is {assignment.status}.", status_code=409)
    with transaction.atomic():
        locked = lock_row(Assignment, assignment.pk)
        if locked.status == A.CONFIRMED:
            scheduling._transition(actor, locked, A.STARTED)
            _orders_in_progress(actor, assignment)
            locked = lock_row(Assignment, assignment.pk)
        if locked.status == A.STARTED:
            scheduling._transition(actor, locked, A.COMPLETED, reason=reason)
        fields = dict(started_at=started_at, ended_at=ended_at, needs_review=True, status=Timesheet.Status.SUBMITTED,
                      worked_minutes=duration_minutes(started_at, ended_at))
        if timesheet is None:
            timesheet = Timesheet.objects.create(organization=assignment.organization, assignment=assignment,
                                                 worker=assignment.worker, service_date=assignment.shift.service_date,
                                                 **fields)
        else:
            timesheet = lock_row(Timesheet, timesheet.pk)
            for k, v in fields.items():
                setattr(timesheet, k, v)
            timesheet.bump_version()
            timesheet.save()
        audit.record("timesheet.manual_entry", actor=actor, obj=timesheet, reason=reason,
                     data={"started_at": started_at.isoformat(), "ended_at": ended_at.isoformat()})
    return timesheet


def _revise(actor, timesheet, minutes, reason):
    from apps.finance.costing import sync_labour_cost

    claim(timesheet)
    TimesheetRevision.objects.create(
        organization=timesheet.organization, timesheet=timesheet, revision=timesheet.revision + 1,
        previous_minutes=timesheet.approved_minutes, approved_minutes=minutes, reason=reason, approver=actor.user)
    timesheet.revision += 1
    timesheet.approved_minutes, timesheet.status = minutes, Timesheet.Status.APPROVED
    timesheet.bump_version()
    timesheet.save()
    sync_labour_cost(timesheet)


@transaction.atomic
def approve(actor, timesheet, *, expected_version, approved_minutes=None, reason=""):
    _not_self(actor, timesheet.worker)
    timesheet = lock_row(Timesheet, timesheet.pk, expected_version=expected_version, select_related=("assignment",))
    if timesheet.status != Timesheet.Status.SUBMITTED:
        raise DomainError(ErrorCode.INVALID_TRANSITION, f"Timesheet is {timesheet.status}.", status_code=409)
    minutes = timesheet.worked_minutes if approved_minutes is None else approved_minutes
    if (minutes != timesheet.worked_minutes or timesheet.needs_review) and not reason:
        raise DomainError(ErrorCode.REASON_REQUIRED, "Changed or unverified hours need a reason.",
                          fields={"reason": ["required"]})
    _revise(actor, timesheet, minutes, reason)
    assignment = lock_row(Assignment, timesheet.assignment_id)
    if assignment.status == A.COMPLETED:
        scheduling._transition(actor, assignment, A.APPROVED)
    audit.record("timesheet.approved", actor=actor, obj=timesheet, reason=reason, data={"minutes": minutes})
    return timesheet


@transaction.atomic
def adjust(actor, timesheet, *, expected_version, approved_minutes, reason):
    """Correction after approval, even after the payroll export: adds a revision,
    keeps the history, and the difference goes into the next export."""
    _not_self(actor, timesheet.worker)
    timesheet = lock_row(Timesheet, timesheet.pk, expected_version=expected_version)
    if timesheet.status != Timesheet.Status.APPROVED:
        raise DomainError(ErrorCode.INVALID_TRANSITION, "Only approved timesheets can be adjusted.", status_code=409)
    if approved_minutes == timesheet.approved_minutes:
        raise _bad("approved_minutes", "No change.")
    previous = timesheet.approved_minutes
    _revise(actor, timesheet, approved_minutes, reason)
    audit.record("timesheet.adjusted", actor=actor, obj=timesheet, reason=reason,
                 data={"from": previous, "to": approved_minutes, "revision": timesheet.revision})
    return timesheet
