import datetime as dt
from decimal import Decimal

from django.utils import timezone

from apps.core.models import OutboxEvent
from apps.orders.models import ServiceOrder
from conftest import order_payload


def create(world, user="hotel_a", site=None, date=None, **extra):
    date = date or timezone.localdate() + dt.timedelta(days=30)
    res = world.api(user).post("/api/v1/orders", order_payload(site or world.site_a, date, **extra), format="json")
    assert res.status_code == 201, res.json()
    return res.json()


def test_hotel_order_is_submitted_with_rate_snapshot(world):
    order = create(world)
    assert order["status"] == "submitted"
    [line] = order["lines"]
    assert line["unit_price"] == "18.50" and line["vat_rule"] == "IVA22"
    assert line["standard_minutes"] == 40 and line["estimated_minutes"] == "800.00"
    assert order["contract_version"] == str(world.cv_a.pk)
    assert OutboxEvent.objects.filter(event_type="order.submitted").count() == 1


def test_order_without_active_contract(world):
    world.cv_a.status = "suspended"
    world.cv_a.save()
    res = world.api("hotel_a").post("/api/v1/orders", order_payload(world.site_a, timezone.localdate()), format="json")
    assert res.status_code == 422 and res.json()["code"] == "CONTRACT_INACTIVE"
    assert not ServiceOrder.objects.exists()


def test_order_without_rate(world):
    from apps.catalog.models import Service

    Service.objects.create(organization=world.org, code="LAUNDRY_KG", name="Lavanderia", unit="kg", standard_minutes=3)
    payload = order_payload(world.site_a, timezone.localdate() + dt.timedelta(days=3))
    payload["lines"].append({"service_code": "LAUNDRY_KG", "quantity": 50, "window_start": "08:00", "window_end": "12:00"})
    res = world.api("hotel_a").post("/api/v1/orders", payload, format="json")
    assert res.status_code == 422 and res.json()["code"] == "RATE_NOT_FOUND"
    assert list(res.json()["fields"]) == ["lines.LAUNDRY_KG"]


def test_coordinator_accepts_and_rejects(world):
    a = create(world)
    coord = world.api("coordinator")
    res = coord.post(f"/api/v1/orders/{a['id']}/accept", {"version": a["version"]}, format="json")
    assert res.json()["status"] == "accepted"
    b = create(world, date=timezone.localdate() + dt.timedelta(days=31))
    res = coord.post(f"/api/v1/orders/{b['id']}/reject", {"version": b["version"]}, format="json")
    assert res.json()["code"] == "REASON_REQUIRED"
    res = coord.post(f"/api/v1/orders/{b['id']}/reject", {"version": b["version"], "reason": "data non coperta"},
                     format="json")
    assert res.json()["status"] == "rejected"
    res = coord.post(f"/api/v1/orders/{b['id']}/accept", {"version": res.json()["version"]}, format="json")
    assert res.status_code == 409 and res.json()["code"] == "INVALID_TRANSITION"


def test_duplicate_external_reference_rejected(world):
    create(world)
    res = world.api("hotel_a").post(
        "/api/v1/orders", order_payload(world.site_a, timezone.localdate() + dt.timedelta(days=30)), format="json")
    assert res.status_code == 400 and "external_reference" in res.json()["fields"]


def test_idempotent_order_creation(world):
    api = world.api("hotel_a")
    payload = order_payload(world.site_a, timezone.localdate() + dt.timedelta(days=30))
    first = api.post("/api/v1/orders", payload, format="json", HTTP_IDEMPOTENCY_KEY="abc-1")
    second = api.post("/api/v1/orders", payload, format="json", HTTP_IDEMPOTENCY_KEY="abc-1")
    assert first.status_code == second.status_code == 201
    assert first.json()["id"] == second.json()["id"]
    assert second["Idempotent-Replayed"] == "true"
    assert ServiceOrder.objects.count() == 1
    other = dict(payload, external_reference="different")
    res = api.post("/api/v1/orders", other, format="json", HTTP_IDEMPOTENCY_KEY="abc-1")
    assert res.status_code == 422 and res.json()["code"] == "IDEMPOTENCY_KEY_REUSED"


def test_change_before_cutoff_is_applied_immediately(world):
    order = create(world)
    line_id = order["lines"][0]["id"]
    res = world.api("hotel_a").post(f"/api/v1/orders/{order['id']}/change-requests",
                                    {"kind": "modify", "changes": [{"line_id": line_id, "quantity": 15}]}, format="json")
    assert res.status_code == 201, res.json()
    assert res.json()["status"] == "applied" and res.json()["penalty_amount"] == "0.00"
    detail = world.api("hotel_a").get(f"/api/v1/orders/{order['id']}").json()
    assert detail["lines"][0]["quantity"] == "15.00"


def test_change_after_cutoff_requires_reason_and_decision_with_penalty(world):
    # Service tomorrow with 24h cutoff from local midnight ⇒ cutoff already passed.
    tomorrow = timezone.localdate() + dt.timedelta(days=1)
    order = create(world, date=tomorrow)
    line_id = order["lines"][0]["id"]
    hotel = world.api("hotel_a")
    url = f"/api/v1/orders/{order['id']}/change-requests"
    body = {"kind": "modify", "changes": [{"line_id": line_id, "quantity": 12}]}
    res = hotel.post(url, body, format="json")
    assert res.json()["code"] == "REASON_REQUIRED"
    res = hotel.post(url, {**body, "reason": "gruppo cancellato"}, format="json")
    cr = res.json()
    assert cr["status"] == "pending" and cr["after_cutoff"] is True

    # Hotel cannot decide; coordinator approves.
    assert hotel.post(f"/api/v1/change-requests/{cr['id']}/approve", {"version": cr["version"]},
                      format="json").status_code == 403
    res = world.api("coordinator").post(f"/api/v1/change-requests/{cr['id']}/approve", {"version": cr["version"]},
                                        format="json")
    assert res.status_code == 200, res.json()
    # 8 rooms removed × 18.50 × 50% penalty
    assert res.json()["status"] == "approved" and Decimal(res.json()["penalty_amount"]) == Decimal("74.00")
    assert hotel.get(f"/api/v1/orders/{order['id']}").json()["lines"][0]["quantity"] == "12.00"


def test_hotel_cannot_cancel_directly_after_cutoff(world):
    order = create(world, date=timezone.localdate() + dt.timedelta(days=1))
    res = world.api("hotel_a").post(f"/api/v1/orders/{order['id']}/cancel", {"version": order["version"]}, format="json")
    assert res.status_code == 409 and res.json()["code"] == "CUTOFF_PASSED"


def test_hotel_cancels_before_cutoff(world):
    order = create(world)
    res = world.api("hotel_a").post(f"/api/v1/orders/{order['id']}/cancel", {"version": order["version"]}, format="json")
    assert res.json()["status"] == "cancelled"


def test_cancel_change_request_after_cutoff_rejected(world):
    order = create(world, date=timezone.localdate() + dt.timedelta(days=1))
    cr = world.api("hotel_a").post(f"/api/v1/orders/{order['id']}/change-requests",
                                   {"kind": "cancel", "reason": "chiusura"}, format="json").json()
    coord = world.api("coordinator")
    res = coord.post(f"/api/v1/change-requests/{cr['id']}/reject", {"version": cr["version"]}, format="json")
    assert res.json()["code"] == "REASON_REQUIRED"
    res = coord.post(f"/api/v1/change-requests/{cr['id']}/reject", {"version": cr["version"], "reason": "squadra già in viaggio"},
                     format="json")
    assert res.json()["status"] == "rejected"
    assert ServiceOrder.objects.get(pk=order["id"]).status == "submitted"


def test_draft_order_then_submit(world):
    order = create(world, submit=False)
    assert order["status"] == "draft"
    res = world.api("hotel_a").post(f"/api/v1/orders/{order['id']}/submit", {"version": order["version"]}, format="json")
    assert res.json()["status"] == "submitted"
