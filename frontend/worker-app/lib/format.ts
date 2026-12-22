export function fmtDay(iso: string, tz: string) {
  return new Intl.DateTimeFormat("it-IT", { weekday: "long", day: "numeric", month: "long", timeZone: tz }).format(new Date(iso));
}

export function fmtTime(iso: string, tz: string) {
  return new Intl.DateTimeFormat("it-IT", { hour: "2-digit", minute: "2-digit", timeZone: tz }).format(new Date(iso));
}

export function sameLocalDay(iso: string, tz: string, ref = new Date()) {
  const f = new Intl.DateTimeFormat("en-CA", { year: "numeric", month: "2-digit", day: "2-digit", timeZone: tz });
  return f.format(new Date(iso)) === f.format(ref);
}

export const STATUS_LABEL: Record<string, string> = {
  offered: "Da confermare",
  confirmed: "Confermato",
  started: "In corso",
  completed: "Completato",
  approved: "Approvato",
  declined: "Rifiutato",
  cancelled: "Annullato",
  no_show: "Assente",
};

/** Value for <input type="datetime-local"> → ISO string with the device offset. */
export function localInputToIso(value: string) {
  return new Date(value).toISOString();
}
