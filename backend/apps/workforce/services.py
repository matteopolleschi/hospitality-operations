from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.core import audit, outbox
from apps.core.db import lock_row
from apps.core.errors import DomainError, ErrorCode

from .models import (
    Absence,
    EmploymentContract,
    RuleDerogation,
    WorkerCostVersion,
    WorkRuleSet,
)


def _overlapping(qs, start, end, *, start_field="start_date", end_field="end_date"):
    q = Q(**{f"{end_field}__isnull": True}) | Q(**{f"{end_field}__gte": start})
    if end is not None:
        q &= Q(**{f"{start_field}__lte": end})
    return qs.filter(q)


def check_employment_overlap(worker, start, end, exclude_pk=None):
    qs = _overlapping(EmploymentContract.objects.filter(worker=worker, terminated=False), start, end)
    if exclude_pk:
        qs = qs.exclude(pk=exclude_pk)
    if qs.exists():
        raise DomainError(ErrorCode.VALIDATION_ERROR, "Overlapping employment contract.", fields={"start_date": ["overlap"]})


def check_cost_overlap(worker, start, end, exclude_pk=None):
    qs = _overlapping(WorkerCostVersion.objects.filter(worker=worker), start, end, start_field="valid_from", end_field="valid_to")
    if exclude_pk:
        qs = qs.exclude(pk=exclude_pk)
    if qs.exists():
        raise DomainError(ErrorCode.VALIDATION_ERROR, "Overlapping cost version.", fields={"valid_from": ["overlap"]})


@transaction.atomic
def validate_ruleset(actor, ruleset, *, expected_version, reference):
    if not reference:
        raise DomainError(ErrorCode.VALIDATION_ERROR, "A professional validation reference is required.",
                          fields={"validation_reference": ["required"]})
    ruleset = lock_row(WorkRuleSet, ruleset.pk, expected_version=expected_version)
    if ruleset.status != WorkRuleSet.Status.DRAFT:
        raise DomainError(ErrorCode.INVALID_TRANSITION, f"Ruleset is {ruleset.status}.", status_code=409)
    unknown = set(ruleset.derogable_rules) - set(WorkRuleSet.DEROGABLE_CHOICES)
    if unknown:
        raise DomainError(ErrorCode.VALIDATION_ERROR, "Unknown derogable rules.", fields={"derogable_rules": sorted(unknown)})
    ruleset.status = WorkRuleSet.Status.VALIDATED
    ruleset.validated_by, ruleset.validated_at, ruleset.validation_reference = actor.user, timezone.now(), reference
    ruleset.bump_version()
    ruleset.save()
    audit.record("hr.ruleset_validated", actor=actor, obj=ruleset, reason=reference)
    return ruleset


def create_derogation(actor, **data) -> RuleDerogation:
    ruleset = data["ruleset"]
    if ruleset.status != WorkRuleSet.Status.VALIDATED:
        raise DomainError("RULESET_NOT_VALIDATED", "Derogations need a validated ruleset.", status_code=422)
    if data["rule_code"] not in ruleset.derogable_rules:
        raise DomainError("RULE_NOT_DEROGABLE", f"{data['rule_code']} cannot be derogated under this ruleset.",
                          fields={"rule_code": ["not derogable"]}, status_code=422)
    der = RuleDerogation.objects.create(organization=actor.organization, approved_by=actor.user, **data)
    audit.record("hr.derogation_created", actor=actor, obj=der, reason=data["reason"],
                 data={"worker_id": str(der.worker_id), "rule_code": der.rule_code, "value": der.value})
    return der


def report_absence(actor, *, worker, starts_at, ends_at, category, restricted_reason="", by_worker=False):
    if ends_at <= starts_at:
        raise DomainError(ErrorCode.VALIDATION_ERROR, "ends_at must be after starts_at.", fields={"ends_at": ["invalid"]})
    # Sickness reported by the worker blocks scheduling immediately; vacations need HR approval.
    if by_worker:
        status = Absence.Status.REPORTED if category == Absence.Category.SICK else Absence.Status.REQUESTED
    else:
        status = Absence.Status.APPROVED
    absence = Absence.objects.create(
        organization=worker.organization, worker=worker, starts_at=starts_at, ends_at=ends_at, category=category,
        status=status, restricted_reason=restricted_reason,
        decided_by=None if by_worker else actor.user, decided_at=None if by_worker else timezone.now(),
    )
    audit.record("hr.absence_recorded", actor=actor, obj=absence, data={"status": status})
    outbox.emit("absence.recorded", aggregate=absence, payload={"absence_id": str(absence.pk), "worker_id": str(worker.pk)})
    tasks = _replacement_tasks(absence)
    return absence, tasks


def _replacement_tasks(absence):
    if absence.status not in Absence.BLOCKING:
        return []
    from apps.planning.scheduling import tasks_for_absence

    return tasks_for_absence(absence)


@transaction.atomic
def decide_absence(actor, absence, *, approve: bool, expected_version):
    absence = lock_row(Absence, absence.pk, expected_version=expected_version)
    if absence.status not in (Absence.Status.REQUESTED, Absence.Status.REPORTED):
        raise DomainError(ErrorCode.INVALID_TRANSITION, f"Absence is {absence.status}.", status_code=409)
    absence.status = Absence.Status.APPROVED if approve else Absence.Status.REJECTED
    absence.decided_by, absence.decided_at = actor.user, timezone.now()
    absence.bump_version()
    absence.save()
    audit.record(f"hr.absence_{absence.status}", actor=actor, obj=absence)
    return absence, _replacement_tasks(absence)
