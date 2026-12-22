// Same-origin API client: session cookie, CSRF header, machine-readable errors.
export type Row = Record<string, any> & { id: string; version?: number }; // eslint-disable-line @typescript-eslint/no-explicit-any
export type ApiError = { code: string; detail: string; fields: Record<string, unknown>; status: number };
export type Session = { username: string; roles: string[]; mfa: "ok" | "setup" | "verify"; recovery_codes?: string[] };

function csrf(): string {
  return decodeURIComponent(document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/)?.[1] ?? "");
}

export async function call<T = Row>(method: string, path: string, body?: unknown): Promise<T> {
  const form = body instanceof FormData;
  const headers: Record<string, string> = { Accept: "application/json" };
  if (method !== "GET") headers["X-CSRFToken"] = csrf();
  if (body !== undefined && !form) headers["Content-Type"] = "application/json";
  let res: Response;
  try {
    res = await fetch(path.startsWith("http") ? new URL(path).pathname + new URL(path).search : `/api/v1/${path}`, {
      method, headers, credentials: "same-origin",
      body: body === undefined ? undefined : form ? (body as FormData) : JSON.stringify(body),
    });
  } catch {
    throw { code: "OFFLINE", detail: "Connessione assente.", fields: {}, status: 0 } satisfies ApiError;
  }
  const data = res.status !== 204 && res.headers.get("content-type")?.includes("json") ? await res.json() : null;
  if (!res.ok) throw { code: data?.code ?? "ERROR", detail: data?.detail ?? res.statusText, fields: data?.fields ?? {}, status: res.status } satisfies ApiError;
  return data as T;
}

export const get = <T = Row>(path: string) => call<T>("GET", path);
export const post = <T = Row>(path: string, body: unknown = {}) => call<T>("POST", path, body);

/** Every page of a list (used for selects and the calendar). */
export async function all(path: string): Promise<Row[]> {
  const out: Row[] = [];
  let next: string | null = `${path}${path.includes("?") ? "&" : "?"}page_size=200`;
  while (next && out.length < 2000) {
    const page: { results: Row[]; next?: string | null } = await get(next);
    out.push(...page.results);
    next = page.next ?? null;
  }
  return out;
}

const MESSAGES: Record<string, string> = {
  VERSION_CONFLICT: "Il dato è stato modificato da qualcun altro: aggiorna e riprova.",
  SHIFT_OVERLAP: "Il turno si sovrappone a un altro turno della persona.",
  QUALIFICATION_EXPIRED: "Formazione scaduta.",
  CAPACITY_GAP: "La proposta lascia lavoro scoperto e non può essere approvata.",
  CUTOFF_PASSED: "Termine superato: invia una richiesta di variazione.",
  CONTRACT_INACTIVE: "Nessun contratto attivo per questa struttura e data.",
  RATE_NOT_FOUND: "Nessuna tariffa contrattuale per questo servizio.",
  ALREADY_BILLED: "Queste prestazioni sono già fatturate.",
  TAX_RULE_NOT_VALIDATED: "Trattamento IVA mancante o non validato dal fiscalista.",
  NO_DEMAND: "Nessun ordine accettato da pianificare per questa data.",
  FORBIDDEN: "Non hai i permessi per questa operazione.",
};

export function message(e: unknown): string {
  const err = e as ApiError;
  const fields = Object.entries(err?.fields ?? {}).map(([k, v]) => `${k}: ${Array.isArray(v) ? v.join(", ") : JSON.stringify(v)}`);
  return [MESSAGES[err?.code] ?? err?.detail ?? "Errore imprevisto.", ...fields].join(" · ");
}
