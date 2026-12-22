import datetime as dt
import uuid
from decimal import Decimal

from django.utils import timezone

from apps.attendance.models import AttendanceEvent, SiteCheckinCode, Timesheet
from apps.finance.models import CostEntry


def test_check_in_out_uses_server_time_and_moves_order(flow):
    flow.planned()
    e = flow.event("check_in", client_time="2020-01-01T00:00:00Z")  # ignored when online
    assert e["verified"] and e["occurred_at"][:4] == str(timezone.now().year)
    flow.order.refresh_from_db()
    assert flow.order.status == "in_progress"
    flow.event("check_out")
    flow.assignment.refresh_from_db()
    assert flow.assignment.status == "completed"
    assert Timesheet.objects.get().status == "submitted"


def test_offline_event_sent_twice_counts_once_and_needs_review(flow):
    flow.planned()
    uid, when = uuid.uuid4(), (timezone.now() - dt.timedelta(minutes=20)).isoformat()
    first = flow.event("check_in", uuid=uid, offline=True, client_time=when)
    again = flow.event("check_in", status=200, uuid=uid, offline=True, client_time=when)
    assert first["id"] == again["id"] and not first["verified"]
    assert AttendanceEvent.objects.count() == 1
    flow.event("check_out")
    ts = Timesheet.objects.get()
    assert ts.needs_review and ts.worked_minutes in (19, 20)
    # Unverified hours need a reason; the worker can never approve them.
    res = flow.coord.post(f"/api/v1/timesheets/{ts.pk}/approve", {"version": ts.version}, format="json")
    assert res.json()["code"] == "REASON_REQUIRED"
    assert flow.me.post(f"/api/v1/timesheets/{ts.pk}/approve", {}, format="json").status_code == 403


def test_wrong_order_window_and_foreign_assignment(flow, world, crew):
    flow.planned()
    assert flow.event("check_out", status=409)["code"] == "INVALID_TRANSITION"
    other = crew.worker("OTHER", with_user=True)
    res = world.api(other.user.username).post("/api/v1/attendance/events", {
        "event_uuid": str(uuid.uuid4()), "type": "check_in", "assignment_id": str(flow.assignment.pk)}, format="json")
    assert res.status_code == 404
    old = (timezone.now() - dt.timedelta(hours=5)).isoformat()
    assert flow.event("check_in", status=409, offline=True, client_time=old)["code"] == "VALIDATION_ERROR"


def test_site_code(flow, world):
    SiteCheckinCode.objects.create(organization=world.org, site=world.site_a, code="ROMA-1234", required=True)
    flow.planned()
    flow.event("check_in", status=400)
    flow.event("check_in", status=400, site_code="wrong-code")
    assert flow.event("check_in", site_code="ROMA-1234")["verified"]


def test_intermittent_check_in_blocked_without_notice(world, crew):
    from conftest import Flow

    f = Flow(world, crew, worker=crew.worker("INT9", contract_type="intermittent", with_user=True)).planned()
    a = f.me.get("/api/v1/me/assignments").json()["results"][0]
    f.post(f.me, f"me/assignments/{a['id']}/confirm", {"version": a["version"]})
    assert f.event("check_in", status=422)["code"] == "CALL_NOTICE_REQUIRED"
    assert not AttendanceEvent.objects.exists()


def test_approval_and_adjustment_keep_history_and_costs(flow):
    flow.planned(hours=1, minutes_ago=120)
    now = timezone.now()
    ts = flow.post(flow.coord, "timesheets/manual", {
        "assignment": str(flow.assignment.pk), "started_at": (now - dt.timedelta(minutes=120)).isoformat(),
        "ended_at": (now - dt.timedelta(minutes=60)).isoformat(), "reason": "telefono scarico"}, 201)
    ts = flow.post(flow.coord, f"timesheets/{ts['id']}/approve", {"version": ts["version"], "reason": "verificato"})
    assert ts["approved_minutes"] == 60 and ts["revision"] == 1
    assert CostEntry.objects.get().amount == Decimal("20.00")
    ts = flow.post(flow.coord, f"timesheets/{ts['id']}/adjust",
                   {"version": ts["version"], "approved_minutes": 45, "reason": "pausa"})
    assert [r["approved_minutes"] for r in ts["revisions"]] == [60, 45]
    assert sum(c.amount for c in CostEntry.objects.all()) == Decimal("15.00")
