"use client";

import { FormEvent, useState } from "react";
import { WorkUnit } from "@/lib/api";

export function Rooms({ units, disabled, onComplete }: {
  units: WorkUnit[];
  disabled: boolean;
  onComplete: (u: WorkUnit, responses: Record<string, boolean>, anomalies: string) => void;
}) {
  const todo = units.filter((u) => u.status === "pending" || u.status === "rework")
    .sort((a, b) => a.room_ref.localeCompare(b.room_ref, "it", { numeric: true }));
  if (units.length === 0) return <p className="muted">Le camere compaiono qui dopo l&apos;entrata in turno.</p>;
  return (
    <section aria-label="Camere">
      <p className="muted">{units.length - todo.length} di {units.length} completate</p>
      <div className="stack">{todo.map((u) => <Room key={`${u.id}-${u.version}`} u={u} disabled={disabled} onComplete={onComplete} />)}</div>
      {todo.length === 0 && <p className="alert ok">Tutte le camere sono completate.</p>}
    </section>
  );
}

function Room({ u, disabled, onComplete }: {
  u: WorkUnit;
  disabled: boolean;
  onComplete: (u: WorkUnit, responses: Record<string, boolean>, anomalies: string) => void;
}) {
  const [done, setDone] = useState<Record<string, boolean>>({});
  const [anomalies, setAnomalies] = useState("");
  const missing = u.checklist.some((i) => i.required && !done[i.key]);

  function submit(e: FormEvent) {
    e.preventDefault();
    onComplete(u, Object.fromEntries(u.checklist.map((i) => [i.key, !!done[i.key]])), anomalies);
  }

  return (
    <details className="card">
      <summary className="row"><strong>{u.room_ref}</strong><span className="muted">{u.service_name}</span>
        {u.status === "rework" && <span className="badge offered">Da rifare</span>}</summary>
      <form className="stack" onSubmit={submit}>
        {u.last_note && <p className="alert warn">{u.last_note}</p>}
        {u.checklist.map((i) => (
          <label key={i.key} className="check">
            <input type="checkbox" checked={!!done[i.key]} onChange={(e) => setDone({ ...done, [i.key]: e.target.checked })} />
            {i.label}
          </label>
        ))}
        <label>Anomalie{missing && u.checklist.length > 0 ? " (obbligatorio se manca qualcosa)" : " (facoltativo)"}
          <input value={anomalies} onChange={(e) => setAnomalies(e.target.value)} maxLength={500} required={missing} />
        </label>
        <button className="btn" disabled={disabled}>Camera completata</button>
      </form>
    </details>
  );
}
