"use client";

import { useState } from "react";
import { AttendanceType, MyAssignment } from "@/lib/api";
import { fmtDay, fmtTime, sameLocalDay, STATUS_LABEL } from "@/lib/format";

export function AssignmentCard({ a, disabled, pending, siteCode, onConfirm, onDecline, onAttendance }: {
  a: MyAssignment;
  disabled: boolean;
  pending: AttendanceType | null; // last event still waiting for a connection
  siteCode: string;
  onConfirm: () => void;
  onAttendance: (type: AttendanceType, code: string) => void;
  onDecline: (reason: string) => void;
}) {
  const [declining, setDeclining] = useState(false);
  const [reason, setReason] = useState("");
  const [code, setCode] = useState(siteCode);
  // Computed on the device, so that it also works from the offline copy.
  const now = Date.now();
  const inWindow = now >= Date.parse(a.starts_at) - 3600_000 && now <= Date.parse(a.ends_at);
  const next: AttendanceType | null = pending === "check_out" ? null
    : pending === "check_in" || a.status === "started" ? "check_out"
    : a.status === "confirmed" && inWindow ? "check_in" : null;
  const tz = a.site_timezone;
  const today = sameLocalDay(a.starts_at, tz);

  return (
    <article className={`card assignment ${a.status}`} aria-label={`Turno ${fmtDay(a.starts_at, tz)}`}>
      <div className="row">
        <span className="day">{today ? "Oggi" : fmtDay(a.starts_at, tz)}</span>
        <span className={`badge ${a.status}`}>{STATUS_LABEL[a.status] ?? a.status}</span>
      </div>
      <p className="time">{fmtTime(a.starts_at, tz)} – {fmtTime(a.ends_at, tz)}</p>
      <p className="site"><strong>{a.site_name}</strong>{a.site_address && <><br /><span className="muted">{a.site_address}</span></>}</p>
      {a.tasks.length > 0 && (
        <ul className="tasks">
          {a.tasks.map((t, i) => (
            <li key={i}>{t.service} · {Number(t.quantity)} · {t.window_start.slice(0, 5)}–{t.window_end.slice(0, 5)}</li>
          ))}
        </ul>
      )}
      {a.status === "offered" && !declining && (
        <div className="actions">
          <button className="btn" disabled={disabled} onClick={onConfirm}>Conferma</button>
          {a.can_decline && <button className="btn ghost" disabled={disabled} onClick={() => setDeclining(true)}>Rifiuta</button>}
        </div>
      )}
      {pending && <p className="alert warn">{pending === "check_in" ? "Entrata" : "Uscita"} salvata sul telefono: verrà inviata appena c&apos;è rete.</p>}
      {next && (
        <form className="stack" onSubmit={(e) => { e.preventDefault(); onAttendance(next, code.trim()); }}>
          {a.site_code_required && (
            <label>Codice della struttura
              <input value={code} onChange={(e) => setCode(e.target.value)} autoCapitalize="characters" autoComplete="off" />
            </label>
          )}
          <button className="btn">{next === "check_in" ? "Entra in turno" : "Termina turno"}</button>
        </form>
      )}
      {declining && (
        <form className="stack" onSubmit={(e) => { e.preventDefault(); onDecline(reason); setDeclining(false); }}>
          <label>Motivo (facoltativo)
            <input value={reason} onChange={(e) => setReason(e.target.value)} maxLength={200} />
          </label>
          <div className="actions">
            <button className="btn danger" disabled={disabled}>Conferma rifiuto</button>
            <button type="button" className="btn ghost" onClick={() => setDeclining(false)}>Annulla</button>
          </div>
        </form>
      )}
    </article>
  );
}
