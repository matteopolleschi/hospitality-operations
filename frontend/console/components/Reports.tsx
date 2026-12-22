"use client";

import { useEffect, useState } from "react";
import { get, message, Row } from "@/lib/api";
import { day, euro, isoDay, num, pct } from "@/lib/format";
import { Table } from "./ui";

function useReport(path: string) {
  const [data, setData] = useState<Row | null>(null);
  const [error, setError] = useState("");
  useEffect(() => { setData(null); setError(""); get(path).then(setData).catch((e) => setError(message(e))); }, [path]);
  return { data, error };
}
const withId = (rows: Row[]) => rows.map((r, i) => ({ ...r, id: String(i) }));

export function Profitability() {
  const [from, setFrom] = useState(`${isoDay().slice(0, 7)}-01`);
  const [to, setTo] = useState(isoDay());
  const { data, error } = useReport(`reports/site-profitability?date_from=${from}&date_to=${to}`);
  return (
    <section>
      <h1>Margini per struttura</h1>
      <div className="actions"><label className="inline">Dal<input type="date" value={from} onChange={(e) => setFrom(e.target.value)} /></label><label className="inline">Al<input type="date" value={to} onChange={(e) => setTo(e.target.value)} /></label></div>
      {error && <p className="alert error">{error}</p>}
      <Table rows={data && withId(data.sites)} columns={[
        { title: "Struttura", cell: (r) => <>{r.site}{r.timesheets_without_cost > 0 && <small className="danger-text"> {r.timesheets_without_cost} presenze senza costo</small>}</> },
        { title: "Ricavi maturati", cell: (r) => euro(r.revenue_accrued), numeric: true }, { title: "Fatturato", cell: (r) => euro(r.revenue_invoiced), numeric: true },
        { title: "Costi diretti", cell: (r) => euro(r.direct_costs_total), numeric: true }, { title: "Margine diretto", cell: (r) => `${euro(r.direct_margin)} (${pct(r.direct_margin_pct)})`, numeric: true },
        { title: "Fissi", cell: (r) => euro(r.fixed_costs), numeric: true }, { title: "Margine operativo", cell: (r) => euro(r.operating_margin), numeric: true },
        { title: "Produttività", cell: (r) => pct(r.productivity_pct), numeric: true }, { title: "Utilizzo", cell: (r) => pct(r.utilization_pct), numeric: true },
        { title: "Qualità", cell: (r) => pct(r.quality_pass_pct), numeric: true }, { title: "Contestazioni", cell: (r) => num(r.disputes), numeric: true }]} />
      {data?.notes.map((n: string) => <p key={n} className="muted">{n}</p>)}
    </section>
  );
}

const FLOWS: Record<string, string> = { receivables: "Incassi", receivables_overdue: "Scaduti", accrued_not_invoiced: "Da fatturare", payroll_estimate: "Stipendi (stima)", contributions_estimate: "Contributi (stima)", vat_estimate: "IVA (stima)", payroll: "Stipendi", contributions: "Contributi", vat: "IVA", supplier: "Fornitori", other: "Altro" };

export function Cash() {
  const [opening, setOpening] = useState("0");
  const { data, error } = useReport(`reports/cash-forecast?opening_cash=${encodeURIComponent(opening || "0")}`);
  const aging = useReport("reports/aging");
  return (
    <section>
      <h1>Previsione di cassa a 13 settimane</h1>
      <label className="inline">Saldo iniziale €<input type="number" step="any" value={opening} onChange={(e) => setOpening(e.target.value)} /></label>
      {error && <p className="alert error">{error}</p>}
      <Table rows={data && withId(data.weeks)} columns={[
        { title: "Settimana dal", cell: (r) => day(r.week_start) }, { title: "Entrate", cell: (r) => euro(r.inflow), numeric: true }, { title: "Uscite", cell: (r) => euro(r.outflow), numeric: true },
        { title: "Saldo finale", cell: (r) => <strong className={Number(r.closing_cash) < 0 ? "danger-text" : ""}>{euro(r.closing_cash)}</strong>, numeric: true },
        { title: "Dettaglio", cell: (r) => Object.entries(r.detail).map(([k, v]) => `${FLOWS[k] ?? k} ${euro(v as string)}`).join(" · ") || "–" }]} />
      {data?.assumptions.notes.map((n: string) => <p key={n} className="muted">{n}</p>)}
      <h2>Crediti aperti {aging.data && <>· {euro(aging.data.total)}</>}</h2>
      <Table rows={aging.data && withId(aging.data.invoices)} empty="Nessun credito aperto." columns={[
        { title: "Fattura", cell: (r) => r.fiscal_number }, { title: "Cliente", cell: (r) => r.client }, { title: "Scadenza", cell: (r) => day(r.due_date) },
        { title: "Giorni di ritardo", cell: (r) => num(r.days_late), numeric: true }, { title: "Saldo", cell: (r) => euro(r.balance), numeric: true }]} />
    </section>
  );
}

const COUNTERS: [string, string, string][] = [
  ["orders_to_accept", "Ordini da accettare", "orders"], ["orders_to_plan", "Ordini da pianificare", "calendar"], ["uncovered_shifts", "Turni scoperti, 7 giorni", "calendar"],
  ["offers_waiting", "Turni in attesa di conferma", "assignments"], ["replacements_open", "Sostituzioni aperte", "replacements"], ["timesheets_to_approve", "Presenze da approvare", "timesheets"],
  ["orders_in_review", "Risultati da confermare", "orders"], ["disputes_open", "Contestazioni aperte", "disputes"],
];

export function Dashboard({ go, visible }: { go: (key: string) => void; visible: (key: string) => boolean }) {
  const { data, error } = useReport("reports/dashboard");
  const notes = useReport("notifications");
  return (
    <section>
      <h1>Oggi</h1>
      {error && <p className="alert error">{error}</p>}
      <div className="counters">{data && COUNTERS.filter(([, , to]) => visible(to)).map(([k, title, to]) => (
        <button key={k} className="card counter" onClick={() => go(to)}><strong>{data[k]}</strong><span>{title}</span></button>))}</div>
      <h2>Notifiche</h2>
      <Table rows={notes.data?.results ?? null} empty="Nessuna notifica." columns={[{ title: "Quando", cell: (r) => new Date(r.created_at).toLocaleString("it-IT", { dateStyle: "short", timeStyle: "short" }) }, { title: "Messaggio", cell: (r) => (r.read_at ? r.title : <strong>{r.title}</strong>) }]} />
    </section>
  );
}
