"use client";

import { FormEvent, ReactNode, useCallback, useEffect, useRef, useState } from "react";
import { all, get, message, Row } from "@/lib/api";
import { label, tone } from "@/lib/format";

export const Badge = ({ value }: { value?: string | null }) => <span className={`badge ${tone(value)}`}>{label(value)}</span>;

export type Field = {
  name: string;
  label: string;
  type?: "text" | "number" | "date" | "time" | "datetime-local" | "textarea" | "checkbox" | "select" | "file" | "password";
  options?: [string, string][];
  /** Options loaded from a list endpoint. */
  source?: { path: string; text: (r: Row) => string; value?: (r: Row) => string };
  required?: boolean;
  initial?: string | boolean;
  hint?: string;
};
export type Values = Record<string, any>; // eslint-disable-line @typescript-eslint/no-explicit-any

function FieldInput({ f, value, onChange }: { f: Field; value: Values[string]; onChange: (v: Values[string]) => void }) {
  const [options, setOptions] = useState<[string, string][]>(f.options ?? []);
  const path = f.source?.path;
  useEffect(() => {
    if (!f.source) return;
    const { path, text, value } = f.source;
    all(path).then((rows) => setOptions(rows.map((r) => [value ? value(r) : r.id, text(r)]))).catch(() => setOptions([]));
  }, [path]); // eslint-disable-line react-hooks/exhaustive-deps
  const required = f.required !== false;
  if (f.type === "checkbox")
    return <label className="check"><input type="checkbox" checked={!!value} onChange={(e) => onChange(e.target.checked)} />{f.label}</label>;
  return (
    <label>{f.label}{!required && " (facoltativo)"}
      {f.type === "select" ? (
        <select value={value ?? ""} required={required} onChange={(e) => onChange(e.target.value)}>
          <option value="">Scegli…</option>
          {options.map(([v, t]) => <option key={v} value={v}>{t}</option>)}
        </select>
      ) : f.type === "textarea" ? (
        <textarea rows={3} value={value ?? ""} required={required} onChange={(e) => onChange(e.target.value)} />
      ) : f.type === "file" ? (
        <input type="file" required={required} onChange={(e) => onChange(e.target.files?.[0])} />
      ) : (
        <input type={f.type ?? "text"} step={f.type === "number" ? "any" : undefined} value={value ?? ""} required={required}
               onChange={(e) => onChange(e.target.value)} />
      )}
      {f.hint && <small className="muted">{f.hint}</small>}
    </label>
  );
}

/** Modal form. Empty optional fields are left out of the submitted values. */
export function FormDialog({ title, fields, submitLabel = "Conferma", danger, children, onSubmit, onClose }: {
  title: string;
  fields: Field[];
  submitLabel?: string;
  danger?: boolean;
  children?: ReactNode;
  onSubmit: (v: Values) => Promise<unknown>;
  onClose: () => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const [values, setValues] = useState<Values>(() => Object.fromEntries(fields.map((f) => [f.name, f.initial ?? (f.type === "checkbox" ? false : "")])));
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => { ref.current?.showModal(); }, []);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      await onSubmit(Object.fromEntries(Object.entries(values).filter(([, v]) => v !== "" && v !== undefined)));
      onClose();
    } catch (err) {
      setError(message(err));
      setBusy(false);
    }
  }

  return (
    <dialog ref={ref} onClose={onClose} aria-label={title}>
      <form className="stack" onSubmit={submit}>
        <h2>{title}</h2>
        {children}
        {fields.map((f) => <FieldInput key={f.name} f={f} value={values[f.name]} onChange={(v) => setValues((old) => ({ ...old, [f.name]: v }))} />)}
        {error && <p className="alert error" role="alert">{error}</p>}
        <div className="actions">
          <button className={danger ? "btn danger" : "btn"} disabled={busy}>{busy ? "Attendi…" : submitLabel}</button>
          <button type="button" className="btn ghost" onClick={onClose}>Chiudi</button>
        </div>
      </form>
    </dialog>
  );
}

export function useList(path: string) {
  const [rows, setRows] = useState<Row[] | null>(null);
  const [next, setNext] = useState<string | null>(null);
  const [error, setError] = useState("");
  const reload = useCallback(async () => {
    try {
      const page = await get<{ results: Row[]; next?: string | null }>(path);
      setRows(page.results);
      setNext(page.next ?? null);
      setError("");
    } catch (e) {
      setRows([]);
      setError(message(e));
    }
  }, [path]);
  useEffect(() => { setRows(null); void reload(); }, [reload]);
  const more = useCallback(async () => {
    if (!next) return;
    const page = await get<{ results: Row[]; next?: string | null }>(next);
    setRows((old) => [...(old ?? []), ...page.results]);
    setNext(page.next ?? null);
  }, [next]);
  return { rows, error, reload, more: next ? more : null };
}

export type Column = { title: string; cell: (r: Row) => ReactNode; numeric?: boolean };

export function Table({ rows, columns, actions, empty = "Nessun elemento." }: {
  rows: Row[] | null;
  columns: Column[];
  actions?: (r: Row) => ReactNode;
  empty?: string;
}) {
  if (rows === null) return <p className="muted">Caricamento…</p>;
  if (rows.length === 0) return <p className="muted">{empty}</p>;
  return (
    <div className="scroll">
      <table>
        <thead><tr>{columns.map((c) => <th key={c.title} className={c.numeric ? "num" : ""}>{c.title}</th>)}{actions && <th><span className="sr">Azioni</span></th>}</tr></thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.id}>
              {columns.map((c) => <td key={c.title} className={c.numeric ? "num" : ""}>{c.cell(r)}</td>)}
              {actions && <td className="row-actions">{actions(r)}</td>}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
