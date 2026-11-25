"use client";

import { FormEvent, useState } from "react";
import { localInputToIso } from "@/lib/format";

export function AbsenceForm({ disabled, onSubmit }: {
  disabled: boolean;
  onSubmit: (s: string, e: string, category: string) => void;
}) {
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [category, setCategory] = useState("sick");
  const invalid = !!start && !!end && end <= start;

  function submit(e: FormEvent) {
    e.preventDefault();
    if (!invalid) onSubmit(localInputToIso(start), localInputToIso(end), category);
  }

  return (
    <form className="card stack" onSubmit={submit} aria-label="Segnala assenza">
      <h2>Segnala assenza</h2>
      <p className="muted">Non indicare diagnosi o dettagli sanitari: HR ti contatterà se servono documenti.</p>
      <label>Tipo
        <select value={category} onChange={(e) => setCategory(e.target.value)}>
          <option value="sick">Malattia</option>
          <option value="vacation">Richiesta ferie</option>
          <option value="leave">Permesso</option>
          <option value="other">Altro</option>
        </select>
      </label>
      <label>Dal<input type="datetime-local" value={start} onChange={(e) => setStart(e.target.value)} required /></label>
      <label>Al<input type="datetime-local" value={end} onChange={(e) => setEnd(e.target.value)} required /></label>
      {invalid && <p className="alert error" role="alert">La fine deve essere dopo l&apos;inizio.</p>}
      <button className="btn" disabled={disabled || invalid}>Invia segnalazione</button>
    </form>
  );
}
