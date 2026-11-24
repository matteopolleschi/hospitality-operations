import datetime as dt
from decimal import Decimal

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

from apps.contracts.models import ContractVersion, RateCardLine
from apps.contracts.services import resolve_rate
from apps.core.errors import DomainError
from apps.core.models import Document

TODAY = timezone.localdate


def new_contract(world, api, **version):
    from apps.crm.models import Site

    site = Site.objects.create(organization=world.org, client=world.client_a, name="Aurora Venezia")
    res = api.post("/api/v1/contracts", {"site": str(site.pk), "initial_version": version}, format="json")
    assert res.status_code == 201, res.json()
    return site, res.json()["versions"][0]


def test_activation_requires_prerequisites(world):
    api = world.api("admin")
    _, v = new_contract(world, api)
    vid = v["id"]
    res = api.post(f"/api/v1/contract-versions/{vid}/activate", {"version": v["version"]}, format="json")
    assert res.status_code == 422
    body = res.json()
    assert body["code"] == "CONTRACT_PREREQUISITES_MISSING"
    assert set(body["fields"]) >= {"status", "valid_from", "owner", "rate_lines", "attachments"}


def test_full_activation_flow_and_immutability(world):
    api = world.api("admin")
    start = TODAY() + dt.timedelta(days=1)
    _, v = new_contract(world, api, valid_from=start.isoformat(), owner=world.users["admin"].pk)
    vid = v["id"]
    res = api.post(f"/api/v1/contract-versions/{vid}/rate-lines",
                   {"service": str(world.checkout.pk), "amount": "19.00", "vat_rule": "IVA22"}, format="json")
    assert res.status_code == 201, res.json()
    upload = SimpleUploadedFile("sla.pdf", b"%PDF-1.4 sla", content_type="application/pdf")
    doc = api.post("/api/v1/documents", {"file": upload, "classification": "confidential"}, format="multipart").json()
    assert api.post(f"/api/v1/contract-versions/{vid}/attachments", {"document": doc["id"], "kind": "sla"},
                    format="json").status_code == 201
    current = api.get(f"/api/v1/contract-versions/{vid}").json()
    approved = api.post(f"/api/v1/contract-versions/{vid}/approve", {"version": current["version"]}, format="json").json()
    assert approved["status"] == "approved"
    active = api.post(f"/api/v1/contract-versions/{vid}/activate", {"version": approved["version"]}, format="json")
    assert active.status_code == 200, active.json()
    assert active.json()["status"] == "active"

    # Immutable after activation: edits and new rates require an amendment.
    res = api.patch(f"/api/v1/contract-versions/{vid}", {"minimum_charge": "100", "version": active.json()["version"]},
                    format="json")
    assert res.json()["code"] == "CONTRACT_IMMUTABLE"
    res = api.post(f"/api/v1/contract-versions/{vid}/rate-lines",
                   {"service": str(world.stayover.pk), "amount": "9.00"}, format="json")
    assert res.json()["code"] == "CONTRACT_IMMUTABLE"


def test_rate_overlap_rejected(world):
    api = world.api("admin")
    _, v = new_contract(world, api, valid_from="2027-01-01")
    url = f"/api/v1/contract-versions/{v['id']}/rate-lines"
    base = {"service": str(world.checkout.pk), "amount": "18.00"}
    assert api.post(url, {**base, "valid_to": "2027-06-30"}, format="json").status_code == 201
    res = api.post(url, {**base, "valid_from": "2027-06-01"}, format="json")
    assert res.status_code == 409 and res.json()["code"] == "RATE_OVERLAP"
    assert api.post(url, {**base, "valid_from": "2027-07-01", "amount": "19.00"}, format="json").status_code == 201
    # Same period but a different variant is allowed.
    assert api.post(url, {**base, "variant": "SUITE", "amount": "30.00"}, format="json").status_code == 201


def test_rate_resolved_at_service_date(world):
    cv = world.cv_a
    cv.rate_lines.filter(service=world.checkout).delete()
    mid = TODAY() + dt.timedelta(days=10)
    RateCardLine.objects.create(organization=world.org, contract_version=cv, service=world.checkout,
                                valid_to=mid - dt.timedelta(days=1), amount=Decimal("18.00"))
    RateCardLine.objects.create(organization=world.org, contract_version=cv, service=world.checkout,
                                valid_from=mid, amount=Decimal("20.00"))
    RateCardLine.objects.create(organization=world.org, contract_version=cv, service=world.checkout, variant="SUITE",
                                amount=Decimal("35.00"))
    assert resolve_rate(world.org, world.site_a, world.checkout, "", TODAY())[1].amount == Decimal("18.00")
    assert resolve_rate(world.org, world.site_a, world.checkout, "STANDARD", mid)[1].amount == Decimal("20.00")
    assert resolve_rate(world.org, world.site_a, world.checkout, "SUITE", mid)[1].amount == Decimal("35.00")
    with pytest.raises(DomainError) as exc:
        resolve_rate(world.org, world.site_a, world.checkout, "", cv.valid_from - dt.timedelta(days=1))
    assert exc.value.code == "CONTRACT_INACTIVE"


def test_suspended_contract_blocks_orders(world):
    api = world.api("admin")
    cv = world.cv_a
    res = api.post(f"/api/v1/contract-versions/{cv.pk}/suspend", {"version": cv.version, "reason": "insoluti"},
                   format="json")
    assert res.json()["status"] == "suspended"
    with pytest.raises(DomainError) as exc:
        resolve_rate(world.org, world.site_a, world.checkout, "", TODAY())
    assert exc.value.code == "CONTRACT_INACTIVE"


def test_amendment_closes_previous_version(world):
    api = world.api("admin")
    cv = world.cv_a
    res = api.post(f"/api/v1/contracts/{cv.contract_id}/amendments", {}, format="json")
    assert res.status_code == 201, res.json()
    new = res.json()
    assert new["number"] == 2 and new["status"] == "draft" and len(new["rate_lines"]) == 2
    start = TODAY() + dt.timedelta(days=15)
    new = api.patch(f"/api/v1/contract-versions/{new['id']}", {"valid_from": start.isoformat(), "version": new["version"]},
                    format="json").json()
    new = api.post(f"/api/v1/contract-versions/{new['id']}/approve", {"version": new["version"]}, format="json").json()
    res = api.post(f"/api/v1/contract-versions/{new['id']}/activate", {"version": new["version"]}, format="json")
    assert res.status_code == 200, res.json()
    cv.refresh_from_db()
    assert cv.valid_to == start - dt.timedelta(days=1)
    v2 = ContractVersion.objects.get(pk=new["id"])
    assert resolve_rate(world.org, world.site_a, world.checkout, "", start)[0] == v2
    assert resolve_rate(world.org, world.site_a, world.checkout, "", TODAY())[0] == cv


def test_second_contract_for_same_site_cannot_overlap(world):
    from apps.contracts import services

    class A:
        user = world.users["admin"]
        organization = world.org
        roles = frozenset({"admin"})

    contract = services.create_contract(A, client=world.client_a, site=world.site_a, valid_from=TODAY(),
                                        owner=world.users["admin"])
    v = contract.versions.get()
    RateCardLine.objects.create(organization=world.org, contract_version=v, service=world.checkout, amount=1)
    doc = Document.objects.create(organization=world.org, storage_key="k/x", filename="sla.pdf")
    services.attach_document(A, v, doc, "sla")
    v.refresh_from_db()
    v = services.approve_version(A, v, expected_version=v.version)
    with pytest.raises(DomainError) as exc:
        services.activate_version(A, v, expected_version=v.version)
    assert exc.value.code == "CONTRACT_OVERLAP"


def test_hotel_sees_only_price_list_of_own_contract(world):
    res = world.api("hotel_a").get("/api/v1/contracts")
    [contract] = res.json()["results"]
    [version] = contract["versions"]
    assert "owner" not in version and "signature_ref" not in version
    assert {r["service_code"] for r in version["rate_lines"]} == {"ROOM_CHECKOUT", "ROOM_STAYOVER"}
    assert world.api("hotel_a").get(f"/api/v1/contract-versions/{version['id']}").status_code == 403
