import datetime as dt

from django.utils import timezone

from apps.contracts.models import ContractVersion
from apps.crm.models import Quote
from apps.crm.services import expire_due_quotes


def test_lead_qualification_requires_site_and_volume(world):
    api = world.api("sales")
    lead = api.post("/api/v1/leads", {"company_name": "Hotel Nuovo"}, format="json").json()
    res = api.post(f"/api/v1/leads/{lead['id']}/change-stage", {"stage": "qualified", "version": lead["version"]},
                   format="json")
    assert res.status_code == 400 and res.json()["code"] == "LEAD_NOT_QUALIFIABLE"
    assert set(res.json()["fields"]) == {"site", "expected_monthly_volume"}

    lead = api.patch(f"/api/v1/leads/{lead['id']}",
                     {"site": str(world.site_a.pk), "expected_monthly_volume": "900", "version": lead["version"]},
                     format="json").json()
    assert lead["client"] == str(world.client_a.pk)
    res = api.post(f"/api/v1/leads/{lead['id']}/change-stage",
                   {"stage": "qualified", "reason": "visita fatta", "version": lead["version"]}, format="json")
    assert res.status_code == 200, res.json()
    assert [(h["from_stage"], h["to_stage"]) for h in res.json()["stage_history"]] == [("new", "qualified")]


def test_stale_version_is_rejected(world):
    api = world.api("sales")
    lead = api.post("/api/v1/leads", {"company_name": "Hotel X"}, format="json").json()
    api.patch(f"/api/v1/leads/{lead['id']}", {"notes": "a", "version": lead["version"]}, format="json")
    res = api.patch(f"/api/v1/leads/{lead['id']}", {"notes": "b"}, HTTP_IF_MATCH=str(lead["version"]), format="json")
    assert res.status_code == 409 and res.json()["code"] == "VERSION_CONFLICT"
    res = api.patch(f"/api/v1/leads/{lead['id']}", {"notes": "b"}, format="json")
    assert res.status_code == 428 and res.json()["code"] == "VERSION_REQUIRED"


def quote_payload(world, **extra):
    return {
        "site": str(world.site_a.pk),
        "valid_until": (timezone.localdate() + dt.timedelta(days=15)).isoformat(),
        "lines": [{"service": str(world.checkout.pk), "variant": "STANDARD", "expected_qty": "600",
                   "unit_price": "18.00", "estimated_unit_cost": "12.40"}],
        **extra,
    }


def test_quote_lifecycle_freezes_prices_and_creates_draft_contract(world):
    api = world.api("sales")
    q = api.post("/api/v1/quotes", quote_payload(world), format="json").json()
    assert q["status"] == "draft" and q["total_amount"] == "10800.0000"
    q = api.post(f"/api/v1/quotes/{q['id']}/send", {"version": q["version"]}, format="json").json()
    assert q["status"] == "sent" and q["lines"][0]["standard_minutes"] == 40

    res = api.patch(f"/api/v1/quotes/{q['id']}", {"notes": "x", "version": q["version"]}, format="json")
    assert res.json()["code"] == "QUOTE_IMMUTABLE"

    # Hotel accepts from the portal; the contract is created but NOT active.
    res = world.api("hotel_a").post(f"/api/v1/quotes/{q['id']}/accept", {"version": q["version"]}, format="json")
    assert res.status_code == 200, res.json()
    assert res.json()["status"] == "accepted"
    version = ContractVersion.objects.get(contract_id=res.json()["contract_id"])
    assert version.status == "draft"
    assert version.rate_lines.get().amount == 18


def test_quote_revision_creates_new_version(world):
    api = world.api("sales")
    q = api.post("/api/v1/quotes", quote_payload(world), format="json").json()
    q = api.post(f"/api/v1/quotes/{q['id']}/send", {"version": q["version"]}, format="json").json()
    res = api.post(f"/api/v1/quotes/{q['id']}/revise", {"version": q["version"]}, format="json")
    assert res.status_code == 201
    new = res.json()
    assert new["revision"] == 2 and new["status"] == "draft" and new["quote_group"] == q["quote_group"]
    assert Quote.objects.get(pk=q["id"]).status == "superseded"
    assert world.api("hotel_a").get(f"/api/v1/quotes/{new['id']}").status_code == 404  # drafts hidden from hotel


def test_expired_quote_cannot_be_accepted(world):
    api = world.api("sales")
    q = api.post("/api/v1/quotes", quote_payload(world), format="json").json()
    q = api.post(f"/api/v1/quotes/{q['id']}/send", {"version": q["version"]}, format="json").json()
    Quote.objects.filter(pk=q["id"]).update(valid_until=timezone.localdate() - dt.timedelta(days=1))
    res = api.post(f"/api/v1/quotes/{q['id']}/accept", {"version": q["version"]}, format="json")
    assert res.status_code == 409 and res.json()["code"] == "QUOTE_EXPIRED"
    assert Quote.objects.get(pk=q["id"]).status == "expired"


def test_expire_job(world):
    api = world.api("sales")
    q = api.post("/api/v1/quotes", quote_payload(world), format="json").json()
    api.post(f"/api/v1/quotes/{q['id']}/send", {"version": q["version"]}, format="json")
    assert expire_due_quotes(today=timezone.localdate() + dt.timedelta(days=30)) == 1
    assert Quote.objects.get(pk=q["id"]).status == "expired"
