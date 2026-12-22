import datetime as dt

from django.utils import timezone

from apps.orders.models import ServiceOrder
from apps.planning.models import Assignment, Shift
from apps.workforce.models import Absence
from conftest import aware, order_payload

DAY = timezone.localdate() + dt.timedelta(days=12)


def accepted_order(world, lines):
    payload = order_payload(world.site_a, DAY)
    payload["lines"] = lines
    order = world.api("hotel_a").post("/api/v1/orders", payload, format="json").json()
    res = world.api("coordinator").post(f"/api/v1/orders/{order['id']}/accept", {"version": order["version"]}, format="json")
    assert res.status_code == 200, res.json()
    return res.json()


SPEC_LINES = [  # §7: 30 checkout × 40 + 20 stayover × 25 = 1700 min, +10% = 1870
    {"service_code": "ROOM_CHECKOUT", "quantity": 30, "window_start": "08:00", "window_end": "16:00"},
    {"service_code": "ROOM_STAYOVER", "quantity": 20, "window_start": "08:00", "window_end": "16:00"},
]


def run(world, **extra):
    res = world.api("coordinator").post("/api/v1/planning/runs",
                                        {"site_id": str(world.site_a.pk), "service_date": DAY.isoformat(), **extra},
                                        format="json")
    assert res.status_code == 201, res.json()
    return res.json()


def test_plan_spec_example_and_approve(world, crew):
    accepted_order(world, SPEC_LINES)
    r = run(world)
    assert r["demand_minutes"] == 1870 and r["gap_minutes"] == 0 and r["approvable"], r
    assert len(r["items"]) == 4 and all(i["passed"] for i in r["items"])
    assert sum(sum(a["minutes"] for a in i["allocations"]) for i in r["items"]) == 1870
    # Deterministic: cheapest workers first, same result on re-run.
    assert [i["worker"] for i in r["items"]] == [str(w.pk) for w in crew.workers]
    again = run(world)
    assert [(i["worker"], i["starts_at"], i["ends_at"]) for i in again["items"]] == \
        [(i["worker"], i["starts_at"], i["ends_at"]) for i in r["items"]]

    res = world.api("coordinator").post(f"/api/v1/planning/runs/{r['id']}/approve", {"version": r["version"]}, format="json")
    assert res.status_code == 200, res.json()
    assert res.json()["status"] == "applied"
    assert Shift.objects.filter(planning_item__run_id=r["id"]).count() == 4
    assert Assignment.objects.filter(shift__planning_item__run_id=r["id"], status="confirmed").count() == 4
    assert ServiceOrder.objects.get().status == "planned"
    # The other proposal is now stale: workers are busy.
    res = world.api("coordinator").post(f"/api/v1/planning/runs/{again['id']}/approve", {"version": again["version"]},
                                        format="json")
    assert res.status_code in (409, 422)


def test_gap_makes_run_not_approvable(world, crew):
    accepted_order(world, [{"service_code": "ROOM_CHECKOUT", "quantity": 60, "window_start": "09:00",
                            "window_end": "14:00"}])  # 2640 min in a 5h window, 4 workers = 1200
    r = run(world)
    assert r["gap_minutes"] > 0 and not r["approvable"] and r["gaps"][0]["service_code"] == "ROOM_CHECKOUT"
    res = world.api("coordinator").post(f"/api/v1/planning/runs/{r['id']}/approve", {"version": r["version"]}, format="json")
    assert res.status_code == 422 and res.json()["code"] == "CAPACITY_GAP"


def test_unavailable_and_unqualified_workers_are_skipped(world, crew):
    from apps.workforce.models import WorkerQualification

    world.checkout.required_qualifications.add(crew.safety)
    WorkerQualification.objects.filter(worker=crew.workers[0]).delete()  # cheapest worker not qualified
    Absence.objects.create(organization=world.org, worker=crew.workers[1], starts_at=aware(DAY, "00:00"),
                           ends_at=aware(DAY, "23:00"), category="vacation", status="approved")
    accepted_order(world, [{"service_code": "ROOM_CHECKOUT", "quantity": 10, "window_start": "08:00", "window_end": "16:00"}])
    r = run(world)
    used = {i["worker"] for i in r["items"]}
    assert str(crew.workers[0].pk) not in used and str(crew.workers[1].pk) not in used
    assert any(e["worker_id"] == str(crew.workers[1].pk) for e in r["excluded_workers"])


def test_coordinator_reassigns_with_reason(world, crew):
    accepted_order(world, [{"service_code": "ROOM_STAYOVER", "quantity": 8, "window_start": "08:00", "window_end": "16:00"}])
    r = run(world, worker_ids=[str(w.pk) for w in crew.workers[:2]])
    item = r["items"][0]
    coord = world.api("coordinator")
    body = {"item_id": item["id"], "worker": str(crew.workers[3].pk), "version": r["version"]}
    assert coord.post(f"/api/v1/planning/runs/{r['id']}/reassign", body, format="json").status_code == 400
    res = coord.post(f"/api/v1/planning/runs/{r['id']}/reassign", {**body, "reason": "continuità cliente"}, format="json")
    assert res.status_code == 200, res.json()
    assert res.json()["items"][0]["worker"] == str(crew.workers[3].pk)
    assert res.json()["items"][0]["modified_reason"] == "continuità cliente"
    assert world.api("hotel_a").post("/api/v1/planning/runs", {}, format="json").status_code == 403
