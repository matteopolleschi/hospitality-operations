const TZ = "Europe/Rome";
export const day = (v?: string | null) => (v ? new Date(`${v.slice(0, 10)}T12:00:00Z`).toLocaleDateString("it-IT", { day: "2-digit", month: "2-digit", year: "numeric" }) : "–");
export const time = (v?: string | null, timeZone = TZ) => (v ? new Date(v).toLocaleTimeString("it-IT", { hour: "2-digit", minute: "2-digit", timeZone }) : "–");
export const stamp = (v?: string | null) => (v ? new Date(v).toLocaleString("it-IT", { dateStyle: "short", timeStyle: "short", timeZone: TZ }) : "–");
export const euro = (v?: string | number | null) => (v === null || v === undefined || v === "" ? "–" : Number(v).toLocaleString("it-IT", { style: "currency", currency: "EUR" }));
export const num = (v?: string | number | null) => (v === null || v === undefined ? "–" : Number(v).toLocaleString("it-IT"));
export const pct = (v?: string | null) => (v == null ? "–" : `${Number(v).toLocaleString("it-IT")}%`);
export const hours = (m?: number | string | null) => (m == null ? "–" : `${Math.floor(Number(m) / 60)}h ${String(Math.round(Number(m) % 60)).padStart(2, "0")}`);
/** Local calendar day as YYYY-MM-DD, `offset` days from today. */
export function isoDay(offset = 0, from = new Date()): string {
  const d = new Date(from);
  d.setDate(d.getDate() + offset);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

const LABELS: Record<string, string> = {
  draft: "Bozza", submitted: "Inviato", accepted: "Accettato", planned: "Pianificato", in_progress: "In corso",
  delivered: "Consegnato", quality_review: "Da confermare", accepted_result: "Confermato", billable: "Fatturabile",
  invoiced: "Fatturato", rejected: "Rifiutato", cancelled: "Annullato", disputed: "Contestato", pending: "In attesa",
  applied: "Applicata", approved: "Approvato", open: "Aperto", resolved: "Risolto", closed: "Chiuso", offered: "Proposto",
  confirmed: "Confermato", started: "In corso", completed: "Completato", payroll_exported: "Esportato", declined: "Rifiutato",
  no_show: "Assente", replaced: "Sostituito", proposed: "Proposta", rework: "Da rifare", passed: "Verificato",
  generated: "Generato", acknowledged: "Ricevuto", reconciling: "In riconciliazione", accepted_by_provider: "Emessa",
  sent: "Inviato", discarded: "Scartata", unpaid: "Da pagare", paid_partial: "Pagata in parte", paid: "Pagata",
  reported: "Segnalata", requested: "Richiesta", validated: "Validato", retired: "Ritirato", active: "Attivo",
  suspended: "Sospeso", ended: "Concluso", expired: "Scaduto", superseded: "Sostituito", new: "Nuovo", contacted: "Contattato",
  qualified: "Qualificato", proposal: "Proposta", won: "Vinto", lost: "Perso", modify: "Modifica", cancel: "Annullamento",
  low: "Bassa", medium: "Media", high: "Alta", critical: "Critica", normal: "Normale", urgent: "Urgente",
  invoice: "Fattura", credit_note: "Nota di credito", vacation: "Ferie", sick: "Malattia", leave: "Permesso", other: "Altro",
  absence: "Assenza", manual: "Manuale", safety: "Sicurezza", damage: "Danno", equipment: "Attrezzatura",
};
export const label = (v?: string | null) => (v ? (LABELS[v] ?? v) : "–");
const GOOD = new Set(["accepted", "approved", "confirmed", "completed", "passed", "paid", "resolved", "billable", "invoiced", "validated", "active", "accepted_by_provider", "sent", "acknowledged", "payroll_exported"]);
const BAD = new Set(["rejected", "disputed", "no_show", "rework", "reconciling", "critical", "high", "declined", "expired"]);
export const tone = (v?: string | null) => (GOOD.has(v ?? "") ? "good" : BAD.has(v ?? "") ? "bad" : "neutral");
