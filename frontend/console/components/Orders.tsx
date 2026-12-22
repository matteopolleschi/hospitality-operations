"use client";

import { useState } from "react";
import { get, post, Row } from "@/lib/api";
import { day, euro, isoDay, label, num } from "@/lib/format";
import { Badge, Field, FormDialog, Table, useList, Values } from "./ui";

const FILTERS = ["submitted", "accepted", "planned", "in_progress", "quality_review", "disputed", "billable", "invoiced", "rejected", "cancelled"];
const active = (o: Row): Row[] => o.lines.filter((l: Row) => l.status === "active");
type Dialog = { title: string; fields: Field[]; danger?: boolean; text?: string; run: (v: Values) => Promise<unknown> };

const lineFields = (n: number, required: boolean): Field[] => [
  { name: `service${n}`, label: `Servizio ${n}`, type: "select", required, source: { path: "services", text: (r) => r.name, value: (r) => r.code } },
  { name: `quantity${n}`, label: `Quantità ${n}`, type: "number", required },
];

export function Orders({ roles }: { roles: string[] }) {
  const [filter, setFilter] = useState("");
  const { rows, error, reload, more } = useList(`orders${filter ? `?status=${filter}` : ""}`);
  const [selected, setSelected] = useState<Row | null>(null);
  const [dialog, setDialog] = useState<Dialog | null>(null);
  const staff = roles.includes("admin") || roles.includes("coordinator");
  const hotel = roles.includes("hotel");

  async function refresh(id?: string) {
    await reload();
    if (id) setSelected(await get(`orders/${id}`));
  }

  function actions(o: Row): Dialog[] {
    const version = { version: o.version };
    const out: Dialog[] = [];
    const reason: Field = { name: "reason", label: "Motivo", type: "textarea" };
    if (staff && o.status === "submitted") {
      out.push({ title: "Accetta", fields: [], run: () => post(`orders/${o.id}/accept`, version) });
      out.push({ title: "Rifiuta", danger: true, fields: [reason], run: (v) => post(`orders/${o.id}/reject`, { ...version, ...v }) });
    }
    if ((staff || hotel) && ["submitted", "accepted", "planned"].includes(o.status)) {
      out.push({
        title: "Varia quantità", text: "Dopo il termine contrattuale serve un motivo, il coordinatore decide e può applicarsi una penale.",
        fields: [...active(o).map((l): Field => ({ name: l.id, label: l.service_code, type: "number", initial: String(l.quantity) })), { ...reason, required: false }],
        run: ({ reason: why, ...q }) => post(`orders/${o.id}/change-requests`, { kind: "modify", reason: why ?? "", changes: Object.entries(q).map(([line_id, quantity]) => ({ line_id, quantity })) }),
      });
      out.push({ title: "Annulla ordine", danger: true, fields: [reason], text: "Dopo il termine contrattuale la richiesta passa al coordinatore.", run: (v) => post(`orders/${o.id}/change-requests`, { kind: "cancel", ...v }) });
    }
    if (staff && o.status === "in_progress")
      out.push({
        title: "Dichiara consegna", text: "Per i servizi gestiti a camera la quantità viene calcolata dalle camere completate: lascia vuoto.",
        fields: active(o).map((l): Field => ({ name: l.id, label: `${l.service_code} (ordinati ${num(l.quantity)})`, type: "number", required: false })),
        run: (q) => post(`deliveries/${o.id}/declare`, { ...version, delivered: Object.entries(q).map(([line_id, quantity]) => ({ line_id, quantity })) }),
      });
    if ((staff || hotel) && ["quality_review", "disputed"].includes(o.status))
      for (const l of active(o).filter((x) => x.accepted_qty === null))
        out.push({
          title: `Conferma ${l.service_code}`, text: `Consegnati: ${num(l.delivered_qty)}. Accettati e respinti devono coincidere con il consegnato.`,
          fields: [{ name: "accepted_qty", label: "Accettati", type: "number", initial: String(l.delivered_qty) }, { name: "rejected_qty", label: "Respinti", type: "number", initial: "0" }, { name: "note", label: "Nota", required: false, hint: "Obbligatoria se qualcosa è respinto." }],
          run: (v) => post(`order-lines/${l.id}/acceptances`, v),
        });
    if ((staff || hotel) && ["quality_review", "disputed", "billable", "invoiced"].includes(o.status))
      out.push({
        title: "Contesta", danger: true,
        fields: [{ name: "order_line", label: "Servizio", type: "select", required: false, options: active(o).map((l) => [l.id, l.service_code]) }, { name: "severity", label: "Gravità", type: "select", initial: "medium", options: ["low", "medium", "high"].map((s) => [s, label(s)]) }, { name: "description", label: "Cosa non va", type: "textarea", hint: "Senza nomi di ospiti o del personale." }],
        run: (v) => post("disputes", { order: o.id, ...v }),
      });
    if (staff && ["accepted", "planned", "in_progress"].includes(o.status))
      out.push({
        title: "Aggiungi camere",
        fields: [{ name: "order_line", label: "Servizio", type: "select", options: active(o).map((l) => [l.id, l.service_code]) }, { name: "rooms", label: "Camere", type: "textarea", hint: "Codici separati da spazio o virgola, es. 101, 102, 103." }],
        run: (v) => post("work-units", { order_line: v.order_line, room_refs: String(v.rooms).split(/[\s,;]+/).filter(Boolean) }),
      });
    return out;
  }

  const create: Dialog = {
    title: "Nuovo ordine", text: "Indica il risultato richiesto: turni e persone li organizza Daphne.",
    fields: [
      { name: "site_id", label: "Struttura", type: "select", source: { path: "sites", text: (r) => r.name } },
      { name: "service_date", label: "Data", type: "date", initial: isoDay(2) },
      { name: "window_start", label: "Dalle", type: "time", initial: "09:00" }, { name: "window_end", label: "Alle", type: "time", initial: "15:00" },
      ...lineFields(1, true), ...lineFields(2, false),
      { name: "external_reference", label: "Vostro riferimento", required: false }, { name: "notes", label: "Note", type: "textarea", required: false },
    ],
    run: (v) => post("orders", {
      site_id: v.site_id, service_date: v.service_date, external_reference: v.external_reference, notes: v.notes,
      lines: [1, 2].filter((n) => v[`service${n}`]).map((n) => ({ service_code: v[`service${n}`], quantity: v[`quantity${n}`], window_start: v.window_start, window_end: v.window_end })),
    }),
  };

  return (
    <section>
      <div className="head"><h1>Ordini</h1>{(staff || hotel) && <button className="btn" onClick={() => { setSelected(null); setDialog(create); }}>Nuovo ordine</button>}</div>
      <label className="inline">Stato
        <select value={filter} onChange={(e) => setFilter(e.target.value)}><option value="">Tutti</option>{FILTERS.map((s) => <option key={s} value={s}>{label(s)}</option>)}</select>
      </label>
      {error && <p className="alert error" role="alert">{error}</p>}
      <Table rows={rows} columns={[
        { title: "Data", cell: (r) => day(r.service_date) },
        { title: "Riferimento", cell: (r) => r.external_reference || "–" },
        { title: "Servizi", cell: (r) => active(r).map((l) => `${num(l.quantity)} × ${l.service_code}`).join(", ") },
        { title: "Stato", cell: (r) => <Badge value={r.status} /> },
      ]} actions={(r) => <button className="btn small ghost" onClick={() => setSelected(r)}>Apri</button>} />
      {more && <button className="btn ghost" onClick={() => void more()}>Carica altri</button>}

      {selected && (
        <article className="card stack" aria-label="Dettaglio ordine">
          <div className="head"><h2>Ordine del {day(selected.service_date)} <Badge value={selected.status} /></h2><button className="btn small ghost" onClick={() => setSelected(null)}>Chiudi</button></div>
          <Table rows={selected.lines} columns={[
            { title: "Servizio", cell: (l) => l.service_code },
            { title: "Fascia", cell: (l) => `${l.window_start.slice(0, 5)}–${l.window_end.slice(0, 5)}` },
            { title: "Ordinati", cell: (l) => num(l.quantity), numeric: true },
            { title: "Consegnati", cell: (l) => num(l.delivered_qty), numeric: true },
            { title: "Accettati", cell: (l) => num(l.accepted_qty), numeric: true },
            { title: "Tariffa", cell: (l) => euro(l.unit_price), numeric: true },
          ]} />
          {selected.status_reason && <p className="muted">{selected.status_reason}</p>}
          <div className="actions">{actions(selected).map((a) => <button key={a.title} className={a.danger ? "btn ghost danger-text" : "btn"} onClick={() => setDialog(a)}>{a.title}</button>)}</div>
        </article>
      )}
      {dialog && (
        <FormDialog title={dialog.title} fields={dialog.fields} danger={dialog.danger} onClose={() => setDialog(null)}
          onSubmit={async (v) => { await dialog.run(v); await refresh(selected?.id); }}>
          {dialog.text && <p>{dialog.text}</p>}
        </FormDialog>
      )}
    </section>
  );
}
