"use client";

import { useState } from "react";
import { MyAssignment } from "@/lib/api";
import { fmtDay, fmtTime, sameLocalDay, STATUS_LABEL } from "@/lib/format";

export function AssignmentCard({ a, disabled, onConfirm, onDecline }: {
  a: MyAssignment;
  disabled: boolean;
  onConfirm: () => void;
  onDecline: (reason: string) => void;
}) {
  const [declining, setDeclining] = useState(false);
  const [reason, setReason] = useState("");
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
