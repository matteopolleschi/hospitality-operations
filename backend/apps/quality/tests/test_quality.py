from django.core.files.uploadedfile import SimpleUploadedFile

from apps.quality.models import ChecklistRun, WorkUnit

ITEMS = [{"key": "bed", "label": "Letto"}, {"key": "bath", "label": "Bagno"}]


def units(flow):
    return {u["room_ref"]: u for u in flow.me.get("/api/v1/work-units").json()["results"]}


def test_checklist_rework_and_delivery(flow, world):
    flow.planned(qty=2)
    flow.post(flow.coord, "checklists", {"code": "CHK", "name": "Checkout", "service": str(world.checkout.pk), "items": ITEMS}, 201)
    flow.post(flow.coord, "work-units", {"order_line": str(flow.line.pk), "room_refs": ["101", "102"]}, 201)
    assert flow.post(flow.coord, "work-units", {"order_line": str(flow.line.pk), "room_refs": ["103"]}, 400)
    assert units(flow) == {}  # nothing before check-in
    flow.event("check_in")
    u = units(flow)["101"]
    assert [i["key"] for i in u["checklist"]] == ["bed", "bath"]
    path = f"work-units/{u['id']}"
    assert flow.post(flow.me, f"{path}/complete", {"version": u["version"], "responses": {"bed": True}}, 400)["fields"] == {"responses": ["Bagno"]}
    done = {"bed": True, "bath": True}
    u = flow.post(flow.me, f"{path}/complete", {"version": u["version"], "responses": done})
    # A new checklist version does not change what was executed.
    flow.post(flow.coord, "checklists", {"code": "CHK", "name": "v2", "service": str(world.checkout.pk), "items": ITEMS[:1]}, 201)
    assert ChecklistRun.objects.get().template.number == 1 and len(ChecklistRun.objects.get().items_snapshot) == 2

    lead = world.api("team_lead")
    u = flow.post(lead, f"{path}/inspections", {"version": u["version"], "outcome": "fail", "severity": "medium", "notes": "polvere"})
    assert u["status"] == "rework"
    flow.order.refresh_from_db()
    flow.post(flow.coord, f"deliveries/{flow.order.pk}/declare", {"version": flow.order.version}, 409)
    u = flow.post(flow.me, f"{path}/complete", {"version": u["version"], "responses": {"bed": True}})
    flow.post(lead, f"{path}/inspections", {"version": u["version"], "outcome": "pass"})
    # Room 102 was never completed, so only one unit is delivered.
    body = flow.post(flow.coord, f"deliveries/{flow.order.pk}/declare", {"version": flow.order.version})
    assert body["status"] == "quality_review" and body["lines"][0]["delivered_qty"] == "1.00"


def test_pms_import_refuses_guest_data(flow):
    flow.planned(qty=3)

    def send(text):
        return flow.coord.post("/api/v1/work-units/import", {
            "order": str(flow.order.pk), "file": SimpleUploadedFile("pms.csv", text.encode(), "text/csv")}, format="multipart")

    assert send("room_ref,service_code,guest_name\n101,ROOM_CHECKOUT,Rossi\n").status_code == 400
    assert send("room_ref,service_code\nMario Rossi,ROOM_CHECKOUT\n").status_code == 400
    assert not WorkUnit.objects.exists()
    assert send("room_ref,service_code\n101,ROOM_CHECKOUT\n102,ROOM_CHECKOUT\n").json() == {"created": 2}


def test_acceptance_is_reconciled(flow, world):
    flow.delivered(qty=10)
    path = f"order-lines/{flow.line.pk}/acceptances"
    assert flow.post(flow.hotel, path, {"accepted_qty": "11"}, 422)["code"] == "ACCEPTANCE_EXCEEDS_DELIVERY"
    flow.post(flow.hotel, path, {"accepted_qty": "9"}, 400)  # does not add up
    assert flow.post(flow.hotel, path, {"accepted_qty": "9", "rejected_qty": "1"}, 400)["code"] == "REASON_REQUIRED"
    assert world.api("hotel_b").post(f"/api/v1/{path}", {"accepted_qty": "10"}, format="json").status_code == 404
    flow.post(flow.hotel, path, {"accepted_qty": "9", "rejected_qty": "1", "note": "camera 5"}, 201)
    flow.order.refresh_from_db()
    assert flow.order.status == "billable"
    flow.post(flow.hotel, path, {"accepted_qty": "10"}, 409)


def test_dispute_blocks_until_resolved(flow):
    flow.delivered()
    d = flow.post(flow.hotel, "disputes", {"order": str(flow.order.pk), "order_line": str(flow.line.pk), "description": "bagni"}, 201)
    flow.order.refresh_from_db()
    assert flow.order.status == "disputed"
    path = f"order-lines/{flow.line.pk}/acceptances"
    flow.post(flow.hotel, path, {"accepted_qty": "10"}, 409)
    assert flow.hotel.post(f"/api/v1/disputes/{d['id']}/resolve", {}, format="json").status_code == 403
    flow.post(flow.coord, f"disputes/{d['id']}/resolve", {"version": d["version"], "status": "resolved", "outcome": "rifatto"})
    flow.post(flow.hotel, path, {"accepted_qty": "10"}, 201)


def test_incident_notes_are_hr_only(flow, world):
    flow.planned()
    i = flow.post(flow.me, "incidents", {"assignment_id": str(flow.assignment.pk), "category": "safety", "description": "scivolata"}, 201)
    assert flow.coord.get(f"/api/v1/incidents/{i['id']}").status_code == 200
    assert flow.coord.get(f"/api/v1/incidents/{i['id']}/restricted-notes").status_code == 403
    assert flow.hotel.get("/api/v1/incidents").status_code == 403
    assert len(flow.post(flow.hr, f"incidents/{i['id']}/restricted-notes", {"text": "riservato"})["results"]) == 1
