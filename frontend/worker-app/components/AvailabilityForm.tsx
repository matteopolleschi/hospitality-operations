"use client";

import { FormEvent, useState } from "react";
import { localInputToIso } from "@/lib/format";

export function AvailabilityForm({ disabled, onSubmit }: { disabled: boolean; onSubmit: (s: string, e: string) => void }) {
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const invalid = !!start && !!end && end <= start;

  function submit(e: FormEvent) {
    e.preventDefault();
    if (!invalid) onSubmit(localInputToIso(start), localInputToIso(end));
  }

  return (
    <form className="card stack" onSubmit={submit} aria-label="Dichiara disponibilità">
      <h2>Dichiara disponibilità</h2>
      <p className="muted">Indica quando puoi lavorare. Il coordinatore ti proporrà i turni.</p>
      <label>Dalle<input type="datetime-local" value={start} onChange={(e) => setStart(e.target.value)} required /></label>
      <label>Alle<input type="datetime-local" value={end} onChange={(e) => setEnd(e.target.value)} required /></label>
      {invalid && <p className="alert error" role="alert">La fine deve essere dopo l&apos;inizio.</p>}
      <button className="btn" disabled={disabled || invalid}>Invia</button>
    </form>
  );
}
