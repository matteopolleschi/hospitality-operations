import datetime as dt
from decimal import Decimal

from django.utils import timezone

from apps.planning.capacity import DemandItem, estimate
from conftest import order_payload


def test_specification_example():
    """§7: 30×40 + 20×25 = 1700; +10% = 1870; 4×480 = 1920 available."""
    demand = [DemandItem("ROOM_CHECKOUT", "", Decimal(30), 40), DemandItem("ROOM_STAYOVER", "", Decimal(20), 25)]
    result = estimate(demand, buffer_pct=10, available_minutes=[480] * 4)
    assert result.base_minutes == 1700
    assert result.required_minutes == 1870
    assert result.available_minutes == 1920
    assert result.gap_minutes == 0 and result.surplus_minutes == 50

    tight = estimate(demand, buffer_pct=10, transfer_minutes=60, available_minutes=[480] * 4)
    assert tight.gap_minutes == 10 and tight.has_gap


def test_capacity_endpoint_uses_accepted_orders(world):
    day = timezone.localdate() + dt.timedelta(days=20)
    payload = order_payload(world.site_a, day)
    payload["lines"] = [
        {"service_code": "ROOM_CHECKOUT", "quantity": 30, "window_start": "09:00", "window_end": "14:00"},
        {"service_code": "ROOM_STAYOVER", "quantity": 20, "window_start": "10:00", "window_end": "15:00"},
    ]
    order = world.api("hotel_a").post("/api/v1/orders", payload, format="json").json()
    coord = world.api("coordinator")
    body = {"site_id": str(world.site_a.pk), "service_date": day.isoformat(), "available_minutes": [480, 480, 480]}
    assert coord.post("/api/v1/planning/capacity-estimates", body, format="json").json()["required_minutes"] == 0

    coord.post(f"/api/v1/orders/{order['id']}/accept", {"version": order["version"]}, format="json")
    res = coord.post("/api/v1/planning/capacity-estimates", body, format="json").json()
    assert res["required_minutes"] == 1870
    assert res["gap_minutes"] == 430 and res["status"] == "CAPACITY_GAP"
    assert world.api("hotel_a").post("/api/v1/planning/capacity-estimates", body, format="json").status_code == 403
