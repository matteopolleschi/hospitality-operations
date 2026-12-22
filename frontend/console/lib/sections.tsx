import { Column, Badge, Field, Values } from "@/components/ui";
import { get, post, Row } from "./api";
import { day, euro, hours, isoDay, label, num, stamp, time } from "./format";

export type Action = {
  label: string;
  when?: (r: Row) => boolean;
  fields?: Field[] | ((r: Row) => Field[]);
  danger?: boolean;
  /** Shown before confirming. */
  text?: string;
  roles?: string[];
  run: (r: Row, v: Values) => Promise<unknown>;
};

export type Section = {
  key: string;
  title: string;
  group: string;
  roles: string[];
  path: string;
  columns: Column[];
  filters?: { param: string; label: string; options: string[]; initial?: string }[];
  create?: { label: string; roles?: string[]; fields: Field[]; run: (v: Values) => Promise<unknown> };
  actions?: Action[];
  note?: string;
};

const OPS = ["admin", "coordinator"];
const FIN = ["admin", "finance"];
const col = (title: string, cell: Column["cell"], numeric = false): Column => ({ title, cell, numeric });
const status = (field = "status") => col("Stato", (r) => <Badge value={r[field]} />);
const v = (r: Row) => ({ version: r.version });
const iso = (local: string) => new Date(local).toISOString();
const SITE = { path: "sites", text: (r: Row) => r.name };
const SERVICE = { path: "services", text: (r: Row) => `${r.name} (${r.code})` };
const WORKER = { path: "workers", text: (r: Row) => `${r.display_name ?? `${r.first_name} ${r.last_name}`} · ${r.hr_code}` };
const reason: Field = { name: "reason", label: "Motivo", type: "textarea" };
const optionalReason: Field = { ...reason, required: false };
const severity: Field = { name: "severity", label: "Gravità", type: "select", initial: "medium", options: ["low", "medium", "high", "critical"].map((s) => [s, label(s)]) };
const reference: Field = { name: "validation_reference", label: "Riferimento del parere professionale" };
const opts = (...keys: string[]): [string, string][] => keys.map((k) => [k, label(k)]);

export const SECTIONS: Section[] = [
  {
    key: "recurring", title: "Ordini ricorrenti", group: "Operatività", roles: [...OPS, "hotel"], path: "recurring-orders",
    note: "Gli ordini vengono creati fino a 14 giorni prima. Interrompere una ricorrenza non annulla quelli già creati.",
    columns: [
      col("Giorni", (r) => r.weekdays.map((d: number) => ["lun", "mar", "mer", "gio", "ven", "sab", "dom"][d]).join(", ")),
      col("Dal", (r) => day(r.start_date)), col("Al", (r) => day(r.end_date)),
      col("Servizi", (r) => r.lines.map((l: Row) => `${num(l.quantity)} × ${l.service_code}`).join(", ")),
      col("Attivo", (r) => (r.active ? "Sì" : "No")), col("Problemi", (r) => r.last_error || "–"),
    ],
    create: {
      label: "Nuova ricorrenza",
      fields: [
        { name: "site", label: "Struttura", type: "select", source: SITE },
        { name: "service_code", label: "Servizio", type: "select", source: { ...SERVICE, value: (r) => r.code } },
        { name: "quantity", label: "Quantità", type: "number" },
        { name: "window_start", label: "Dalle", type: "time", initial: "09:00" }, { name: "window_end", label: "Alle", type: "time", initial: "15:00" },
        { name: "start_date", label: "Dal giorno", type: "date", initial: isoDay(1) }, { name: "end_date", label: "Fino al", type: "date", required: false },
        ...["Lunedì", "Martedì", "Mercoledì", "Giovedì", "Venerdì", "Sabato", "Domenica"].map((d, i): Field => ({ name: `d${i}`, label: d, type: "checkbox", initial: i < 5 })),
      ],
      run: (f) => post("recurring-orders", {
        site: f.site, start_date: f.start_date, end_date: f.end_date, weekdays: [0, 1, 2, 3, 4, 5, 6].filter((i) => f[`d${i}`]),
        lines: [{ service_code: f.service_code, quantity: f.quantity, window_start: f.window_start, window_end: f.window_end }],
      }),
    },
    actions: [{ label: "Interrompi", danger: true, when: (r) => r.active, text: "Non verranno creati altri ordini.", run: (r) => post(`recurring-orders/${r.id}/stop`, v(r)) }],
  },
  {
    key: "changes", title: "Variazioni", group: "Operatività", roles: [...OPS, "hotel"], path: "change-requests",
    filters: [{ param: "status", label: "Stato", options: ["pending", "approved", "rejected", "applied"] }],
    columns: [col("Richiesta", (r) => stamp(r.created_at)), col("Tipo", (r) => label(r.kind)), col("Motivo", (r) => r.reason || "–"),
      col("Fuori termine", (r) => (r.after_cutoff ? "Sì" : "No")), col("Penale", (r) => euro(r.penalty_amount), true), status()],
    actions: [
      { label: "Approva", roles: OPS, when: (r) => r.status === "pending", fields: [optionalReason], text: "La penale contrattuale viene calcolata ora.", run: (r, f) => post(`change-requests/${r.id}/approve`, { ...v(r), ...f }) },
      { label: "Rifiuta", roles: OPS, danger: true, when: (r) => r.status === "pending", fields: [reason], run: (r, f) => post(`change-requests/${r.id}/reject`, { ...v(r), ...f }) },
    ],
  },
  {
    key: "replacements", title: "Sostituzioni", group: "Operatività", roles: [...OPS, "team_lead"], path: "replacement-tasks",
    filters: [{ param: "status", label: "Stato", options: ["open", "proposed", "resolved"] }],
    columns: [col("Entro", (r) => stamp(r.due_at)), col("Causa", (r) => label(r.reason)), col("Nota", (r) => r.proposal_note || "–"), status()],
    actions: [
      { label: "Proponi", when: (r) => ["open", "proposed"].includes(r.status), fields: [{ name: "worker", label: "Persona", type: "select", source: WORKER }, { name: "note", label: "Nota", required: false }], run: (r, f) => post(`replacement-tasks/${r.id}/propose`, { ...v(r), ...f }) },
      { label: "Sostituisci", roles: OPS, when: (r) => ["open", "proposed"].includes(r.status),
        fields: (r) => [{ name: "worker_id", label: "Persona", type: "select", source: WORKER, initial: r.proposed_worker ?? "" }, reason],
        run: async (r, f) => post(`assignments/${r.assignment}/replace`, { version: (await get(`assignments/${r.assignment}`)).version, ...f }) },
    ],
  },
  {
    key: "timesheets", title: "Presenze", group: "Operatività", roles: [...OPS, "hr"], path: "timesheets",
    filters: [{ param: "status", label: "Stato", options: ["submitted", "open", "approved"], initial: "submitted" }],
    columns: [col("Data", (r) => day(r.service_date)), col("Persona", (r) => r.worker_name), col("Struttura", (r) => r.site_name),
      col("Previsto", (r) => `${time(r.planned_start)}–${time(r.planned_end)}`), col("Effettivo", (r) => `${time(r.started_at)}–${time(r.ended_at)}`),
      col("Ore", (r) => hours(r.approved_minutes ?? r.worked_minutes), true),
      col("Da verificare", (r) => (r.needs_review ? "Sì" : "–")), status()],
    actions: [
      { label: "Approva", roles: OPS, when: (r) => r.status === "submitted",
        fields: (r) => [{ name: "approved_minutes", label: "Minuti approvati", type: "number", initial: String(r.worked_minutes) },
          { ...optionalReason, hint: "Obbligatorio se le ore cambiano o non sono verificate." }],
        run: (r, f) => post(`timesheets/${r.id}/approve`, { ...v(r), ...f }) },
      { label: "Rettifica", roles: OPS, when: (r) => r.status === "approved", text: "Lo storico resta. Se le ore sono già esportate, la differenza va nel prossimo export.",
        fields: (r) => [{ name: "approved_minutes", label: "Minuti corretti", type: "number", initial: String(r.approved_minutes) }, reason],
        run: (r, f) => post(`timesheets/${r.id}/adjust`, { ...v(r), ...f }) },
    ],
  },
  {
    key: "assignments", title: "Assegnazioni", group: "Operatività", roles: [...OPS, "team_lead"], path: "assignments",
    columns: [col("Inizio", (r) => stamp(r.starts_at)), col("Fine", (r) => time(r.ends_at)), col("Persona", (r) => r.worker_name), status()],
    actions: [
      { label: "Inserisci orario", roles: OPS, when: (r) => ["confirmed", "started", "completed"].includes(r.status) && new Date(r.starts_at) < new Date(),
        text: "Per entrate o uscite mancanti. Le ore andranno poi approvate.",
        fields: [{ name: "started_at", label: "Entrata", type: "datetime-local" }, { name: "ended_at", label: "Uscita", type: "datetime-local" }, reason],
        run: (r, f) => post("timesheets/manual", { assignment: r.id, started_at: iso(f.started_at), ended_at: iso(f.ended_at), reason: f.reason }) },
      { label: "Assente", danger: true, when: (r) => r.status === "confirmed" && new Date(r.starts_at) < new Date(), fields: [optionalReason], text: "Verrà aperta una richiesta di sostituzione.", run: (r, f) => post(`assignments/${r.id}/no-show`, { ...v(r), ...f }) },
      { label: "Annulla", roles: OPS, danger: true, when: (r) => ["offered", "confirmed"].includes(r.status), fields: [reason], run: (r, f) => post(`assignments/${r.id}/cancel`, { ...v(r), ...f }) },
    ],
  },
  {
    key: "units", title: "Camere", group: "Qualità", roles: [...OPS, "team_lead"], path: "work-units",
    filters: [{ param: "status", label: "Stato", options: ["pending", "completed", "rework", "passed"] }],
    columns: [col("Data", (r) => day(r.service_date)), col("Camera", (r) => r.room_ref), col("Servizio", (r) => r.service_name), col("Completata", (r) => stamp(r.completed_at)), status()],
    create: {
      label: "Importa da PMS (CSV)", roles: OPS,
      fields: [{ name: "order", label: "Ordine", type: "select", source: { path: "orders", text: (r) => `${day(r.service_date)} · ${label(r.status)} · ${r.external_reference || r.id.slice(0, 8)}` } },
        { name: "file", label: "File CSV", type: "file", hint: "Colonne: room_ref, service_code, variant. Nessun dato degli ospiti." }],
      run: (f) => { const data = new FormData(); data.append("order", f.order); data.append("file", f.file); return post("work-units/import", data); },
    },
    actions: [
      { label: "Conforme", when: (r) => ["completed", "passed"].includes(r.status), run: (r) => post(`work-units/${r.id}/inspections`, { ...v(r), outcome: "pass" }) },
      { label: "Da rifare", danger: true, when: (r) => ["completed", "passed"].includes(r.status), fields: [severity, { name: "notes", label: "Cosa rifare", type: "textarea" }], run: (r, f) => post(`work-units/${r.id}/inspections`, { ...v(r), outcome: "fail", ...f }) },
    ],
  },
  {
    key: "disputes", title: "Contestazioni", group: "Qualità", roles: [...OPS, "hotel", "finance"], path: "disputes",
    columns: [col("Aperta", (r) => stamp(r.created_at)), col("Gravità", (r) => <Badge value={r.severity} />), col("Descrizione", (r) => r.description), col("Risposta entro", (r) => stamp(r.due_at)), col("Esito", (r) => r.outcome || "–"), status()],
    actions: [{ label: "Chiudi", roles: OPS, when: (r) => r.status === "open", fields: [{ name: "status", label: "Esito", type: "select", options: [["resolved", "Accolta e risolta"], ["rejected", "Non accolta"]] }, { name: "outcome", label: "Risposta all'hotel", type: "textarea" }], run: (r, f) => post(`disputes/${r.id}/resolve`, { ...v(r), ...f }) }],
  },
  {
    key: "incidents", title: "Segnalazioni", group: "Qualità", roles: [...OPS, "team_lead", "hr"], path: "incidents",
    columns: [col("Data", (r) => stamp(r.created_at)), col("Tipo", (r) => label(r.category)), col("Gravità", (r) => <Badge value={r.severity} />), col("Descrizione", (r) => r.description), col("Esito", (r) => r.outcome || "–"), status()],
    actions: [{ label: "Chiudi", roles: OPS, when: (r) => r.status === "open", fields: [{ name: "outcome", label: "Esito", type: "textarea" }], run: (r, f) => post(`incidents/${r.id}/close`, { ...v(r), ...f }) }],
  },
  {
    key: "leads", title: "Lead", group: "Commerciale", roles: ["admin", "sales"], path: "leads",
    columns: [col("Azienda", (r) => r.company_name), col("Volume mensile", (r) => num(r.expected_monthly_volume), true), col("Fonte", (r) => r.source || "–"), status("stage")],
    create: { label: "Nuovo lead", fields: [{ name: "company_name", label: "Azienda" }, { name: "source", label: "Fonte", required: false }, { name: "site", label: "Struttura", type: "select", source: SITE, required: false }, { name: "expected_monthly_volume", label: "Volume mensile", type: "number", required: false }, { name: "notes", label: "Note", type: "textarea", required: false }], run: (f) => post("leads", f) },
    actions: [{ label: "Cambia fase", when: (r) => !["won", "lost"].includes(r.stage), fields: [{ name: "stage", label: "Fase", type: "select", options: opts("contacted", "qualified", "proposal", "won", "lost") }, optionalReason], run: (r, f) => post(`leads/${r.id}/change-stage`, { ...v(r), ...f }) }],
  },
  {
    key: "quotes", title: "Preventivi", group: "Commerciale", roles: ["admin", "sales", "hotel"], path: "quotes",
    columns: [col("Revisione", (r) => r.revision, true), col("Valido fino al", (r) => day(r.valid_until)), col("Importo", (r) => euro(r.total_amount), true), status()],
    create: {
      label: "Nuovo preventivo", roles: ["admin", "sales"],
      fields: [{ name: "site", label: "Struttura", type: "select", source: SITE }, { name: "valid_until", label: "Valido fino al", type: "date", initial: isoDay(30) }, { name: "service", label: "Servizio", type: "select", source: SERVICE }, { name: "expected_qty", label: "Quantità mensile", type: "number" }, { name: "unit_price", label: "Prezzo unitario €", type: "number" }, { name: "estimated_unit_cost", label: "Costo unitario stimato €", type: "number" }],
      run: ({ site, valid_until, ...line }) => post("quotes", { site, valid_until, lines: [line] }),
    },
    actions: [
      { label: "Invia", roles: ["admin", "sales"], when: (r) => r.status === "draft", text: "Prezzi e costi vengono congelati.", run: (r) => post(`quotes/${r.id}/send`, v(r)) },
      { label: "Accetta", when: (r) => r.status === "sent", text: "Verrà creato un contratto in bozza, non ancora attivo.", run: (r) => post(`quotes/${r.id}/accept`, v(r)) },
      { label: "Rifiuta", danger: true, when: (r) => r.status === "sent", fields: [reason], run: (r, f) => post(`quotes/${r.id}/reject`, { ...v(r), ...f }) },
      { label: "Nuova revisione", roles: ["admin", "sales"], when: (r) => ["sent", "rejected", "expired"].includes(r.status), run: (r) => post(`quotes/${r.id}/revise`, v(r)) },
    ],
  },
  {
    key: "clients", title: "Clienti", group: "Commerciale", roles: ["admin", "sales", "finance"], path: "clients",
    columns: [col("Ragione sociale", (r) => r.legal_name), col("Partita IVA", (r) => r.tax_id || "–"), col("Fido", (r) => euro(r.credit_limit), true)],
    create: { label: "Nuovo cliente", roles: ["admin", "sales"], fields: [{ name: "legal_name", label: "Ragione sociale" }, { name: "tax_id", label: "Partita IVA" }, { name: "credit_limit", label: "Fido €", type: "number", required: false }, { name: "sdi_code", label: "Codice SDI", required: false }, { name: "pec", label: "PEC", required: false }], run: ({ sdi_code, pec, ...f }) => post("clients", { ...f, billing_profile: { sdi_code, pec } }) },
    actions: [{ label: "Aggiungi struttura", roles: ["admin", "sales"], fields: [{ name: "name", label: "Nome" }, { name: "address", label: "Indirizzo" }], run: (r, f) => post("sites", { client: r.id, ...f }) }],
  },
  {
    key: "contracts", title: "Contratti", group: "Commerciale", roles: ["admin", "sales", "coordinator", "finance", "hotel"], path: "contracts",
    note: "Le condizioni attive non si modificano: serve una nuova versione.",
    columns: [col("Riferimento", (r) => r.reference), col("Versioni", (r) => (
      <ul className="plain">{r.versions.map((c: Row) => (
        <li key={c.id}>v{c.number} <Badge value={c.status} /> dal {day(c.valid_from)}{c.valid_to && ` al ${day(c.valid_to)}`} · {c.rate_lines.map((l: Row) => `${l.service_code} ${euro(l.amount)}`).join(", ")}</li>
      ))}</ul>))],
    actions: [
      { label: "Approva", roles: ["admin"], when: (r) => r.versions.some((c: Row) => c.status === "draft"), run: (r) => { const c = r.versions.find((x: Row) => x.status === "draft"); return post(`contract-versions/${c.id}/approve`, v(c)); } },
      { label: "Attiva", roles: ["admin"], when: (r) => r.versions.some((c: Row) => c.status === "approved"), run: (r) => { const c = r.versions.find((x: Row) => x.status === "approved"); return post(`contract-versions/${c.id}/activate`, v(c)); } },
      { label: "Nuova versione", roles: ["admin"], when: (r) => ["active", "suspended"].includes(r.versions.at(-1)?.status), run: (r) => post(`contracts/${r.id}/amendments`) },
    ],
  },
  {
    key: "workers", title: "Personale", group: "HR", roles: ["hr"], path: "workers",
    columns: [col("Codice", (r) => r.hr_code), col("Nome", (r) => `${r.first_name} ${r.last_name}`), col("Formazione", (r) => r.qualifications.map((q: Row) => `${q.qualification_code} (${day(q.expires_on)})`).join(", ") || "–"), col("Attivo", (r) => (r.active ? "Sì" : "No"))],
    create: { label: "Nuova persona", fields: [{ name: "hr_code", label: "Codice HR" }, { name: "first_name", label: "Nome" }, { name: "last_name", label: "Cognome" }, { name: "private_phone", label: "Telefono", required: false }], run: (f) => post("workers", f) },
    actions: [
      { label: "Contratto", fields: [
        { name: "contract_type", label: "Tipo", type: "select", options: [["permanent", "Tempo indeterminato"], ["fixed_term", "Tempo determinato"], ["part_time", "Part-time"], ["seasonal", "Stagionale"], ["intermittent", "Intermittente"]] },
        { name: "employer_name", label: "Datore di lavoro" }, { name: "start_date", label: "Dal", type: "date" }, { name: "end_date", label: "Al", type: "date", required: false },
        { name: "ccnl", label: "CCNL" }, { name: "level", label: "Livello", required: false }, { name: "ruleset", label: "Regole orario", type: "select", source: { path: "work-rulesets", text: (x) => `${x.name} (${label(x.status)})` } }],
        run: (r, f) => post("employment-contracts", { worker: r.id, ...f }) },
      { label: "Formazione", fields: [{ name: "qualification", label: "Qualifica", type: "select", source: { path: "qualifications", text: (x) => x.name } }, { name: "obtained_on", label: "Conseguita il", type: "date" }, { name: "expires_on", label: "Scade il", type: "date", required: false }], run: (r, f) => post(`workers/${r.id}/qualifications`, f) },
      { label: "Costo orario", fields: [{ name: "hourly_cost", label: "Costo pieno €/h", type: "number" }, { name: "valid_from", label: "Dal", type: "date" }, { name: "source_ref", label: "Fonte", required: false }], run: (r, f) => post("worker-costs", { worker: r.id, ...f }) },
    ],
  },
  {
    key: "absences", title: "Assenze", group: "HR", roles: ["hr"], path: "absences",
    columns: [col("Dal", (r) => stamp(r.starts_at)), col("Al", (r) => stamp(r.ends_at)), col("Tipo", (r) => label(r.category)), status()],
    actions: [
      { label: "Approva", when: (r) => ["reported", "requested"].includes(r.status), run: (r) => post(`absences/${r.id}/decide`, { ...v(r), approve: true }) },
      { label: "Rifiuta", danger: true, when: (r) => ["reported", "requested"].includes(r.status), run: (r) => post(`absences/${r.id}/decide`, { ...v(r), approve: false }) },
    ],
  },
  {
    key: "notices", title: "Comunicazioni preventive", group: "HR", roles: ["hr"], path: "assignments/call-notices-due",
    note: "Chiamate intermittenti senza comunicazione. Senza protocollo il turno non può iniziare.",
    columns: [col("Inizio", (r) => stamp(r.starts_at)), col("Persona", (r) => r.worker_name), status()],
    actions: [{ label: "Registra comunicazione", fields: [{ name: "channel", label: "Canale", type: "select", options: [["cliclavoro", "Cliclavoro"], ["pec", "PEC"], ["app", "App"]] }, { name: "submitted_at", label: "Inviata il", type: "datetime-local" }, { name: "external_receipt", label: "Protocollo" }], run: (r, f) => post(`assignments/${r.id}/call-notices`, { ...f, submitted_at: iso(f.submitted_at) }) }],
  },
  {
    key: "rulesets", title: "Regole orario", group: "HR", roles: ["hr"], path: "work-rulesets",
    note: "Un insieme di regole validato non si modifica più. I valori iniziali vanno confermati dal consulente del lavoro.",
    columns: [col("Nome", (r) => r.name), col("Max giorno", (r) => hours(r.max_daily_minutes), true), col("Max settimana", (r) => hours(r.max_weekly_minutes), true), col("Riposo", (r) => hours(r.min_rest_minutes), true), col("Turni spezzati", (r) => (r.allow_split_shifts ? "Sì" : "No")), col("Riferimento", (r) => r.validation_reference || "–"), status()],
    create: { label: "Nuove regole", fields: [{ name: "name", label: "Nome" }, { name: "ccnl", label: "CCNL" }, { name: "max_daily_minutes", label: "Minuti massimi al giorno", type: "number" }, { name: "max_weekly_minutes", label: "Minuti massimi a settimana", type: "number" }, { name: "min_rest_minutes", label: "Riposo minimo (minuti)", type: "number" }, { name: "max_consecutive_days", label: "Giorni consecutivi", type: "number" }, { name: "allow_split_shifts", label: "Consenti turni spezzati", type: "checkbox" }], run: (f) => post("work-rulesets", f) },
    actions: [{ label: "Valida", when: (r) => r.status === "draft", fields: [reference], run: (r, f) => post(`work-rulesets/${r.id}/validate`, { ...v(r), ...f }) }],
  },
  {
    key: "payrollrules", title: "Codici paghe", group: "HR", roles: ["hr"], path: "payroll-rulesets",
    columns: [col("Nome", (r) => r.name), col("Codici", (r) => Object.entries(r.codes).map(([k, c]) => `${k}=${c}`).join(", ")), col("Validato", (r) => (r.validated_at ? day(r.validated_at) : "No")), col("Riferimento", (r) => r.validation_reference || "–")],
    create: {
      label: "Nuovi codici",
      fields: [{ name: "name", label: "Nome" }, { name: "daily_overtime_after", label: "Straordinario dopo (minuti al giorno)", type: "number", initial: "480" },
        ...([["ordinary", "Ordinarie"], ["overtime", "Straordinarie"], ["night", "Notturne"], ["holiday", "Festive"], ["vacation", "Ferie"], ["sick", "Malattia"], ["leave", "Permesso"], ["other", "Altro"]] as const).map(([k, l]): Field => ({ name: `code_${k}`, label: `Codice ${l}`, required: k === "ordinary" }))],
      run: (f) => post("payroll-rulesets", { name: f.name, daily_overtime_after: f.daily_overtime_after, codes: Object.fromEntries(Object.entries(f).filter(([k]) => k.startsWith("code_")).map(([k, c]) => [k.slice(5), c])) }),
    },
    actions: [{ label: "Valida", when: (r) => !r.validated_at, fields: [reference], run: (r, f) => post(`payroll-rulesets/${r.id}/validate`, f) }],
  },
  {
    key: "payroll", title: "Export paghe", group: "HR", roles: ["hr", "payroll_consultant"], path: "payroll-batches",
    columns: [col("Periodo", (r) => `${day(r.period_start)} – ${day(r.period_end)}`), col("Versione", (r) => r.number, true), col("Righe", (r) => r.line_count, true), col("File", (r) => <a href={`/api/v1/payroll-batches/${r.id}/export`}>CSV</a>), col("Protocollo", (r) => r.external_ref || "–"), status()],
    create: { label: "Genera export", roles: ["hr"], fields: [{ name: "period_start", label: "Dal", type: "date" }, { name: "period_end", label: "Al", type: "date" }, { name: "ruleset", label: "Codici paghe", type: "select", source: { path: "payroll-rulesets", text: (r) => r.name } }], run: (f) => post("payroll-batches", f) },
    actions: [
      { label: "Approva", roles: ["hr"], when: (r) => r.status === "generated", text: "Il consulente potrà scaricare il file.", run: (r) => post(`payroll-batches/${r.id}/approve`, v(r)) },
      { label: "Conferma ricezione", when: (r) => r.status === "approved", fields: [{ name: "external_ref", label: "Protocollo" }], run: (r, f) => post(`payroll-batches/${r.id}/acknowledge`, { ...v(r), ...f }) },
    ],
  },
  {
    key: "invoices", title: "Fatture", group: "Amministrazione", roles: [...FIN, "hotel"], path: "invoices",
    filters: [{ param: "status", label: "Stato", options: ["draft", "approved", "submitted", "reconciling", "accepted_by_provider", "sent", "rejected"] }, { param: "payment_status", label: "Pagamento", options: ["unpaid", "paid_partial", "paid"] }],
    columns: [col("Tipo", (r) => label(r.kind)), col("Numero", (r) => r.fiscal_number || "–"), col("Cliente", (r) => r.client_name), col("Periodo", (r) => `${day(r.period_start)} – ${day(r.period_end)}`), col("Totale", (r) => euro(r.total), true), col("Saldo", (r) => euro(r.balance), true), col("Scadenza", (r) => day(r.due_date)), status(), col("Pagamento", (r) => (r.kind === "invoice" ? <Badge value={r.payment_status} /> : "–"))],
    create: {
      label: "Genera prefattura", roles: FIN,
      fields: [{ name: "contract", label: "Contratto", type: "select", source: { path: "contracts", text: (r) => r.reference } }, { name: "period_start", label: "Dal", type: "date" }, { name: "period_end", label: "Al", type: "date" }, { name: "include_minimum", label: "Applica il minimo mensile", type: "checkbox" }],
      run: (f) => post("billing-batches", f),
    },
    actions: [
      { label: "Approva", roles: FIN, when: (r) => r.status === "draft", run: (r) => post(`invoices/${r.id}/approve`, v(r)) },
      { label: "Emetti", roles: FIN, when: (r) => r.status === "approved", text: "Il documento viene inviato al sistema fiscale, che assegna il numero.", run: (r) => post(`invoices/${r.id}/submit`, v(r)) },
      { label: "Registra esito", roles: FIN, when: (r) => r.status === "submitted" && r.provider === "manual", fields: [{ name: "status", label: "Esito", type: "select", options: [["accepted", "Emessa"], ["rejected", "Scartata"]] }, { name: "fiscal_number", label: "Numero fiscale", required: false, hint: "Obbligatorio se emessa." }, { name: "message", label: "Messaggio", required: false }], run: (r, f) => post(`invoices/${r.id}/outcome`, f) },
      { label: "Riconcilia", roles: FIN, when: (r) => ["reconciling", "submitted"].includes(r.status) && r.provider !== "manual", run: (r) => post(`invoices/${r.id}/reconcile`) },
      { label: "Segna inviata", roles: FIN, when: (r) => r.status === "accepted_by_provider", run: (r) => post(`invoices/${r.id}/sent`, v(r)) },
      { label: "Correggi e riprova", roles: FIN, when: (r) => r.status === "rejected", run: (r) => post(`invoices/${r.id}/retry`, v(r)) },
      { label: "Nota di credito", roles: FIN, when: (r) => r.kind === "invoice" && ["accepted_by_provider", "sent"].includes(r.status),
        fields: (r) => [{ name: "line_id", label: "Riga", type: "select", options: r.lines.map((l: Row) => [l.id, `${l.description} (${num(l.quantity)})`]) }, { name: "quantity", label: "Quantità da stornare", type: "number" }, reason],
        run: (r, f) => post(`invoices/${r.id}/credit-notes`, { reason: f.reason, lines: [{ line_id: f.line_id, quantity: f.quantity }] }) },
      { label: "Scarta", roles: FIN, danger: true, when: (r) => ["draft", "rejected"].includes(r.status), fields: [reason], text: "Le prestazioni tornano fatturabili.", run: (r, f) => post(`invoices/${r.id}/discard`, { ...v(r), ...f }) },
    ],
  },
  {
    key: "payments", title: "Incassi", group: "Amministrazione", roles: FIN, path: "payments",
    columns: [col("Data", (r) => day(r.date)), col("Riferimento banca", (r) => r.bank_ref), col("Descrizione", (r) => r.description || "–"), col("Importo", (r) => euro(r.amount), true), col("Abbinato", (r) => euro(r.allocations.reduce((s: number, a: Row) => s + Number(a.amount), 0)), true)],
    create: { label: "Registra incasso", fields: [{ name: "bank_ref", label: "Riferimento banca (CRO/TRN)" }, { name: "date", label: "Data", type: "date", initial: isoDay() }, { name: "amount", label: "Importo €", type: "number" }, { name: "client", label: "Cliente", type: "select", required: false, source: { path: "clients", text: (r) => r.legal_name } }, { name: "description", label: "Descrizione", required: false }], run: (f) => post("payments/import", { movements: [f] }) },
    actions: [{ label: "Abbina a fattura", when: (r) => r.allocations.reduce((s: number, a: Row) => s + Number(a.amount), 0) < Number(r.amount),
      fields: [{ name: "invoice", label: "Fattura", type: "select", source: { path: "invoices", text: (r) => `${label(r.kind)} ${r.fiscal_number || "senza numero"} · ${r.client_name} · saldo ${euro(r.balance)}` } }, { name: "amount", label: "Importo €", type: "number" }],
      run: (r, f) => post(`payments/${r.id}/allocate`, f) }],
  },
  {
    key: "costs", title: "Costi", group: "Amministrazione", roles: FIN, path: "costs",
    columns: [col("Data", (r) => day(r.service_date)), col("Tipo", (r) => ({ labour: "Manodopera", material: "Materiali", travel: "Trasferte", lodging: "Alloggio", rework: "Rifacimenti", fixed: "Fissi" })[r.type as string]), col("Nota", (r) => r.note || "–"), col("Importo", (r) => euro(r.amount), true)],
    create: { label: "Registra costo", fields: [{ name: "type", label: "Tipo", type: "select", options: [["material", "Materiali"], ["travel", "Trasferte"], ["lodging", "Alloggio"], ["rework", "Rifacimenti"]] }, { name: "site", label: "Struttura", type: "select", source: SITE }, { name: "service_date", label: "Data", type: "date", initial: isoDay() }, { name: "quantity", label: "Quantità", type: "number", initial: "1" }, { name: "rate_snapshot", label: "Costo unitario €", type: "number" }, { name: "note", label: "Nota", required: false }], run: (f) => post("costs", f) },
  },
  {
    key: "tax", title: "Trattamenti IVA", group: "Amministrazione", roles: FIN, path: "tax-rules",
    note: "Le aliquote non vengono dedotte dal servizio: ogni codice va validato dal fiscalista prima di fatturare.",
    columns: [col("Codice", (r) => r.code), col("Uso", (r) => ({ service: "Servizi", penalty: "Penali", minimum: "Minimo mensile" })[r.purpose as string]), col("Descrizione", (r) => r.description), col("Aliquota", (r) => `${num(r.rate)}%`, true), col("Natura", (r) => r.nature || "–"), col("Validato", (r) => (r.validated_at ? `${day(r.validated_at)} · ${r.validation_reference}` : "No"))],
    create: { label: "Nuovo codice", fields: [{ name: "code", label: "Codice" }, { name: "purpose", label: "Uso", type: "select", options: [["service", "Servizi"], ["penalty", "Penali"], ["minimum", "Minimo mensile"]] }, { name: "description", label: "Descrizione" }, { name: "rate", label: "Aliquota %", type: "number" }, { name: "nature", label: "Natura SDI", required: false, hint: "Obbligatoria se l'aliquota è 0." }], run: (f) => post("tax-rules", f) },
    actions: [{ label: "Valida", when: (r) => !r.validated_at, fields: [reference], run: (r, f) => post(`tax-rules/${r.id}/validate`, f) }],
  },
  {
    key: "users", title: "Utenti", group: "Amministrazione", roles: ["admin"], path: "users",
    columns: [col("Utente", (r) => r.username), col("Email", (r) => r.email || "–"), col("Ruoli", (r) => r.memberships.filter((m: Row) => m.active).map((m: Row) => m.role).join(", ") || "disattivato")],
    create: {
      label: "Nuovo utente",
      fields: [{ name: "username", label: "Utente" }, { name: "email", label: "Email", required: false }, { name: "password", label: "Password iniziale", type: "password" },
        { name: "role", label: "Ruolo", type: "select", options: [["admin", "Admin"], ["sales", "Commerciale"], ["hr", "HR"], ["coordinator", "Coordinatore"], ["team_lead", "Caposquadra"], ["worker", "Lavoratore"], ["hotel", "Hotel"], ["finance", "Finance"], ["payroll_consultant", "Consulente paghe"]] },
        { name: "client", label: "Cliente (solo Hotel)", type: "select", required: false, source: { path: "clients", text: (r) => r.legal_name } }],
      run: ({ role, client, ...f }) => post("users", { ...f, memberships: [{ role, client }] }),
    },
    actions: [
      { label: "Azzera secondo fattore", run: (r) => post(`users/${r.id}/reset-mfa`), text: "L'utente dovrà configurarlo di nuovo al prossimo accesso." },
      { label: "Disattiva", danger: true, when: (r) => r.memberships.some((m: Row) => m.active), run: (r) => post(`users/${r.id}/deactivate`), text: "L'utente perderà l'accesso." },
    ],
  },
  {
    key: "audit", title: "Registro attività", group: "Amministrazione", roles: ["admin"], path: "audit-events",
    columns: [col("Quando", (r) => stamp(r.occurred_at)), col("Chi", (r) => r.actor_repr), col("Evento", (r) => r.event), col("Oggetto", (r) => r.object_type), col("Motivo", (r) => r.reason || "–")],
  },
];

