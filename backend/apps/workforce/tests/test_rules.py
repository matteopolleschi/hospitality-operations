import datetime as dt

import pytest
from django.utils import timezone

from apps.planning import scheduling
from apps.workforce import rules
from apps.workforce.models import (
    Absence,
    RuleDerogation,
    WorkerQualification,
    WorkRuleSet,
)
from conftest import aware

DAY = timezone.localdate() + dt.timedelta(days=10)


def ev(worker, start, end, day=DAY, quals=()):
    return rules.evaluate(worker, tz_name="Europe/Rome", starts_at=aware(day, start), ends_at=aware(day, end),
                          required_qualifications=quals)


def codes(e):
    return {f.code for f in e.failures}


def make_shift(world, crew, start, end, day=DAY, **kw):
    class A:  # minimal actor for service calls
        user = world.users["coordinator"]
        organization = world.org
        roles = frozenset({"coordinator"})

    return scheduling.create_shift(A, site=world.site_a, starts_at=aware(day, start), ends_at=aware(day, end), **kw), A


def test_clean_shift_passes(crew):
    e = ev(crew.workers[0], "08:00", "14:00", quals=[crew.safety])
    assert e.passed, e.as_json()


def test_overlap_and_rest_period(world, crew):
    w = crew.workers[0]
    shift, actor = make_shift(world, crew, "14:00", "22:00")
    scheduling.assign_worker(actor, shift, w)
    assert "SHIFT_OVERLAP" in codes(ev(w, "20:00", "23:00"))
    # 22:00 → 06:00 next day = 8h rest < 11h
    assert "REST_PERIOD" in codes(ev(w, "06:00", "12:00", day=DAY + dt.timedelta(days=1)))
    assert ev(w, "09:00", "15:00", day=DAY + dt.timedelta(days=1)).passed


def test_daily_limit_and_hr_derogation(world, crew):
    w = crew.workers[0]
    assert "MAX_DAILY_MINUTES" in codes(ev(w, "06:00", "17:00"))  # 660 > 600
    RuleDerogation.objects.create(organization=world.org, ruleset=crew.ruleset, worker=w, rule_code="MAX_DAILY_MINUTES",
                                  value=720, valid_from=DAY, valid_to=DAY, reason="picco evento",
                                  approved_by=world.users["hr"])
    e = ev(w, "06:00", "17:00")
    assert e.passed and any(f.outcome == "derogated" for f in e.findings)


def test_non_derogable_rule_cannot_be_derogated(world, crew):
    api = world.api("hr")
    res = api.post("/api/v1/rule-derogations", {
        "ruleset": str(crew.ruleset.pk), "worker": str(crew.workers[0].pk), "rule_code": "REST_PERIOD", "value": 300,
        "valid_from": DAY.isoformat(), "valid_to": DAY.isoformat(), "reason": "urgente"}, format="json")
    assert res.status_code == 422 and res.json()["code"] == "RULE_NOT_DEROGABLE"
    # Coordinators and admins cannot create derogations at all.
    for user in ("coordinator", "admin"):
        assert world.api(user).post("/api/v1/rule-derogations", {}, format="json").status_code == 403


def test_expired_qualification(world, crew):
    w = crew.workers[0]
    WorkerQualification.objects.filter(worker=w).update(expires_on=DAY - dt.timedelta(days=1))
    assert "QUALIFICATION_EXPIRED" in codes(ev(w, "08:00", "12:00", quals=[crew.safety]))


def test_unvalidated_ruleset_blocks(world, crew):
    crew.ruleset.status = WorkRuleSet.Status.DRAFT
    crew.ruleset.save()
    assert "RULESET_NOT_VALIDATED" in codes(ev(crew.workers[0], "08:00", "12:00"))


def test_absence_blocks(world, crew):
    w = crew.workers[0]
    Absence.objects.create(organization=world.org, worker=w, starts_at=aware(DAY, "00:00"),
                           ends_at=aware(DAY + dt.timedelta(days=1), "00:00"), category="vacation", status="approved")
    assert "WORKER_UNAVAILABLE" in codes(ev(w, "08:00", "12:00"))


def test_consecutive_days(world, crew):
    w = crew.workers[0]
    for i in range(6):
        shift, actor = make_shift(world, crew, "08:00", "12:00", day=DAY + dt.timedelta(days=i))
        scheduling.assign_worker(actor, shift, w)
    assert "MAX_CONSECUTIVE_DAYS" in codes(ev(w, "08:00", "12:00", day=DAY + dt.timedelta(days=6)))


def test_only_hr_validates_rulesets(world):
    rs = world.api("hr").post("/api/v1/work-rulesets", {"name": "Nuovo", "derogable_rules": []}, format="json").json()
    for user in ("admin", "coordinator"):
        res = world.api(user).post(f"/api/v1/work-rulesets/{rs['id']}/validate",
                                   {"version": rs["version"], "validation_reference": "x"}, format="json")
        assert res.status_code == 403
    res = world.api("hr").post(f"/api/v1/work-rulesets/{rs['id']}/validate", {"version": rs["version"]}, format="json")
    assert res.status_code == 400
    res = world.api("hr").post(f"/api/v1/work-rulesets/{rs['id']}/validate",
                               {"version": rs["version"], "validation_reference": "Parere n. 2"}, format="json")
    assert res.json()["status"] == "validated"
    res = world.api("hr").patch(f"/api/v1/work-rulesets/{rs['id']}", {"max_daily_minutes": 900,
                                                                     "version": res.json()["version"]}, format="json")
    assert res.json()["code"] == "RULESET_IMMUTABLE"


@pytest.mark.parametrize("dst_day,minutes", [(dt.date(2027, 3, 28), 420), (dt.date(2027, 10, 31), 540)])
def test_night_shift_duration_across_dst(world, crew, dst_day, minutes):
    """22:00 → 06:00 lasts 7h in spring and 9h in autumn (Europe/Rome)."""
    w = crew.workers[0]
    start = aware(dst_day - dt.timedelta(days=1), "22:00")
    end = aware(dst_day, "06:00")
    e = rules.evaluate(w, tz_name="Europe/Rome", starts_at=start, ends_at=end)
    daily = next(f for f in e.findings if f.code == "MAX_DAILY_MINUTES")
    assert daily.data["value"] == minutes


def test_expiring_qualifications_notified_once_per_day(world, crew):
    from django.core.management import call_command

    from apps.core.models import OutboxEvent

    WorkerQualification.objects.filter(worker=crew.workers[0]).update(expires_on=timezone.localdate() + dt.timedelta(days=5))
    call_command("check_expiring_qualifications", "--days", "30")
    call_command("check_expiring_qualifications", "--days", "30")
    assert OutboxEvent.objects.filter(event_type="qualification.expiring").count() == 1
