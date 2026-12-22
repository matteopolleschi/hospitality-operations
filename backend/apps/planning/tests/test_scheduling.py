import datetime as dt
import threading

import pytest
from django.db import connection
from django.utils import timezone

from apps.core.models import AuditEvent
from apps.planning.models import Assignment, ReplacementTask
from conftest import aware

DAY = timezone.localdate() + dt.timedelta(days=10)


def shift(world, start="08:00", end="14:00", day=DAY, quals=()):
    res = world.api("coordinator").post("/api/v1/shifts", {
        "site": str(world.site_a.pk), "starts_at": aware(day, start).isoformat(), "ends_at": aware(day, end).isoformat(),
        "required_qualifications": [str(q.pk) for q in quals], "supervisor": world.users["team_lead"].pk
        if "team_lead" in world.users else None}, format="json")
    assert res.status_code == 201, res.json()
    return res.json()


def assign(world, shift_id, worker, user="coordinator"):
    return world.api(user).post("/api/v1/assignments", {"shift": shift_id, "worker": str(worker.pk)}, format="json")


def test_only_daphne_assigns_and_hotel_attempt_is_audited(world, crew):
    s = shift(world)
    res = assign(world, s["id"], crew.workers[0], user="hotel_a")
    assert res.status_code == 403
    assert AuditEvent.objects.filter(event="access.denied", actor_repr="hotel_a").exists()
    assert world.api("hotel_a").get("/api/v1/workers").status_code == 403
    res = assign(world, s["id"], crew.workers[0])
    assert res.status_code == 201 and res.json()["status"] == "confirmed"
    assert res.json()["rule_check"]


def test_overlapping_assignment_rejected(world, crew):
    w = crew.workers[0]
    assert assign(world, shift(world)["id"], w).status_code == 201
    res = assign(world, shift(world, "12:00", "18:00")["id"], w)
    assert res.status_code == 409 and res.json()["code"] == "SHIFT_OVERLAP"


def test_expired_training_blocks_assignment(world, crew):
    from apps.workforce.models import WorkerQualification

    w = crew.workers[0]
    WorkerQualification.objects.filter(worker=w).update(expires_on=DAY - dt.timedelta(days=1))
    res = assign(world, shift(world, quals=[crew.safety])["id"], w)
    assert res.status_code == 422 and res.json()["code"] == "QUALIFICATION_EXPIRED"
    from apps.workforce.models import RuleCheck

    assert RuleCheck.objects.filter(worker=w, passed=False).exists()  # the failed decision is logged


@pytest.mark.django_db(transaction=True)
def test_concurrent_overlapping_assignments_only_one_wins(world, crew):
    if connection.vendor != "postgresql":
        pytest.skip("needs a multi-connection database")
    from apps.planning import scheduling
    from apps.planning.models import Shift

    w = crew.workers[0]
    s1, s2 = shift(world), shift(world, "10:00", "16:00")

    class A:
        user = world.users["coordinator"]
        organization = world.org
        roles = frozenset({"coordinator"})

    barrier, results = threading.Barrier(2), []

    def run(shift_id):
        try:
            barrier.wait()
            scheduling.assign_worker(A, Shift.objects.get(pk=shift_id), w)
            results.append("ok")
        except Exception as exc:  # noqa: BLE001
            results.append(getattr(exc, "code", repr(exc)))
        finally:
            connection.close()

    threads = [threading.Thread(target=run, args=(sid,)) for sid in (s1["id"], s2["id"])]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results) == ["SHIFT_OVERLAP", "ok"], results
    assert Assignment.objects.filter(worker=w, status__in=Assignment.OCCUPYING).count() == 1


def test_intermittent_call_requires_confirmation_and_notice(world, crew):
    w = crew.worker("INT01", contract_type="intermittent", with_user=True)
    s = shift(world, day=timezone.localdate(), start="23:00", end="23:45")
    a = assign(world, s["id"], w).json()
    assert a["status"] == "offered"
    coord = world.api("coordinator")
    res = coord.post(f"/api/v1/assignments/{a['id']}/start", {"version": a["version"]}, format="json")
    assert res.status_code == 409  # not confirmed by the worker

    me = world.api("user_int01")
    mine = me.get("/api/v1/me/assignments").json()["results"]
    assert [m["id"] for m in mine] == [a["id"]] and mine[0]["can_decline"] is True
    a = me.post(f"/api/v1/me/assignments/{a['id']}/confirm", {"version": a["version"]}, format="json").json()
    assert a["status"] == "confirmed"

    res = coord.post(f"/api/v1/assignments/{a['id']}/start", {"version": a["version"]}, format="json")
    assert res.status_code == 422 and res.json()["code"] == "CALL_NOTICE_REQUIRED"
    assert AuditEvent.objects.filter(event="assignment.start_blocked").exists()

    # Coordinators cannot record the notice; HR does, with the receipt.
    body = {"channel": "cliclavoro", "submitted_at": timezone.now().isoformat(), "external_receipt": "PROT-123"}
    assert coord.post(f"/api/v1/assignments/{a['id']}/call-notices", body, format="json").status_code == 403
    assert world.api("hr").post(f"/api/v1/assignments/{a['id']}/call-notices", body, format="json").status_code == 201
    res = coord.post(f"/api/v1/assignments/{a['id']}/start", {"version": a["version"]}, format="json")
    assert res.status_code == 200 and res.json()["status"] == "started"


def test_decline_rules_and_replacement(world, crew):
    perm = crew.worker("PERM1", with_user=True)
    s = shift(world)
    a = assign(world, s["id"], perm).json()
    res = world.api("user_perm1").post(f"/api/v1/me/assignments/{a['id']}/decline", {"version": a["version"]}, format="json")
    assert res.status_code == 409  # employees with obligation cannot decline (only offered can be declined)

    inter = crew.worker("INT02", contract_type="intermittent", with_user=True)
    s2 = shift(world, day=DAY + dt.timedelta(days=1))
    b = assign(world, s2["id"], inter).json()
    res = world.api("user_int02").post(f"/api/v1/me/assignments/{b['id']}/decline",
                                       {"version": b["version"], "reason": "impegno"}, format="json")
    assert res.json()["status"] == "declined"
    task = ReplacementTask.objects.get(assignment_id=b["id"])
    assert task.reason == "declined" and task.status == "open"

    res = world.api("coordinator").post(f"/api/v1/assignments/{b['id']}/replace",
                                        {"worker_id": str(crew.workers[1].pk), "reason": "rifiuto", "version": 2},
                                        format="json")
    assert res.status_code == 201, res.json()
    new = Assignment.objects.get(pk=res.json()["id"])
    assert str(new.replaces_id) == b["id"] and new.status == "confirmed"
    task.refresh_from_db()
    assert task.status == "resolved" and task.resolved_by_assignment_id == new.pk


def test_worker_reports_sickness_generates_task_and_replacement_keeps_history(world, crew):
    w = crew.worker("PERM2", with_user=True)
    s = shift(world)
    a = assign(world, s["id"], w).json()
    me = world.api("user_perm2")
    res = me.post("/api/v1/me/absences", {"starts_at": aware(DAY, "00:00").isoformat(),
                                          "ends_at": aware(DAY + dt.timedelta(days=2), "00:00").isoformat(),
                                          "category": "sick"}, format="json")
    assert res.status_code == 201 and res.json()["status"] == "reported"
    [task] = ReplacementTask.objects.filter(assignment_id=a["id"])
    assert task.reason == "absence"

    # Team lead proposes; coordinator replaces.
    lead = world.api("team_lead")
    t = lead.get("/api/v1/replacement-tasks").json()["results"][0]
    res = lead.post(f"/api/v1/replacement-tasks/{t['id']}/propose", {"worker": str(crew.workers[2].pk),
                                                                     "version": t["version"]}, format="json")
    assert res.json()["status"] == "proposed"
    assert lead.post(f"/api/v1/assignments/{a['id']}/replace", {}, format="json").status_code == 403
    res = world.api("coordinator").post(f"/api/v1/assignments/{a['id']}/replace",
                                        {"worker_id": str(crew.workers[2].pk), "reason": "malattia", "version": a["version"]},
                                        format="json")
    assert res.status_code == 201, res.json()
    old = Assignment.objects.get(pk=a["id"])
    assert old.status == "replaced" and old.replaced_by.worker_id == crew.workers[2].pk
    # The coordinator never sees the absence reason; HR does.
    coord_view = world.api("coordinator").get("/api/v1/absences").json()["results"][0]
    assert "restricted_reason" not in coord_view and "category" not in coord_view


def test_worker_sees_only_own_assignments(world, crew):
    w1 = crew.worker("SELF1", with_user=True)
    w2 = crew.worker("SELF2", with_user=True)
    a1 = assign(world, shift(world)["id"], w1).json()
    a2 = assign(world, shift(world, day=DAY + dt.timedelta(days=1))["id"], w2).json()
    me = world.api("user_self1")
    ids = [x["id"] for x in me.get("/api/v1/me/assignments").json()["results"]]
    assert ids == [a1["id"]]
    assert me.post(f"/api/v1/me/assignments/{a2['id']}/confirm", {"version": 1}, format="json").status_code == 404
    assert me.get("/api/v1/assignments").status_code == 403
    assert me.get("/api/v1/workers").status_code == 403


def test_coordinator_view_hides_private_data(world, crew):
    res = world.api("coordinator").get(f"/api/v1/workers/{crew.workers[0].pk}").json()
    assert "private_phone" not in res and "first_name" not in res
    res = world.api("hr").get(f"/api/v1/workers/{crew.workers[0].pk}").json()
    assert res["private_phone"].startswith("+39")
    assert world.api("coordinator").get("/api/v1/worker-costs").status_code == 403
    assert world.api("finance").get("/api/v1/worker-costs").status_code == 200


def test_team_lead_sees_only_supervised_shifts(world, crew):
    shift(world)  # supervised by team_lead
    world.api("coordinator").post("/api/v1/shifts", {
        "site": str(world.site_a.pk), "starts_at": aware(DAY, "15:00").isoformat(),
        "ends_at": aware(DAY, "18:00").isoformat()}, format="json")
    assert len(world.api("team_lead").get("/api/v1/shifts").json()["results"]) == 1
    assert len(world.api("coordinator").get("/api/v1/shifts").json()["results"]) == 2
