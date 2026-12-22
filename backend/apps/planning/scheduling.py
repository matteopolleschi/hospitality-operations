"""Shifts, assignments, call notices and replacements (PLN-02..04, WRK-01).

Only Daphne staff create shifts and assign workers. Every assignment goes
through the rules engine; the evaluation is stored as a RuleCheck.
Concurrency: changes to a worker's schedule are serialised on the worker's
ScheduleLock row (FOR UPDATE on PostgreSQL, compare-and-swap on D1); on
PostgreSQL an exclusion constraint is the last line of defence.
"""

import uuid
from contextlib import contextmanager
from datetime import timedelta
from zoneinfo import ZoneInfo

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from apps.core import audit, outbox
from apps.core.db import changed, lock_queryset, lock_row, supports_transactions
from apps.core.errors import DomainError, ErrorCode
from apps.core.state import StateMachine
from apps.workforce import rules
from apps.workforce.models import Absence, ScheduleLock

from .models import Assignment, CallNotice, ReplacementTask, Shift

A = Assignment.Status
ASSIGNMENT_MACHINE = StateMachine(
    "assignment",
    {
        A.DRAFT: {A.OFFERED, A.CONFIRMED, A.CANCELLED, A.REPLACED},
        A.OFFERED: {A.CONFIRMED, A.DECLINED, A.CANCELLED, A.REPLACED},
        A.CONFIRMED: {A.STARTED, A.CANCELLED, A.NO_SHOW, A.REPLACED},
        A.STARTED: {A.COMPLETED},
        A.COMPLETED: {A.APPROVED},
        A.APPROVED: {A.PAYROLL_EXPORTED},
    },
)


def _transition(actor, assignment, target, *, reason="", **fields):
    ASSIGNMENT_MACHINE.assert_can(assignment.status, target)
    previous = assignment.status
    assignment.status = target
    if reason:
        assignment.status_reason = reason
    for k, v in fields.items():
        setattr(assignment, k, v)
    assignment.bump_version()
    assignment.save()
    audit.record(f"assignment.{target}", actor=actor, obj=assignment, reason=reason, data={"from": previous})
    outbox.emit(f"assignment.{target}", aggregate=assignment,
                payload={"assignment_id": str(assignment.pk), "worker_id": str(assignment.worker_id)})


LEASE = timedelta(seconds=30)


@contextmanager
def worker_schedule(worker):
    """Exclusive access to a worker's schedule for the duration of the block."""
    ScheduleLock.objects.get_or_create(worker=worker, defaults={"organization_id": worker.organization_id})
    if supports_transactions():
        lock_queryset(ScheduleLock.objects.filter(worker=worker)).get()
        yield
        return
    token, now = uuid.uuid4(), timezone.now()
    acquired = (ScheduleLock.objects.filter(worker=worker)
                .filter(Q(held_until__isnull=True) | Q(held_until__lt=now))
                .update(holder=token, held_until=now + LEASE))
    if not changed(acquired):
        raise DomainError("SCHEDULE_BUSY", "The worker's schedule is being changed; retry.", status_code=409)
    try:
        yield
    finally:
        ScheduleLock.objects.filter(worker=worker, holder=token).update(holder=None, held_until=None)


def evaluate_for_shift(worker, shift, *, exclude=(), extra_intervals=()):
    return rules.evaluate(
        worker, tz_name=shift.site.timezone, site_id=shift.site_id, starts_at=shift.starts_at, ends_at=shift.ends_at,
        required_qualifications=list(shift.required_qualifications.all()),
        exclude_assignment_ids=exclude, extra_intervals=extra_intervals,
    )


def precheck(actor, worker, shift, *, context, exclude=()):
    """Evaluate and log the decision before any write (persisted even on failure)."""
    ev = evaluate_for_shift(worker, shift, exclude=exclude)
    check = rules.record(ev, worker, context=context, actor=actor)
    if not ev.passed:
        audit.record("assignment.rule_check_failed", actor=actor, obj=worker,
                     data={"shift_id": str(shift.pk), "rule_check_id": str(check.pk),
                           "failures": [f.code for f in ev.failures]})
    return ev, check


def assign_worker(actor, shift: Shift, worker, *, context="manual", replaces: Assignment | None = None) -> Assignment:
    if shift.status != Shift.Status.PLANNED:
        raise DomainError(ErrorCode.INVALID_TRANSITION, "Shift is cancelled.", status_code=409)
    exclude = [replaces.pk] if replaces else []
    ev, check = precheck(actor, worker, shift, context=context, exclude=exclude)
    ev.raise_if_failed()
    with transaction.atomic(), worker_schedule(worker):
        # Re-evaluate under the lock: another request may have assigned the worker meanwhile.
        ev = evaluate_for_shift(worker, shift, exclude=exclude)
        ev.raise_if_failed()
        if shift.assignments.filter(status__in=Assignment.OCCUPYING).exclude(pk__in=exclude).exists():
            raise DomainError(ErrorCode.VALIDATION_ERROR, "Shift already has an active assignment.", status_code=409)
        if replaces is not None:
            _transition(actor, replaces, A.REPLACED, reason=f"replaced by {worker.hr_code}")
        needs_confirmation = bool(ev.contract and ev.contract.requires_worker_confirmation)
        now = timezone.now()
        try:
            with transaction.atomic():
                assignment = Assignment.objects.create(
                    organization=shift.organization, shift=shift, worker=worker, starts_at=shift.starts_at,
                    ends_at=shift.ends_at, status=A.OFFERED if needs_confirmation else A.CONFIRMED,
                    rule_check=check, replaces=replaces, offered_at=now, created_by=actor.user,
                )
        except IntegrityError as exc:  # exclusion / unique constraint (PostgreSQL)
            raise DomainError(ErrorCode.SHIFT_OVERLAP, "Overlapping assignment for this worker.", status_code=409) from exc
        audit.record("assignment.created", actor=actor, obj=assignment,
                     data={"worker_id": str(worker.pk), "shift_id": str(shift.pk), "status": assignment.status,
                           "rule_check_id": str(check.pk), "replaces": str(replaces.pk) if replaces else None})
        # Notification without sensitive data (§9).
        outbox.emit("assignment.published", aggregate=assignment,
                    payload={"assignment_id": str(assignment.pk), "worker_id": str(worker.pk)})
        if replaces is not None:
            for task in replaces.replacement_tasks.filter(status__in=[ReplacementTask.Status.OPEN,
                                                                      ReplacementTask.Status.PROPOSED]):
                task.status = ReplacementTask.Status.RESOLVED
                task.resolved_by_assignment = assignment
                task.bump_version()
                task.save()
    return assignment


@transaction.atomic
def create_shift(actor, *, site, starts_at, ends_at, supervisor=None, qualifications=(), allocations=(),
                 notes="", planning_item=None) -> Shift:
    if ends_at <= starts_at:
        raise DomainError(ErrorCode.VALIDATION_ERROR, "ends_at must be after starts_at.", fields={"ends_at": ["invalid"]})
    service_date = starts_at.astimezone(ZoneInfo(site.timezone)).date()
    for line, _ in allocations:
        if line.order.site_id != site.pk or line.order.service_date != service_date:
            raise DomainError(ErrorCode.VALIDATION_ERROR, "Order line belongs to another site or date.",
                              fields={"allocations": [str(line.pk)]})
    shift = Shift.objects.create(organization=site.organization, site=site, service_date=service_date,
                                 starts_at=starts_at, ends_at=ends_at, supervisor=supervisor, notes=notes,
                                 planning_item=planning_item, created_by=actor.user)
    shift.required_qualifications.set(qualifications)
    from .models import ShiftAllocation

    for line, minutes in allocations:
        ShiftAllocation.objects.create(organization=site.organization, shift=shift, order_line=line, minutes=minutes)
    audit.record("shift.created", actor=actor, obj=shift)
    return shift


# ------------------------------------------------------------ worker actions


def _own(actor, assignment):
    profile = getattr(actor.user, "worker_profile", None)
    if profile is None or profile.pk != assignment.worker_id:
        raise DomainError(ErrorCode.FORBIDDEN, "Not your assignment.", status_code=403)


@transaction.atomic
def confirm(actor, assignment, *, expected_version):
    _own(actor, assignment)
    assignment = lock_row(Assignment, assignment.pk, expected_version=expected_version, select_related=("shift__site",))
    if assignment.status == A.CONFIRMED:
        return assignment
    ev = evaluate_for_shift(assignment.worker, assignment.shift, exclude=[assignment.pk])
    rules.record(ev, assignment.worker, context="confirm", actor=actor)
    ev.raise_if_failed()
    _transition(actor, assignment, A.CONFIRMED, responded_at=timezone.now())
    return assignment


@transaction.atomic
def decline(actor, assignment, *, expected_version, reason=""):
    _own(actor, assignment)
    assignment = lock_row(Assignment, assignment.pk, expected_version=expected_version)
    contract = rules.active_contract(assignment.worker, assignment.shift.service_date)
    may_decline = contract is not None and (contract.requires_worker_confirmation or not contract.availability_obligation)
    if not may_decline:
        raise DomainError("DECLINE_NOT_ALLOWED", "Your contract does not allow declining assigned shifts; "
                          "report an absence instead.", status_code=409)
    _transition(actor, assignment, A.DECLINED, reason=reason, responded_at=timezone.now())
    _open_task(assignment, ReplacementTask.Reason.DECLINED)
    return assignment


# -------------------------------------------------------- operational actions


def call_notice_ok(assignment) -> bool:
    return assignment.call_notices.filter(
        status=CallNotice.Status.RECORDED, submitted_at__lte=assignment.starts_at,
    ).exclude(external_receipt="").exists()


def check_start_allowed(actor, assignment) -> None:
    """Guards before work starts (PLN-03): worker confirmation and, for
    intermittent calls, the preventive communication with its receipt. Call it
    outside the write transaction, so that the audited refusal is kept."""
    if assignment.status != A.CONFIRMED:
        raise DomainError(ErrorCode.INVALID_TRANSITION, "Only confirmed assignments can start "
                          "(worker confirmation required).", status_code=409)
    contract = rules.active_contract(assignment.worker, assignment.shift.service_date)
    if contract and contract.call_notice_required and not call_notice_ok(assignment):
        audit.record("assignment.start_blocked", actor=actor, obj=assignment, reason="CALL_NOTICE_REQUIRED")
        raise DomainError(ErrorCode.CALL_NOTICE_REQUIRED, "Preventive communication with receipt is required "
                          "before the start of an intermittent call.", status_code=422)


def start(actor, assignment, *, expected_version):
    check_start_allowed(actor, assignment)
    with transaction.atomic():
        assignment = lock_row(Assignment, assignment.pk, expected_version=expected_version)
        _transition(actor, assignment, A.STARTED)
    return assignment


@transaction.atomic
def complete(actor, assignment, *, expected_version):
    assignment = lock_row(Assignment, assignment.pk, expected_version=expected_version)
    _transition(actor, assignment, A.COMPLETED)
    return assignment


@transaction.atomic
def cancel(actor, assignment, *, expected_version, reason):
    if not reason:
        raise DomainError(ErrorCode.REASON_REQUIRED, "A reason is required.", fields={"reason": ["required"]})
    assignment = lock_row(Assignment, assignment.pk, expected_version=expected_version)
    _transition(actor, assignment, A.CANCELLED, reason=reason)
    if assignment.call_notices.filter(status=CallNotice.Status.RECORDED).exists():
        outbox.emit("call_notice.cancellation_required", aggregate=assignment,
                    payload={"assignment_id": str(assignment.pk)})
    return assignment


@transaction.atomic
def no_show(actor, assignment, *, expected_version, reason=""):
    assignment = lock_row(Assignment, assignment.pk, expected_version=expected_version)
    _transition(actor, assignment, A.NO_SHOW, reason=reason)
    _open_task(assignment, ReplacementTask.Reason.NO_SHOW)
    return assignment


def replace(actor, assignment, new_worker, *, expected_version, reason):
    if not reason:
        raise DomainError(ErrorCode.REASON_REQUIRED, "A reason is required.", fields={"reason": ["required"]})
    if new_worker.pk == assignment.worker_id:
        raise DomainError(ErrorCode.VALIDATION_ERROR, "Choose a different worker.", fields={"worker": ["same worker"]})
    # Outside the transaction, so that a refused check stays in the decision log.
    ev, _ = precheck(actor, new_worker, assignment.shift, context="replacement", exclude=[assignment.pk])
    ev.raise_if_failed()
    return _replace(actor, assignment, new_worker, expected_version=expected_version, reason=reason)


@transaction.atomic
def _replace(actor, assignment, new_worker, *, expected_version, reason):
    assignment = lock_row(Assignment, assignment.pk, expected_version=expected_version, select_related=("shift__site",))
    if assignment.status not in Assignment.REPLACEABLE:
        raise DomainError(ErrorCode.INVALID_TRANSITION, f"Assignment is {assignment.status}.", status_code=409)
    occupying = assignment.status in Assignment.OCCUPYING
    with transaction.atomic():
        new = assign_worker(actor, assignment.shift, new_worker, context="replacement",
                            replaces=assignment if occupying else None)
        if not occupying:  # declined / no-show: history kept, link the new one
            new.replaces = assignment
            new.save(update_fields=["replaces", "updated_at"])
            for task in assignment.replacement_tasks.filter(status__in=[ReplacementTask.Status.OPEN,
                                                                        ReplacementTask.Status.PROPOSED]):
                task.status, task.resolved_by_assignment = ReplacementTask.Status.RESOLVED, new
                task.bump_version()
                task.save()
        audit.record("assignment.replaced", actor=actor, obj=assignment, reason=reason,
                     data={"new_assignment_id": str(new.pk), "new_worker_id": str(new_worker.pk)})
    return new


def record_call_notice(actor, assignment, *, channel, submitted_at, external_receipt, evidence=None) -> CallNotice:
    contract = rules.active_contract(assignment.worker, assignment.shift.service_date)
    if contract is None or contract.contract_type != contract.Type.INTERMITTENT:
        raise DomainError(ErrorCode.VALIDATION_ERROR, "Call notices apply to intermittent contracts.")
    if submitted_at > timezone.now():
        raise DomainError(ErrorCode.VALIDATION_ERROR, "submitted_at cannot be in the future.",
                          fields={"submitted_at": ["future"]})
    notice = CallNotice.objects.create(
        organization=assignment.organization, assignment=assignment, channel=channel, submitted_at=submitted_at,
        external_receipt=external_receipt, evidence=evidence, recorded_by=actor.user,
    )
    audit.record("assignment.call_notice_recorded", actor=actor, obj=assignment,
                 data={"call_notice_id": str(notice.pk), "channel": channel, "before_start": submitted_at <= assignment.starts_at})
    return notice


# ------------------------------------------------------------- replacements


def _open_task(assignment, reason):
    task = ReplacementTask.objects.create(organization=assignment.organization, assignment=assignment, reason=reason,
                                          due_at=assignment.starts_at)
    outbox.emit("replacement.needed", aggregate=task, payload={"task_id": str(task.pk), "shift_id": str(assignment.shift_id)})
    return task


def tasks_for_absence(absence: Absence) -> list[ReplacementTask]:
    """Absence ⇒ replacement task for each affected, not yet started assignment (PLN-04)."""
    created = []
    affected = Assignment.objects.filter(worker=absence.worker, status__in=[A.DRAFT, A.OFFERED, A.CONFIRMED],
                                         starts_at__lt=absence.ends_at, ends_at__gt=absence.starts_at)
    for assignment in affected:
        if not assignment.replacement_tasks.filter(status__in=[ReplacementTask.Status.OPEN, ReplacementTask.Status.PROPOSED]).exists():
            created.append(_open_task(assignment, ReplacementTask.Reason.ABSENCE))
    return created


@transaction.atomic
def propose_replacement(actor, task, worker, *, expected_version, note=""):
    """Team leads propose, coordinators decide (§2)."""
    task = lock_row(ReplacementTask, task.pk, expected_version=expected_version)
    if task.status not in (ReplacementTask.Status.OPEN, ReplacementTask.Status.PROPOSED):
        raise DomainError(ErrorCode.INVALID_TRANSITION, f"Task is {task.status}.", status_code=409)
    ev = evaluate_for_shift(worker, task.assignment.shift, exclude=[task.assignment_id])
    rules.record(ev, worker, context="replacement_proposal", actor=actor)
    ev.raise_if_failed()
    task.status = ReplacementTask.Status.PROPOSED
    task.proposed_worker, task.proposed_by, task.proposal_note = worker, actor.user, note
    task.bump_version()
    task.save()
    audit.record("replacement.proposed", actor=actor, obj=task, data={"worker_id": str(worker.pk)})
    return task
