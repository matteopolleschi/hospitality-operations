import datetime as dt
import time

import pytest
from django.db import connection, transaction
from django.test import Client as HttpClient
from django.utils import timezone

from apps.access import mfa
from apps.access.models import MfaDevice
from apps.notifications.jobs import run_all
from apps.notifications.models import Notification
from apps.orders.models import RecurringOrder, ServiceOrder
from apps.workforce import rules as work_rules
from apps.workforce.models import SiteTravelTime
from conftest import aware

LINE = {"service_code": "ROOM_CHECKOUT", "quantity": 5, "window_start": "09:00", "window_end": "14:00"}


def test_recurring_orders_are_generated_once(world):
    api = world.api("hotel_a")
    body = {"site": str(world.site_a.pk), "weekdays": list(range(7)), "start_date": str(timezone.localdate()), "lines": [LINE]}
    assert api.post("/api/v1/recurring-orders", {**body, "lines": [{**LINE, "worker_id": "x"}]}, format="json").status_code == 403
    assert api.post("/api/v1/recurring-orders", {**body, "site": str(world.site_b.pk)}, format="json").status_code == 400
    res = api.post("/api/v1/recurring-orders", body, format="json")
    assert res.status_code == 201 and len(res.json()["created_orders"]) == 14, res.json()
    assert run_all()["recurring_orders"] == 0
    assert ServiceOrder.objects.filter(status="submitted").count() == 14
    api.post(f"/api/v1/recurring-orders/{res.json()['id']}/stop", {"version": 1}, format="json")
    assert not RecurringOrder.objects.get().active


def test_notifications_reach_only_the_right_people(world, mailoutbox, settings):
    settings.EMAIL_HOST = "smtp.test"
    world.users["coordinator"].email = "coord@example.com"
    world.users["coordinator"].save()
    world.api("hotel_a").post("/api/v1/orders", {"site_id": str(world.site_a.pk), "lines": [LINE],
                                                 "service_date": str(timezone.localdate() + dt.timedelta(days=5))}, format="json")
    assert "failed" not in run_all().values()
    [n] = Notification.objects.all()
    assert n.user == world.users["coordinator"] and n.title == "Nuovo ordine"
    assert [m.to for m in mailoutbox] == [["coord@example.com"]] and "Aurora" not in mailoutbox[0].body
    run_all()
    assert len(mailoutbox) == 1
    order = ServiceOrder.objects.get()
    world.api("coordinator").post(f"/api/v1/orders/{order.pk}/accept", {"version": order.version}, format="json")
    run_all()
    assert len(world.api("hotel_a").get("/api/v1/notifications").json()["results"]) == 1
    assert world.api("hotel_b").get("/api/v1/notifications").json()["results"] == []
    assert world.api("hotel_a").post("/api/v1/notifications/read-all").json() == {"read": 1}


def test_split_shifts_need_travel_time(world, crew):
    from apps.planning import scheduling

    class Coordinator:
        user, organization, roles = world.users["coordinator"], world.org, frozenset({"coordinator"})

    day, w = timezone.localdate() + dt.timedelta(days=10), crew.workers[0]
    shift = scheduling.create_shift(Coordinator, site=world.site_b, starts_at=aware(day, "08:00"), ends_at=aware(day, "11:00"))
    scheduling.assign_worker(Coordinator, shift, w)

    def codes(start, on=day):
        ev = work_rules.evaluate(w, tz_name="Europe/Rome", site_id=world.site_a.pk, starts_at=aware(on, start),
                                 ends_at=aware(on, start) + dt.timedelta(hours=3))
        return {f.code for f in ev.failures}

    assert codes("12:00") == {"REST_PERIOD"}  # split shifts are off by default
    type(crew.ruleset).objects.update(allow_split_shifts=True)
    assert codes("12:00") == {"TRAVEL_TIME_UNKNOWN"}
    SiteTravelTime.objects.create(organization=world.org, site_a=world.site_a, site_b=world.site_b, minutes=45)
    assert codes("11:30") == {"TRAVEL_TIME"} and codes("12:00") == set()
    # The daily rest between two days still applies.
    late = scheduling.create_shift(Coordinator, site=world.site_a, starts_at=aware(day, "19:00"), ends_at=aware(day, "22:00"))
    scheduling.assign_worker(Coordinator, late, w)
    assert codes("06:00", day + dt.timedelta(days=1)) == {"REST_PERIOD"}


def login(user):
    c = HttpClient()
    return c, c.post("/api/v1/auth/login", {"username": user, "password": "x" * 16}, content_type="application/json").json()


def test_privileged_roles_need_a_second_factor(world, settings):
    settings.MFA_ENFORCED = True
    c, me = login("finance")
    assert me["mfa"] == "setup"
    assert c.get("/api/v1/invoices").json()["code"] == "MFA_REQUIRED"
    post = lambda path, body: c.post(f"/api/v1/auth/mfa/{path}", body, content_type="application/json")  # noqa: E731
    assert post("setup", {}).json()["otpauth_url"].startswith("otpauth://totp/")
    device = MfaDevice.objects.get()
    code = mfa.code_at(mfa.secret_for(device), int(time.time()) // 30)
    assert post("verify", {"code": "000000" if code != "000000" else "000001"}).status_code == 400
    done = post("verify", {"code": code}).json()
    assert done["mfa"] == "ok" and len(done["recovery_codes"]) == 8
    assert c.get("/api/v1/invoices").status_code == 200

    c, me = login("finance")
    assert me["mfa"] == "verify"
    assert post("verify", {"code": code}).status_code == 400  # a code works once
    assert post("setup", {}).status_code == 409  # a stolen password cannot re-enrol
    assert post("verify", {"code": done["recovery_codes"][0]}).status_code == 200
    # Coordinators work with the password only.
    c, me = login("coordinator")
    assert me["mfa"] == "ok" and c.get("/api/v1/orders").status_code == 200


def test_totp_matches_rfc6238():
    assert mfa.code_at(b"12345678901234567890", 59 // 30) == "287082"
    assert mfa.code_at(b"12345678901234567890", 1111111109 // 30) == "081804"


def test_row_level_security_hides_other_tenants(world):
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL only")
    from apps.core import rls
    from apps.core.models import Organization
    from apps.crm.models import Client

    other = Organization.objects.create(legal_name="Altra S.r.l.")
    Client.objects.create(organization=other, legal_name="Hotel Altrui")
    with transaction.atomic():  # SET LOCAL and the probe role last until its rollback
        with connection.cursor() as cur:
            cur.execute("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")
            if cur.fetchone()[0]:  # superusers bypass RLS: act as a normal role
                role = f"rls_probe_{connection.settings_dict['NAME']}"
                cur.execute(f'CREATE ROLE "{role}"')
                cur.execute(f'GRANT SELECT ON ALL TABLES IN SCHEMA public TO "{role}"')
                cur.execute(f'SET LOCAL ROLE "{role}"')
        assert Client.objects.count() == 3
        rls.set_organization(world.org.pk)
        assert Client.objects.count() == 2  # even without any filter in the query
        rls.clear()
        assert Client.objects.count() == 3
        transaction.set_rollback(True)
    with connection.cursor() as cur:
        cur.execute("SELECT count(*) FROM pg_policies WHERE policyname = 'tenant_isolation'")
        assert cur.fetchone()[0] > 40


def test_demo_seed_endpoint(client, db, settings):
    settings.OPS_TOKEN = "tok"
    auth = {"HTTP_AUTHORIZATION": "Bearer tok", "content_type": "application/json"}
    assert client.post("/ops/seed", {"password": "x" * 14}, **auth).status_code == 404
    settings.ALLOW_DEMO_SEED = True
    assert client.post("/ops/seed", {"password": "short"}, **auth).status_code == 400
    assert client.post("/ops/seed", {"password": "x" * 14}, **auth).json() == {"status": "ok"}
    counts = ServiceOrder.objects.count()
    assert counts >= 7
    assert client.post("/ops/seed", {"password": "x" * 14}, **auth).status_code == 200
    assert ServiceOrder.objects.count() == counts
    assert client.post("/ops/jobs", **auth).status_code == 200


def test_ops_migrate_reports_when_done(client, db, settings):
    settings.OPS_TOKEN = "tok"
    res = client.post("/ops/migrate", HTTP_AUTHORIZATION="Bearer tok")
    assert res.json() == {"status": "ok", "applied": [], "remaining": 0}
