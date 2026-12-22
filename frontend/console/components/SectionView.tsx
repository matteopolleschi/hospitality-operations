"use client";

import { useState } from "react";
import { message, Row } from "@/lib/api";
import { label } from "@/lib/format";
import { Action, Section } from "@/lib/sections";
import { FormDialog, Table, useList } from "./ui";

export function SectionView({ section, roles }: { section: Section; roles: string[] }) {
  const [filters, setFilters] = useState<Record<string, string>>(() => Object.fromEntries((section.filters ?? []).map((f) => [f.param, f.initial ?? ""])));
  const query = new URLSearchParams(Object.entries(filters).filter(([, v]) => v)).toString();
  const { rows, error, reload, more } = useList(section.path + (query ? `?${query}` : ""));
  const [open, setOpen] = useState<{ action: Action; row: Row } | "create" | null>(null);
  const can = (needed?: string[]) => !needed || needed.some((r) => roles.includes(r));

  return (
    <section>
      <div className="head">
        <h1>{section.title}</h1>
        {section.create && can(section.create.roles) && <button className="btn" onClick={() => setOpen("create")}>{section.create.label}</button>}
      </div>
      {section.note && <p className="muted">{section.note}</p>}
      {section.filters?.map((f) => (
        <label key={f.param} className="inline">{f.label}
          <select value={filters[f.param]} onChange={(e) => setFilters({ ...filters, [f.param]: e.target.value })}>
            <option value="">Tutti</option>
            {f.options.map((o) => <option key={o} value={o}>{label(o)}</option>)}
          </select>
        </label>
      ))}
      {error && <p className="alert error" role="alert">{error}</p>}
      <Table rows={rows} columns={section.columns} actions={section.actions && ((r) => section.actions?.filter((a) => can(a.roles) && (!a.when || a.when(r))).map((a) => (
        <button key={a.label} className={a.danger ? "btn small ghost danger-text" : "btn small ghost"} onClick={() => setOpen({ action: a, row: r })}>{a.label}</button>
      )))} />
      {more && <button className="btn ghost" onClick={() => more().catch((e) => alert(message(e)))}>Carica altri</button>}
      {open === "create" && section.create && (
        <FormDialog title={section.create.label} fields={section.create.fields} onClose={() => setOpen(null)}
          onSubmit={async (v) => { await section.create!.run(v); await reload(); }} />
      )}
      {open && open !== "create" && (
        <FormDialog title={open.action.label} danger={open.action.danger} onClose={() => setOpen(null)}
          fields={typeof open.action.fields === "function" ? open.action.fields(open.row) : open.action.fields ?? []}
          onSubmit={async (v) => { await open.action.run(open.row, v); await reload(); }}>
          {open.action.text && <p>{open.action.text}</p>}
        </FormDialog>
      )}
    </section>
  );
}
