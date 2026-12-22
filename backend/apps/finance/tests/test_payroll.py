import datetime as dt

from django.utils import timezone

from apps.finance.models import PayrollLine, PayrollRuleSet
from apps.finance.payroll import classify, csv_cell
from apps.workforce.models import Absence
from conftest import aware

CODES = {"ordinary": "ORD", "overtime": "STR", "night": "NOT", "holiday": "FES", "vacation": "FER"}
YESTERDAY = timezone.localdate() - dt.timedelta(days=1)


def ruleset(flow):
    r = flow.post(flow.hr, "payroll-rulesets", {"name": "Turismo", "codes": CODES}, 201)
    period = {"period_start": str(YESTERDAY.replace(day=1)), "period_end": str(YESTERDAY), "ruleset": r["id"]}
    assert flow.post(flow.hr, "payroll-batches", period, 422)["code"] == "RULESET_NOT_VALIDATED"
    flow.post(flow.hr, f"payroll-rulesets/{r['id']}/validate", {"validation_reference": "Parere 3"})
    return period


def approved(flow, minutes):
    flow.planned(day=YESTERDAY)
    flow.event("check_in")
    flow.event("check_out")
    [ts] = flow.coord.get("/api/v1/timesheets").json()["results"]
    return flow.post(flow.coord, f"timesheets/{ts['id']}/approve", {"version": ts["version"], "approved_minutes": minutes, "reason": "ok"})


def test_adjustment_after_export_is_a_new_revision(flow, world):
    period = ruleset(flow)
    ts = approved(flow, 100)
    b1 = flow.post(flow.hr, "payroll-batches", period, 201)
    flow.assignment.refresh_from_db()
    assert flow.assignment.status == "payroll_exported"
    assert flow.post(flow.hr, "payroll-batches", period, 422)["code"] == "NOTHING_TO_EXPORT"  # never twice
    flow.post(flow.coord, f"timesheets/{ts['id']}/adjust", {"version": ts["version"], "approved_minutes": 70, "reason": "pausa"})
    b2 = flow.post(flow.hr, "payroll-batches", period, 201)
    assert (b1["number"], b2["number"]) == (1, 2)
    first = PayrollLine.objects.filter(batch=b1["id"])
    second = PayrollLine.objects.filter(batch=b2["id"])
    assert sum(l.minutes for l in first) == 100  # history preserved
    assert sum(l.minutes for l in second) == -30 and all(l.adjustment for l in second)


def test_consultant_sees_only_approved_exports(flow, world):
    from apps.access.roles import Role

    period = ruleset(flow)
    approved(flow, 100)
    b = flow.post(flow.hr, "payroll-batches", period, 201)
    world.user("consultant", Role.PAYROLL_CONSULTANT)
    consultant = world.api("consultant")
    assert consultant.get("/api/v1/payroll-batches").json()["results"] == []
    assert consultant.get("/api/v1/workers").status_code == 403
    flow.post(flow.hr, f"payroll-batches/{b['id']}/approve", {"version": b["version"]})
    res = consultant.get(f"/api/v1/payroll-batches/{b['id']}/export")
    assert res.status_code == 200 and "FLOW1;" in res.content.decode()
    assert flow.coord.get("/api/v1/payroll-batches").status_code == 403


def test_absence_days_exported_once(flow, world):
    period = ruleset(flow)
    first = YESTERDAY.replace(day=1)
    Absence.objects.create(organization=world.org, worker=flow.worker, starts_at=aware(first, "00:00"),
                           ends_at=aware(first + dt.timedelta(days=1), "00:00"), category="vacation", status="approved")
    b = flow.post(flow.hr, "payroll-batches", period, 201)
    assert [(l.code, l.days) for l in PayrollLine.objects.filter(batch=b["id"])] == [("FER", 1)]
    assert flow.post(flow.hr, "payroll-batches", period, 422)["code"] == "NOTHING_TO_EXPORT"


def test_minutes_are_split_across_kinds_and_dst():
    from zoneinfo import ZoneInfo

    tz, r = ZoneInfo("Europe/Rome"), PayrollRuleSet(codes={}, daily_overtime_after=480, holidays=["2027-01-01"],
                                                    night_start=dt.time(22), night_end=dt.time(6))
    assert classify(r, aware(dt.date(2027, 2, 1), "14:00"), 600, tz, 0) == {"ordinary": 480, "overtime": 120}
    assert classify(r, aware(dt.date(2027, 2, 1), "21:00"), 120, tz, 0) == {"ordinary": 60, "night": 60}
    assert classify(r, aware(dt.date(2027, 1, 1), "09:00"), 60, tz, 450) == {"holiday": 30, "overtime": 30}
    # The night of 28 March 2027 is one hour shorter: 7h, all of it night work.
    assert classify(r, aware(dt.date(2027, 3, 27), "22:00"), 420, tz, 0) == {"night": 420}


def test_csv_cells_cannot_be_formulas():
    assert csv_cell("=HYPERLINK(1)") == "'=HYPERLINK(1)" and csv_cell("W001") == "W001"
