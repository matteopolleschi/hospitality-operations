"use client";

import { FormEvent, useState } from "react";
import { MyAssignment } from "@/lib/api";
import { fmtDay } from "@/lib/format";

export function IncidentForm({ items, disabled, onSubmit }: {
  items: MyAssignment[];
  disabled: boolean;
  onSubmit: (assignment: string, category: string, description: string) => void;
}) {
  const [assignment, setAssignment] = useState(items[0]?.id ?? "");
  const [category, setCategory] = useState("equipment");
  const [description, setDescription] = useState("");
  if (items.length === 0) return <p className="muted">Puoi segnalare un problema quando hai un turno.</p>;

  function submit(e: FormEvent) {
    e.preventDefault();
    onSubmit(assignment, category, description);
    setDescription("");
  }

  return (
    <form className="card stack" onSubmit={submit} aria-label="Segnala un problema">
      <h2>Segnala un problema</h2>
      <p className="muted">In caso di emergenza chiama il 112. Non scrivere nomi di ospiti o dati sanitari.</p>
      <label>Turno
        <select value={assignment} onChange={(e) => setAssignment(e.target.value)}>
          {items.map((a) => <option key={a.id} value={a.id}>{fmtDay(a.starts_at, a.site_timezone)} · {a.site_name}</option>)}
        </select>
      </label>
      <label>Tipo
        <select value={category} onChange={(e) => setCategory(e.target.value)}>
          <option value="equipment">Attrezzatura</option>
          <option value="damage">Danno</option>
          <option value="safety">Sicurezza</option>
          <option value="other">Altro</option>
        </select>
      </label>
      <label>Descrizione<textarea value={description} onChange={(e) => setDescription(e.target.value)} rows={4} maxLength={1000} required /></label>
      <button className="btn" disabled={disabled}>Invia segnalazione</button>
    </form>
  );
}
