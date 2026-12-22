import datetime as dt
import hashlib
import hmac
import json
import threading
import time
from decimal import Decimal

import pytest
from django.db import connection
from django.utils import timezone

from apps.finance.models import BillingAllocation, Invoice, TaxRule
from apps.finance.providers import SandboxProvider

YESTERDAY = timezone.localdate() - dt.timedelta(days=1)


@pytest.fixture
def rules(world):
    SandboxProvider.issued, SandboxProvider.timeout_next = {}, False
    for code, purpose in (("IVA22", "service"), ("PEN", "penalty"), ("MIN", "minimum")):
        TaxRule.objects.create(organization=world.org, code=code, purpose=purpose, description=code, rate=22,
                               validated_at=timezone.now())


def batch(flow, status=201, **kw):
    return flow.post(flow.fin, "billing-batches", {"contract": str(flow.w.cv_a.contract_id), "period_start": str(YESTERDAY),
                                                   "period_end": str(YESTERDAY), **kw}, status)


def act(flow, inv, action, expect=200, **body):
    return flow.post(flow.fin, f"invoices/{inv['id']}/{action}", {"version": inv["version"], **body}, expect)


def issued(flow):
    return act(flow, act(flow, batch(flow), "approve"), "submit")


def test_only_accepted_quantities_are_billed_once(flow, rules):
    flow.billable(accepted=Decimal(9), day=YESTERDAY)
    inv = batch(flow)
    assert (inv["net"], inv["tax"], inv["total"]) == ("166.50", "36.63", "203.13")  # 9 × 18.50 + 22%
    assert batch(flow, 409)["code"] == "ALREADY_BILLED"
    # A discarded draft frees the work again.
    act(flow, inv, "discard", reason="errore")
    inv = act(flow, batch(flow), "approve")
    flow.order.refresh_from_db()
    assert flow.order.status == "invoiced" and inv["fiscal_number"] == ""
    assert batch(flow, 409)["code"] == "ALREADY_BILLED"


def test_vat_must_be_validated(flow, rules):
    TaxRule.objects.filter(code="IVA22").update(validated_at=None)
    flow.billable(day=YESTERDAY)
    assert batch(flow, 422)["code"] == "TAX_RULE_NOT_VALIDATED"
    assert not Invoice.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_concurrent_batches_bill_once(flow, rules):
    if connection.vendor != "postgresql":
        pytest.skip("needs a multi-connection database")
    from apps.finance import billing

    flow.billable(day=YESTERDAY)
    contract = flow.w.cv_a.contract

    class Finance:
        user, organization, roles = flow.w.users["finance"], flow.w.org, frozenset({"finance"})

    barrier, results = threading.Barrier(2), []

    def run():
        try:
            barrier.wait()
            billing.create_batch(Finance, contract=contract, period_start=YESTERDAY, period_end=YESTERDAY)
            results.append("ok")
        except Exception as exc:  # noqa: BLE001
            results.append(getattr(exc, "code", repr(exc)))
        finally:
            connection.close()

    threads = [threading.Thread(target=run) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(results) == ["ALREADY_BILLED", "ok"]
    assert BillingAllocation.objects.count() == 1


def test_provider_timeout_is_reconciled_without_duplicates(flow, rules):
    flow.billable(day=YESTERDAY)
    inv = act(flow, batch(flow), "approve")
    SandboxProvider.timeout_next = True
    inv = act(flow, inv, "submit")
    assert inv["status"] == "reconciling" and inv["fiscal_number"] == ""
    act(flow, inv, "submit", 409)  # no blind retry
    inv = act(flow, inv, "reconcile")
    assert inv["status"] == "accepted_by_provider" and inv["fiscal_number"].startswith("SANDBOX/")
    assert len(SandboxProvider.issued) == 1


def test_manual_provider_records_the_fiscal_number(flow, rules, settings):
    settings.INVOICING_PROVIDER = "manual"
    flow.billable(day=YESTERDAY)
    inv = issued(flow)
    assert inv["status"] == "submitted"
    act(flow, inv, "outcome", 400, status="accepted")  # the number is required, never invented
    inv = act(flow, inv, "outcome", status="accepted", fiscal_number="12/2026")
    assert inv["status"] == "accepted_by_provider" and inv["fiscal_number"] == "12/2026"


def test_partial_credit_note_and_payments(flow, rules, world):
    flow.billable(day=YESTERDAY)
    inv = issued(flow)  # 185.00 + 40.70 = 225.70
    line = inv["lines"][0]["id"]
    note = act(flow, inv, "credit-notes", 201, reason="sconto", lines=[{"line_id": line, "quantity": "2"}])
    assert note["total"] == "45.14"
    act(flow, inv, "credit-notes", 400, reason="troppo", lines=[{"line_id": line, "quantity": "9"}])
    act(flow, inv, "credit-notes", 400, reason="x", release_for_rebilling=True, lines=[{"line_id": line, "quantity": "8"}])

    rows = {"movements": [{"bank_ref": "BNK1", "amount": "200.00", "date": str(YESTERDAY)}]}
    assert flow.post(flow.fin, "payments/import", rows, 201) == {"created": 1, "duplicates": 0}
    assert flow.post(flow.fin, "payments/import", rows, 201) == {"created": 0, "duplicates": 1}
    [p] = flow.fin.get("/api/v1/payments").json()["results"]

    note = act(flow, act(flow, note, "approve"), "submit")
    assert note["status"] == "accepted_by_provider"
    get = lambda: flow.fin.get(f"/api/v1/invoices/{inv['id']}").json()  # noqa: E731
    assert (get()["balance"], get()["payment_status"]) == ("180.56", "paid_partial")
    pay = f"payments/{p['id']}/allocate"
    flow.post(flow.fin, pay, {"invoice": inv["id"], "amount": "190.00"}, 400)
    flow.post(flow.fin, pay, {"invoice": inv["id"], "amount": "180.56"}, 201)
    assert (get()["balance"], get()["payment_status"]) == ("0.00", "paid")
    assert batch(flow, 409)["code"] == "ALREADY_BILLED"  # a credit note does not free the work by itself
    # The hotel sees its own issued documents only.
    assert len(flow.hotel.get("/api/v1/invoices").json()["results"]) == 2
    assert world.api("hotel_b").get("/api/v1/invoices").json()["results"] == []


def test_full_credit_can_release_for_rebilling(flow, rules):
    flow.billable(day=YESTERDAY)
    inv = issued(flow)
    lines = [{"line_id": inv["lines"][0]["id"], "quantity": "10"}]
    note = act(flow, inv, "credit-notes", 201, reason="intestazione errata", lines=lines, release_for_rebilling=True)
    assert note["total"] == inv["total"]
    act(flow, act(flow, note, "approve"), "submit")
    assert batch(flow)["total"] == inv["total"]


def test_monthly_minimum_is_a_differential_line(flow, rules, world):
    end = timezone.localdate().replace(day=1) - dt.timedelta(days=1)
    month = {"period_start": str(end.replace(day=1)), "period_end": str(end)}
    type(world.cv_a).objects.filter(pk=world.cv_a.pk).update(minimum_charge=Decimal("1000"), valid_from=end.replace(day=1))
    flow.billable(day=end)
    inv = batch(flow, include_minimum=True, **month)
    assert [(l["kind"], l["net"]) for l in inv["lines"]] == [("service", "185.00"), ("minimum", "815.00")]
    assert batch(flow, 409, include_minimum=True, **month)["code"] == "ALREADY_BILLED"


def test_webhook_signature_and_deduplication(flow, rules, settings, client):
    settings.INVOICING_PROVIDER, settings.INVOICING_WEBHOOK_SECRET = "manual", "wh-secret"
    flow.billable(day=YESTERDAY)
    inv = Invoice.objects.get(pk=issued(flow)["id"])
    body = json.dumps({"event_id": "e1", "submission_key": str(inv.submission_key), "status": "accepted",
                       "external_id": "X1", "fiscal_number": "7/2026"})

    def send(secret="wh-secret", stamp=None):
        stamp = str(stamp or int(time.time()))
        sig = hmac.new(secret.encode(), f"{stamp}.{body}".encode(), hashlib.sha256).hexdigest()
        return client.post("/api/v1/integrations/invoicing/webhook", body, content_type="application/json",
                           HTTP_X_SIGNATURE=sig, HTTP_X_TIMESTAMP=stamp)

    assert send("wrong").status_code == 403
    assert send(stamp=int(time.time()) - 1000).status_code == 403
    assert send().json() == {"status": "ok"}
    assert send().json() == {"status": "duplicate"}
    inv.refresh_from_db()
    assert inv.fiscal_number == "7/2026"


def test_reports(flow, rules):
    flow.billable(day=YESTERDAY)
    [ts] = flow.coord.get("/api/v1/timesheets").json()["results"]
    flow.post(flow.coord, f"timesheets/{ts['id']}/approve", {"version": ts["version"], "approved_minutes": 240, "reason": "ok"})
    flow.post(flow.fin, "costs", {"type": "material", "site": str(flow.w.site_a.pk), "service_date": str(YESTERDAY),
                                  "quantity": "10", "rate_snapshot": "0.50"}, 201)
    period = f"date_from={YESTERDAY}&date_to={YESTERDAY}"
    fixed = {"period_start": str(YESTERDAY), "period_end": str(YESTERDAY), "amount": "30.00", "driver": "revenue"}
    flow.post(flow.fin, "costs/allocate-fixed", fixed, 201)
    assert flow.post(flow.fin, "costs/allocate-fixed", fixed, 409)["code"] == "ALREADY_ALLOCATED"
    row = next(r for r in flow.fin.get(f"/api/v1/reports/site-profitability?{period}").json()["sites"] if r["site"] == "Aurora Roma")
    assert row["revenue_accrued"] == "185.00" and row["revenue_invoiced"] == "0.00"
    assert row["direct_costs_total"] == "85.00"  # 4h × 20 + 5
    assert (row["direct_margin"], row["operating_margin"]) == ("100.00", "70.00")
    assert row["productivity_pct"] == "166.67"  # 400 standard / 240 approved minutes

    issued(flow)
    cash = flow.fin.get("/api/v1/reports/cash-forecast?opening_cash=1000").json()
    assert len(cash["weeks"]) == 13
    kinds = {k for w in cash["weeks"] for k in w["detail"]}
    assert {"receivables", "payroll_estimate", "contributions_estimate", "vat_estimate"} <= kinds
    total = sum(Decimal(w["inflow"]) + Decimal(w["outflow"]) for w in cash["weeks"])
    assert Decimal(cash["weeks"][-1]["closing_cash"]) == 1000 + total
    assert flow.fin.get("/api/v1/reports/aging").json()["buckets"]["not_due"] == "225.70"
    for api in (flow.hotel, flow.coord):
        assert api.get("/api/v1/reports/cash-forecast").status_code == 403
