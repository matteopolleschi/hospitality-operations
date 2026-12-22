"use client";

import { useCallback, useEffect, useState } from "react";
import { api, ApiError, AttendanceType, clearAgenda, errorMessage, loadAgenda, MyAssignment, saveAgenda, Session, WorkUnit } from "@/lib/api";
import { queued, recordAttendance, syncQueue } from "@/lib/queue";
import { LoginForm } from "./LoginForm";
import { AssignmentCard } from "./AssignmentCard";
import { AvailabilityForm } from "./AvailabilityForm";
import { AbsenceForm } from "./AbsenceForm";
import { IncidentForm } from "./IncidentForm";
import { Rooms } from "./Rooms";

type Tab = "turni" | "camere" | "disponibilita" | "assenza" | "problema";

export function WorkerApp() {
  const [session, setSession] = useState<Session | null | undefined>(undefined);
  const [items, setItems] = useState<MyAssignment[]>([]);
  const [cachedAt, setCachedAt] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>("turni");
  const [notice, setNotice] = useState<{ kind: "ok" | "error"; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [units, setUnits] = useState<WorkUnit[]>([]);
  const [waiting, setWaiting] = useState<ReturnType<typeof queued>>([]);
  const [siteCode, setSiteCode] = useState("");

  const refresh = useCallback(async () => {
    const from = new Date(Date.now() - 12 * 3600 * 1000).toISOString();
    try {
      const refused = await syncQueue();
      setWaiting(queued());
      if (refused.length) setNotice({ kind: "error", text: refused.join(" ") });
      const data = await api.assignments(from);
      setItems(data.results);
      setCachedAt(null);
      saveAgenda(data.results);
      setUnits(data.results.some((a) => a.status === "started") ? (await api.workUnits()).results : []);
    } catch (e) {
      const cached = loadAgenda();
      if (cached) {
        setItems(cached.items);
        setCachedAt(cached.savedAt);
      }
      setNotice({ kind: "error", text: errorMessage(e) });
    }
  }, []);

  useEffect(() => {
    setWaiting(queued());
    // The QR at the site opens /app/?site_code=...
    setSiteCode(new URLSearchParams(window.location.search).get("site_code") ?? "");
  }, []);

  useEffect(() => {
    if (!session) return;
    const online = () => (session.worker ? void refresh() : window.location.reload());
    window.addEventListener("online", online);
    return () => window.removeEventListener("online", online);
  }, [session, refresh]);

  useEffect(() => {
    (async () => {
      try {
        await api.csrf();
        setSession(await api.session());
      } catch (e) {
        const cached = loadAgenda();
        if ((e as { code?: string }).code === "OFFLINE" && cached) {
          setItems(cached.items);
          setCachedAt(cached.savedAt);
          setSession({ username: "", roles: ["worker"], worker: null });
        } else {
          setSession(null);
        }
      }
    })();
  }, []);

  useEffect(() => {
    if (session?.worker) void refresh();
  }, [session, refresh]);

  async function act(fn: () => Promise<unknown>, ok: string) {
    setBusy(true);
    setNotice(null);
    try {
      await fn();
      setNotice({ kind: "ok", text: ok });
      await refresh();
    } catch (e) {
      setNotice({ kind: "error", text: errorMessage(e) });
    } finally {
      setBusy(false);
    }
  }

  async function attendance(a: MyAssignment, type: AttendanceType, code: string) {
    setBusy(true);
    setNotice(null);
    try {
      const offline = await recordAttendance(a.id, type, code);
      setWaiting(queued());
      if (!offline) {
        setNotice({ kind: "ok", text: type === "check_in" ? "Entrata registrata. Buon lavoro!" : "Uscita registrata." });
        await refresh();
      }
    } catch (e) {
      setNotice({ kind: "error", text: (e as ApiError).fields?.site_code ? "Codice della struttura mancante o errato." : errorMessage(e) });
    } finally {
      setBusy(false);
    }
  }

  async function logout() {
    if (queued().length > 0) {
      setNotice({ kind: "error", text: "Ci sono entrate o uscite da inviare: connettiti prima di uscire." });
      return;
    }
    try {
      await api.logout();
    } finally {
      clearAgenda();
      setItems([]);
      setSession(null);
    }
  }

  if (session === undefined) return <main className="shell"><p className="muted">Caricamento…</p></main>;
  if (session === null)
    return (
      <main className="shell">
        <LoginForm onLogin={(s) => { setNotice(null); setSession(s); }} />
      </main>
    );

  if (!session.worker && !cachedAt)
    return (
      <main className="shell">
        <h1>I miei turni</h1>
        <p className="alert error" role="alert">Questo account non è collegato a un profilo lavoratore.</p>
        <button className="btn ghost" onClick={logout}>Esci</button>
      </main>
    );

  const upcoming = items.filter((a) => !["cancelled", "declined"].includes(a.status));
  const toConfirm = upcoming.filter((a) => a.status === "offered").length;

  return (
    <main className="shell">
      <header className="top">
        <div>
          <h1>I miei turni</h1>
          {session.worker && <p className="muted">Ciao {session.worker.display_name}</p>}
        </div>
        <button className="btn ghost small" onClick={logout}>Esci</button>
      </header>

      {cachedAt && (
        <p className="alert warn" role="status">
          Offline: dati salvati il {new Date(cachedAt).toLocaleString("it-IT")}. Puoi solo registrare entrata e uscita.
        </p>
      )}
      {notice && <p className={`alert ${notice.kind}`} role={notice.kind === "error" ? "alert" : "status"}>{notice.text}</p>}

      <nav className="tabs" role="tablist" aria-label="Sezioni">
        {([
          ["turni", `Turni${toConfirm ? ` (${toConfirm})` : ""}`],
          ["camere", "Camere"],
          ["disponibilita", "Disponibilità"],
          ["assenza", "Assenza"],
          ["problema", "Problema"],
        ] as [Tab, string][]).map(([key, label]) => (
          <button key={key} role="tab" aria-selected={tab === key} className={tab === key ? "tab active" : "tab"}
                  onClick={() => setTab(key)}>{label}</button>
        ))}
      </nav>

      {tab === "turni" && (
        <section aria-label="Turni">
          {upcoming.length === 0 && <p className="muted">Nessun turno in programma.</p>}
          {upcoming.map((a) => (
            <AssignmentCard key={a.id} a={a} disabled={busy || !!cachedAt} siteCode={siteCode}
              pending={waiting.filter((w) => w.assignment_id === a.id).at(-1)?.type ?? null}
              onAttendance={(type, code) => attendance(a, type, code)}
              onConfirm={() => act(() => api.confirm(a), "Turno confermato.")}
              onDecline={(reason) => act(() => api.decline(a, reason), "Turno rifiutato: il coordinatore è stato avvisato.")} />
          ))}
        </section>
      )}
      {tab === "camere" && (
        <Rooms units={units} disabled={busy || !!cachedAt}
          onComplete={(u, r, n) => act(() => api.completeUnit(u, r, n), `Camera ${u.room_ref} completata.`)} />
      )}
      {tab === "problema" && (
        <IncidentForm items={upcoming} disabled={busy || !!cachedAt}
          onSubmit={(a, c, d) => act(() => api.incident(a, c, d), "Segnalazione inviata al coordinatore.")} />
      )}
      {tab === "disponibilita" && (
        <AvailabilityForm disabled={busy || !!cachedAt}
          onSubmit={(s, e) => act(() => api.declareAvailability(s, e), "Disponibilità registrata.")} />
      )}
      {tab === "assenza" && (
        <AbsenceForm disabled={busy || !!cachedAt}
          onSubmit={(s, e, c) => act(() => api.reportAbsence(s, e, c), "Assenza segnalata: il coordinatore organizzerà la sostituzione.")} />
      )}
    </main>
  );
}
