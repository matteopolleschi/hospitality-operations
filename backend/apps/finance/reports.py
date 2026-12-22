"""REP-01 profitability, REP-02 13-week cash forecast, receivables aging."""

import datetime as dt
from collections import defaultdict
from decimal import Decimal

from django.db.models import Count, Q, Sum
from django.utils import timezone

from apps.attendance.models import Timesheet
from apps.crm.models import Site
from apps.orders.models import OrderLine, ServiceOrder
from apps.planning.models import Assignment
from apps.quality.models import Dispute, Inspection

from .billing import balance
from .costing import hourly_cost, q2
from .models import BillingAllocation, CashItem, CostEntry, Invoice, InvoiceLine

Z = Decimal(0)


def _pct(part, whole):
    return str(q2(Decimal(part) / Decimal(whole) * 100)) if whole else None


def _issued(org):
    return Invoice.objects.filter(organization=org, status__in=Invoice.ISSUED)


def site_profitability(org, *, start, end, site=None, credit_loss_pct=Z) -> dict:
    sites = Site.objects.filter(organization=org).select_related("client").order_by("name")
    if site:
        sites = sites.filter(pk=site.pk)
    period = (start, end)
    rows = []
    for s in sites:
        lines = OrderLine.objects.filter(order__site=s, order__service_date__range=period, accepted_qty__isnull=False)
        accrued = sum((q2(l.accepted_qty * (l.unit_price or 0)) for l in lines), Z)
        standard = sum((l.accepted_qty * (l.standard_minutes or 0) for l in lines), Z)
        billed = InvoiceLine.objects.filter(order_line__order__site=s, order_line__order__service_date__range=period,
                                            invoice__status__in=Invoice.ISSUED)
        sums = billed.aggregate(i=Sum("net", filter=Q(invoice__kind="invoice")), c=Sum("net", filter=Q(invoice__kind="credit_note")))
        invoiced = q2(sums["i"] or 0) - q2(sums["c"] or 0)
        costs = {r["type"]: q2(r["a"]) for r in CostEntry.objects.filter(site=s, service_date__range=period)
                 .values("type").order_by("type").annotate(a=Sum("amount"))}
        fixed = costs.pop("fixed", Z)
        direct = sum(costs.values(), Z)
        sheets = Timesheet.objects.filter(assignment__shift__site=s, service_date__range=period, status="approved")
        approved = sheets.aggregate(m=Sum("approved_minutes"))["m"] or 0
        planned = sum((a.ends_at - a.starts_at).total_seconds() / 60 for a in Assignment.objects.filter(
            shift__site=s, shift__service_date__range=period, status__in=Assignment.OCCUPYING))
        checks = Inspection.objects.filter(work_unit__order_line__order__site=s,
                                           work_unit__order_line__order__service_date__range=period).aggregate(
            n=Count("id"), ok=Count("id", filter=Q(outcome="pass")))
        loss = q2(accrued * credit_loss_pct / 100)
        margin = accrued - direct
        rows.append({
            "site_id": str(s.pk), "site": s.name, "client": s.client.legal_name,
            "revenue_accrued": str(accrued), "revenue_invoiced": str(invoiced),
            "direct_costs": {k: str(v) for k, v in costs.items()}, "direct_costs_total": str(direct),
            "direct_margin": str(margin), "direct_margin_pct": _pct(margin, accrued),
            "fixed_costs": str(fixed), "estimated_credit_losses": str(loss),
            "operating_margin": str(margin - fixed - loss),
            "minutes": {"standard": str(standard), "planned": int(planned), "approved": approved},
            "productivity_pct": _pct(standard, approved), "utilization_pct": _pct(approved, int(planned)),
            "quality_pass_pct": _pct(checks["ok"], checks["n"]),
            "disputes": Dispute.objects.filter(order__site=s, order__service_date__range=period).count(),
            "timesheets_without_cost": sheets.annotate(n=Count("costs")).filter(n=0, approved_minutes__gt=0).count(),
        })
    keys = ("revenue_accrued", "revenue_invoiced", "direct_costs_total", "direct_margin", "fixed_costs", "operating_margin")
    return {"from": start.isoformat(), "to": end.isoformat(), "currency": "EUR", "sites": rows,
            "totals": {k: str(sum((Decimal(r[k]) for r in rows), Z)) for k in keys},
            "notes": ["Ricavi maturati = quantità accettate × tariffa; distinti da fatturato e incassato.",
                      f"Perdite su crediti stimate: {credit_loss_pct}% dei ricavi maturati."]}


def aging(org, today=None) -> dict:
    today = today or timezone.localdate()
    names = ("not_due", "1_30", "31_60", "61_90", "over_90")
    buckets, clients, rows = dict.fromkeys(names, Z), defaultdict(Decimal), []
    for inv in _issued(org).filter(kind="invoice").exclude(payment_status="paid").select_related("client").order_by("due_date"):
        left, late = balance(inv), (today - inv.due_date).days
        if left <= 0:
            continue
        bucket = names[0 if late <= 0 else 1 if late <= 30 else 2 if late <= 60 else 3 if late <= 90 else 4]
        buckets[bucket] += left
        clients[inv.client] += left
        rows.append({"invoice_id": str(inv.pk), "fiscal_number": inv.fiscal_number, "client": inv.client.legal_name,
                     "due_date": inv.due_date.isoformat(), "days_late": max(late, 0), "balance": str(left), "bucket": bucket})
    return {"as_of": today.isoformat(), "buckets": {k: str(v) for k, v in buckets.items()},
            "total": str(sum(buckets.values(), Z)), "invoices": rows,
            "clients": [{"client": c.legal_name, "balance": str(v), "credit_limit": str(c.credit_limit) if c.credit_limit else None,
                         "over_limit": bool(c.credit_limit and v > c.credit_limit)}
                        for c, v in sorted(clients.items(), key=lambda kv: -kv[1])]}


def _next_month(day: dt.date, on_day: int) -> dt.date:
    first = (day.replace(day=1) + dt.timedelta(days=32)).replace(day=1)
    return first.replace(day=on_day)


def cash_forecast(org, *, opening_cash=Z, payroll_day=10, contributions_pct=Decimal(30), vat_day=16, today=None) -> dict:
    """Invoices at their due date, payroll and contributions estimated from the
    hourly cost of recent and planned shifts, VAT separately, plus known items."""
    today = today or timezone.localdate()
    monday = today - dt.timedelta(days=today.weekday())
    horizon = monday + dt.timedelta(weeks=13)
    flows = []  # (date, kind, amount)
    for inv in _issued(org).filter(kind="invoice").exclude(payment_status="paid"):
        left = balance(inv)
        if left > 0:
            overdue = inv.due_date < today
            flows.append((max(inv.due_date, today), "receivables_overdue" if overdue else "receivables", left))
    # Accepted but not invoiced: assumed invoiced at month end, then the contract terms. Net of VAT.
    live = BillingAllocation.objects.filter(organization=org, status="issued", invoice_line__order_line__isnull=False,
                                            invoice_line__invoice__status__in=Invoice.ISSUED).values("invoice_line__order_line")
    pending = OrderLine.objects.filter(organization=org, accepted_qty__gt=0, order__status__in=[
        ServiceOrder.Status.BILLABLE, ServiceOrder.Status.INVOICED]).exclude(pk__in=live).select_related("order__contract_version")
    for l in pending:
        due = _next_month(l.order.service_date, 1) + dt.timedelta(days=l.order.contract_version.payment_terms_days)
        flows.append((max(due, today), "accrued_not_invoiced", q2(l.accepted_qty * l.unit_price)))

    since = (today.replace(day=1) - dt.timedelta(days=1)).replace(day=1)
    labour: dict = defaultdict(Decimal)
    uncosted = 0
    for a in Assignment.objects.filter(organization=org, status__in=Assignment.OCCUPYING, shift__service_date__gte=since,
                                       shift__service_date__lt=horizon).select_related("worker", "shift", "timesheet"):
        rate = hourly_cost(a.worker, a.shift.service_date)
        if rate is None:
            uncosted += 1
            continue
        ts = getattr(a, "timesheet", None)
        minutes = ts.approved_minutes if ts and ts.approved_minutes is not None else (a.ends_at - a.starts_at).total_seconds() / 60
        labour[a.shift.service_date.replace(day=1)] += rate * Decimal(minutes) / 60
    for month, cost in labour.items():
        contributions = q2(cost * contributions_pct / 100)
        flows.append((_next_month(month, payroll_day), "payroll_estimate", -(q2(cost) - contributions)))
        flows.append((_next_month(month, vat_day), "contributions_estimate", -contributions))
    vat: dict = defaultdict(Decimal)
    for inv in _issued(org).filter(issue_date__gte=since):
        vat[inv.issue_date.replace(day=1)] += inv.tax if inv.kind == "invoice" else -inv.tax
    for month, amount in vat.items():
        if amount:
            flows.append((_next_month(month, vat_day), "vat_estimate", -amount))
    for item in CashItem.objects.filter(organization=org, due_date__gte=today, due_date__lt=horizon):
        flows.append((item.due_date, item.kind, item.amount))

    weeks, running = [], opening_cash
    for i in range(13):
        start = monday + dt.timedelta(weeks=i)
        by_kind: dict = defaultdict(Decimal)
        for day, kind, amount in flows:
            if day >= today and start <= day < start + dt.timedelta(weeks=1):
                by_kind[kind] += amount
        inflow = sum((v for v in by_kind.values() if v > 0), Z)
        outflow = sum((v for v in by_kind.values() if v < 0), Z)
        running += inflow + outflow
        weeks.append({"week_start": start.isoformat(), "inflow": str(inflow), "outflow": str(outflow),
                      "closing_cash": str(running), "detail": {k: str(v) for k, v in by_kind.items()}})
    return {"as_of": today.isoformat(), "currency": "EUR", "opening_cash": str(opening_cash), "weeks": weeks,
            "assumptions": {"payroll_day": payroll_day, "contributions_pct": str(contributions_pct), "vat_day": vat_day,
                            "shifts_without_cost": uncosted,
                            "notes": ["Crediti scaduti ipotizzati nella settimana corrente.",
                                      "IVA a debito al lordo dell'IVA a credito sugli acquisti.",
                                      "Stime da validare con il consulente: non sostituiscono F24 e cedolini."]}}


def dashboard(org) -> dict:
    """Counters for the operations console, without prices or costs."""
    today = timezone.localdate()
    S, A = ServiceOrder.Status, Assignment.Status
    orders = ServiceOrder.objects.filter(organization=org)
    from apps.planning.models import ReplacementTask, Shift

    week = (today, today + dt.timedelta(days=7))
    shifts = Shift.objects.filter(organization=org, status="planned", service_date__range=week)
    return {
        "orders_to_accept": orders.filter(status=S.SUBMITTED).count(),
        "orders_to_plan": orders.filter(status=S.ACCEPTED, service_date__gte=today).count(),
        "orders_in_review": orders.filter(status__in=[S.QUALITY_REVIEW, S.DISPUTED]).count(),
        "uncovered_shifts": shifts.exclude(assignments__status__in=Assignment.OCCUPYING).count(),
        "offers_waiting": Assignment.objects.filter(organization=org, status=A.OFFERED, starts_at__gte=timezone.now()).count(),
        "replacements_open": ReplacementTask.objects.filter(organization=org, status__in=["open", "proposed"]).count(),
        "timesheets_to_approve": Timesheet.objects.filter(organization=org, status="submitted").count(),
        "disputes_open": Dispute.objects.filter(organization=org, status="open").count(),
    }


