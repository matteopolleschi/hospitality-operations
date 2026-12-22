"""Tenant isolation and deny-by-default (§2, §12)."""

from apps.access.roles import Role
from apps.core.models import AuditEvent, Organization
from apps.crm.models import Client, Site
from apps.orders.models import ServiceOrder
from conftest import order_payload


def test_hotel_a_cannot_read_order_of_hotel_b(world, future_date):
    res = world.api("hotel_b").post("/api/v1/orders", order_payload(world.site_b, future_date), format="json")
    assert res.status_code == 201, res.json()
    order_b = res.json()["id"]

    api_a = world.api("hotel_a")
    assert api_a.get(f"/api/v1/orders/{order_b}").status_code == 404
    assert api_a.get("/api/v1/orders").json()["results"] == []
    assert world.api("coordinator").get(f"/api/v1/orders/{order_b}").status_code == 200


def test_hotel_cannot_order_for_another_hotels_site(world, future_date):
    res = world.api("hotel_a").post("/api/v1/orders", order_payload(world.site_b, future_date), format="json")
    assert res.status_code == 400
    assert "site_id" in res.json()["fields"]
    assert not ServiceOrder.objects.exists()


def test_hotel_site_restriction(world, future_date):
    second = Site.objects.create(organization=world.org, client=world.client_a, name="Aurora Milano")
    world.hotel_a.memberships.get().sites.add(second)  # restricted to the second site only
    res = world.api("hotel_a").get("/api/v1/sites")
    assert [s["id"] for s in res.json()["results"]] == [str(second.pk)]


def test_other_organization_is_invisible(world):
    other = Organization.objects.create(legal_name="Other Co")
    Client.objects.create(organization=other, legal_name="Foreign Hotel")
    names = [c["legal_name"] for c in world.api("admin").get("/api/v1/clients").json()["results"]]
    assert "Foreign Hotel" not in names
    assert len(names) == 2


def test_hotel_sees_limited_client_fields(world):
    res = world.api("hotel_a").get("/api/v1/clients")
    [client] = res.json()["results"]
    assert "credit_limit" not in client


def test_hotel_cannot_assign_workers_and_attempt_is_audited(world, future_date):
    payload = order_payload(world.site_a, future_date)
    payload["lines"][0]["worker_id"] = "11111111-1111-1111-1111-111111111111"
    res = world.api("hotel_a").post("/api/v1/orders", payload, format="json")
    assert res.status_code == 403
    assert res.json()["code"] == "FORBIDDEN_FIELD"
    assert "lines[0].worker_id" in res.json()["fields"]
    assert not ServiceOrder.objects.exists()
    event = AuditEvent.objects.get(event="access.denied")
    assert event.actor_repr == "hotel_a" and event.data["path"] == "/api/v1/orders"


def test_role_not_listed_is_denied(world):
    # Workers have no access to CRM; HR has no access to quotes.
    assert world.api("worker").get("/api/v1/clients").status_code == 403
    assert world.api("hr").get("/api/v1/quotes").status_code == 403
    assert world.api("hotel_a").post("/api/v1/services", {}, format="json").status_code == 403
    assert AuditEvent.objects.filter(event="access.denied").count() == 3


def test_hotel_cannot_accept_its_own_order(world, future_date):
    order = world.api("hotel_a").post("/api/v1/orders", order_payload(world.site_a, future_date), format="json").json()
    res = world.api("hotel_a").post(f"/api/v1/orders/{order['id']}/accept", {"version": order["version"]}, format="json")
    assert res.status_code == 403


def test_user_with_multiple_orgs_must_choose(world):
    other = Organization.objects.create(legal_name="Other Co")
    from apps.access.models import Membership

    Membership.objects.create(user=world.users["admin"], organization=other, role=Role.ADMIN)
    api = world.api("admin")
    assert api.get("/api/v1/clients").json()["code"] == "ORGANIZATION_REQUIRED"
    res = api.get("/api/v1/clients", HTTP_X_ORGANIZATION_ID=str(other.pk))
    assert res.status_code == 200 and res.json()["results"] == []
