// Same-origin API client: session cookie + CSRF header, machine-readable errors (§8).

export type ApiError = { code: string; detail: string; fields?: Record<string, unknown>; status: number };

export type Task = { service: string; quantity: string; window_start: string; window_end: string; minutes: number };

export type MyAssignment = {
  id: string;
  status: string;
  starts_at: string;
  ends_at: string;
  site_name: string;
  site_address: string;
  site_timezone: string;
  tasks: Task[];
  can_decline: boolean;
  can_check_in: boolean;
  site_code_required: boolean;
  version: number;
};

export type WorkUnit = {
  id: string;
  service_name: string;
  room_ref: string;
  status: "pending" | "completed" | "rework" | "passed";
  checklist: { key: string; label: string; required: boolean }[];
  last_note: string;
  version: number;
};

export type AttendanceType = "check_in" | "check_out";

export type Session = { username: string; roles: string[]; worker: { id: string; display_name: string } | null };

function csrfToken(): string {
  const m = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
  return m ? decodeURIComponent(m[1]) : "";
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json" };
  if (method !== "GET") {
    headers["Content-Type"] = "application/json";
    headers["X-CSRFToken"] = csrfToken();
  }
  let res: Response;
  try {
    res = await fetch(`/api/v1${path}`, {
      method,
      headers,
      credentials: "same-origin",
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw { code: "OFFLINE", detail: "Sei offline.", status: 0 } satisfies ApiError;
  }
  const data = res.headers.get("content-type")?.includes("json") ? await res.json() : null;
  if (!res.ok) {
    throw { code: data?.code ?? "ERROR", detail: data?.detail ?? res.statusText, fields: data?.fields, status: res.status } satisfies ApiError;
  }
  return data as T;
}

export const api = {
  csrf: () => request<{ ok: boolean }>("GET", "/auth/csrf"),
  session: () => request<Session>("GET", "/auth/session"),
  login: (username: string, password: string) => request<Session>("POST", "/auth/login", { username, password }),
  logout: () => request<{ ok: boolean }>("POST", "/auth/logout", {}),
  assignments: (from: string) => request<{ results: MyAssignment[] }>("GET", `/me/assignments?from=${encodeURIComponent(from)}`),
  confirm: (a: MyAssignment) => request<MyAssignment>("POST", `/me/assignments/${a.id}/confirm`, { version: a.version }),
  decline: (a: MyAssignment, reason: string) =>
    request<MyAssignment>("POST", `/me/assignments/${a.id}/decline`, { version: a.version, reason }),
  declareAvailability: (starts_at: string, ends_at: string) =>
    request("POST", "/me/availability", { starts_at, ends_at, kind: "available" }),
  reportAbsence: (starts_at: string, ends_at: string, category: string) =>
    request("POST", "/me/absences", { starts_at, ends_at, category }),
  attendance: (event: Record<string, unknown>) => request("POST", "/attendance/events", event),
  workUnits: () => request<{ results: WorkUnit[] }>("GET", "/work-units?page_size=200"),
  completeUnit: (u: WorkUnit, responses: Record<string, boolean>, anomalies: string) =>
    request<WorkUnit>("POST", `/work-units/${u.id}/complete`, { version: u.version, responses, anomalies }),
  incident: (assignment_id: string, category: string, description: string) =>
    request("POST", "/incidents", { assignment_id, category, description }),
};

// Minimal offline cache of the agenda (§9): read-only, refreshed on every successful load.
const CACHE_KEY = "agenda-cache-v1";

export function saveAgenda(items: MyAssignment[]) {
  try {
    localStorage.setItem(CACHE_KEY, JSON.stringify({ savedAt: new Date().toISOString(), items }));
  } catch {
    /* storage unavailable */
  }
}

export function loadAgenda(): { savedAt: string; items: MyAssignment[] } | null {
  try {
    const raw = localStorage.getItem(CACHE_KEY);
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

export function clearAgenda() {
  try {
    localStorage.removeItem(CACHE_KEY);
  } catch {
    /* ignore */
  }
}

export function errorMessage(e: unknown): string {
  const err = e as ApiError;
  const messages: Record<string, string> = {
    OFFLINE: "Sei offline: riprova quando torna la connessione.",
    VERSION_CONFLICT: "Il turno è stato aggiornato nel frattempo. Ricarica e riprova.",
    DECLINE_NOT_ALLOWED: "Il tuo contratto non prevede il rifiuto: segnala un'assenza.",
    NOT_AUTHENTICATED: "Credenziali non valide.",
    CALL_NOTICE_REQUIRED: "Non puoi iniziare: manca la comunicazione obbligatoria. Contatta il coordinatore.",
    SHIFT_OVERLAP: "Questo turno si sovrappone a un altro.",
  };
  return messages[err?.code] ?? err?.detail ?? "Errore imprevisto.";
}
