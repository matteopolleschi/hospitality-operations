"use client";

import { DragEvent, useCallback, useEffect, useMemo, useState } from "react";
import { all, message, post, Row } from "@/lib/api";
import { day, hours, isoDay, label, time } from "@/lib/format";
import { Badge, FormDialog, Table } from "./ui";

/** Week plan: people × days. Drop a shift on a person to assign it; the server
 *  checks every rule. The same actions are available from the shift dialog. */
export function Calendar() {
  const [monday, setMonday] = useState(() => { const d = new Date(); return isoDay(-((d.getDay() + 6) % 7), d); });
  const [site, setSite] = useState("");
  const [data, setData] = useState<{ sites: Row[]; workers: Row[]; shifts: Row[] } | null>(null);
  const [notice, setNotice] = useState<{ kind: "ok" | "error"; text: string } | null>(null);
  const [move, setMove] = useState<{ shift: Row; worker: Row } | null>(null);
  const [open, setOpen] = useState<Row | null>(null);
  const [creating, setCreating] = useState(false);
  const [planning, setPlanning] = useState(false);
  const [run, setRun] = useState<Row | null>(null);
  const days = useMemo(() => Array.from({ length: 7 }, (_, i) => isoDay(i, new Date(`${monday}T12:00:00`))), [monday]);

  const load = useCallback(async () => {
    try {
      const [sites, workers, shifts] = await Promise.all([
        all("sites"), all("workers"), all(`shifts?date_from=${days[0]}&date_to=${days[6]}${site ? `&site_id=${site}` : ""}`)]);
      setData({ sites, workers: workers.filter((w) => w.active), shifts: shifts.filter((s) => s.status === "planned") });
    } catch (e) {
      setNotice({ kind: "error", text: message(e) });
    }
  }, [days, site]);
  useEffect(() => { void load(); }, [load]);

  const siteOf = (s: Row) => data?.sites.find((x) => x.id === s.site);
  const span = (s: Row) => `${time(s.starts_at, siteOf(s)?.timezone)}–${time(s.ends_at, siteOf(s)?.timezone)}`;
  const nameOf = (id: string) => data?.workers.find((w) => w.id === id)?.display_name ?? "?";

  async function assign(shift: Row, worker: Row, reason?: string) {
    const a = shift.active_assignment;
    await (a ? post(`assignments/${a.id}/replace`, { version: a.version, worker_id: worker.id, reason }) : post("assignments", { shift: shift.id, worker: worker.id }));
    setNotice({ kind: "ok", text: `Turno assegnato: ${worker.display_name}` });
    await load();
  }

  function drop(e: DragEvent, worker: Row) {
    e.preventDefault();
    const shift = data?.shifts.find((s) => s.id === e.dataTransfer.getData("text/plain"));
    if (!shift || shift.active_assignment?.worker_id === worker.id) return;
    if (shift.active_assignment) setMove({ shift, worker });
    else assign(shift, worker).catch((err) => setNotice({ kind: "error", text: message(err) }));
  }

  const chip = (s: Row) => {
    const status = s.active_assignment?.status;
    return (
      <button key={s.id} className={`shift ${status ?? "uncovered"}`} draggable={!status || ["offered", "confirmed"].includes(status)}
              onDragStart={(e) => e.dataTransfer.setData("text/plain", s.id)} onClick={() => setOpen(s)}>
        <strong>{span(s)}</strong><span>{siteOf(s)?.name}</span><span>{status ? label(status) : "Scoperto"}</span>
      </button>
    );
  };
  const shiftWeek = (n: number) => setMonday(isoDay(n * 7, new Date(`${monday}T12:00:00`)));

  return (
    <section>
      <div className="head"><h1>Calendario turni</h1>
        <div className="actions"><button className="btn" onClick={() => setPlanning(true)}>Pianifica un giorno</button><button className="btn ghost" onClick={() => setCreating(true)}>Nuovo turno</button></div></div>
      <div className="actions">
        <button className="btn small ghost" onClick={() => shiftWeek(-1)}>← Precedente</button>
        <strong>{day(days[0])} – {day(days[6])}</strong>
        <button className="btn small ghost" onClick={() => shiftWeek(1)}>Successiva →</button>
        <label className="inline">Struttura<select value={site} onChange={(e) => setSite(e.target.value)}><option value="">Tutte</option>{data?.sites.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}</select></label>
      </div>
      {notice && <p className={`alert ${notice.kind}`} role={notice.kind === "error" ? "alert" : "status"}>{notice.text}</p>}
      {!data ? <p className="muted">Caricamento…</p> : (
        <div className="scroll">
          <table className="calendar">
            <thead><tr><th>Persona</th>{days.map((d) => <th key={d}>{new Date(`${d}T12:00:00`).toLocaleDateString("it-IT", { weekday: "short", day: "numeric", month: "short" })}</th>)}</tr></thead>
            <tbody>
              <tr className="open"><th scope="row">Da coprire</th>{days.map((d) => <td key={d}>{data.shifts.filter((s) => s.service_date === d && !s.active_assignment).map(chip)}</td>)}</tr>
              {data.workers.map((w) => (
                <tr key={w.id} onDragOver={(e) => e.preventDefault()} onDrop={(e) => drop(e, w)}>
                  <th scope="row">{w.display_name}{w.qualifications.some((q: Row) => q.expires_on && q.expires_on < days[6]) && <small className="danger-text"> formazione scaduta o in scadenza</small>}</th>
                  {days.map((d) => <td key={d}>{data.shifts.filter((s) => s.service_date === d && s.active_assignment?.worker_id === w.id).map(chip)}</td>)}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <p className="muted">Trascina un turno su una persona, oppure aprilo per assegnarlo. Sovrapposizioni, riposi, limiti e formazione vengono controllati dal server.</p>

      {move && <FormDialog title={`Riassegna a ${move.worker.display_name}`} fields={[{ name: "reason", label: "Motivo", type: "textarea" }]} onClose={() => setMove(null)} onSubmit={(v) => assign(move.shift, move.worker, v.reason)} />}
      {open && data && (
        <FormDialog title={`Turno ${span(open)}`} submitLabel={open.active_assignment ? "Riassegna" : "Assegna"} onClose={() => setOpen(null)}
          fields={[{ name: "worker", label: "Persona", type: "select", options: data.workers.map((w) => [w.id, `${w.display_name} · ${w.hr_code}`]) }, ...(open.active_assignment ? [{ name: "reason", label: "Motivo", type: "textarea" as const }] : [])]}
          onSubmit={(v) => assign(open, data.workers.find((w) => w.id === v.worker)!, v.reason)}>
          <p>{day(open.service_date)} · {siteOf(open)?.name}{open.active_assignment && <> · {nameOf(open.active_assignment.worker_id)} <Badge value={open.active_assignment.status} /></>}</p>
          {open.allocations.length > 0 && <p className="muted">{open.allocations.map((a: Row) => `${a.service_code}: ${hours(a.minutes)}`).join(", ")}</p>}
        </FormDialog>
      )}
      {creating && data && (
        <FormDialog title="Nuovo turno" onClose={() => setCreating(false)} fields={[
          { name: "site", label: "Struttura", type: "select", initial: site, options: data.sites.map((s) => [s.id, s.name]) },
          { name: "starts_at", label: "Inizio", type: "datetime-local" }, { name: "ends_at", label: "Fine", type: "datetime-local" }, { name: "notes", label: "Note", required: false }]}
          onSubmit={async (v) => { await post("shifts", { ...v, starts_at: new Date(v.starts_at).toISOString(), ends_at: new Date(v.ends_at).toISOString() }); await load(); }} />
      )}
      {planning && data && (
        <FormDialog title="Pianifica un giorno" submitLabel="Calcola proposta" onClose={() => setPlanning(false)} fields={[
          { name: "site_id", label: "Struttura", type: "select", initial: site, options: data.sites.map((s) => [s.id, s.name]) }, { name: "service_date", label: "Data", type: "date", initial: isoDay(2) }]}
          onSubmit={async (v) => setRun(await post("planning/runs", v))}><p>La proposta usa gli ordini accettati e le persone disponibili e idonee.</p></FormDialog>
      )}
      {run && (
        <article className="card stack" aria-label="Proposta di pianificazione">
          <div className="head"><h2>Proposta per il {day(run.service_date)}</h2><Badge value={run.status} /></div>
          <p>Lavoro richiesto {hours(run.demand_minutes)}, coperto {hours(run.planned_minutes)}{run.gap_minutes > 0 && <strong className="danger-text">, scoperto {hours(run.gap_minutes)}</strong>}.</p>
          <Table rows={run.items} columns={[{ title: "Persona", cell: (i) => i.worker_name }, { title: "Turno", cell: (i) => `${time(i.starts_at)}–${time(i.ends_at)}` }, { title: "Durata", cell: (i) => hours(i.minutes), numeric: true }]} />
          {run.excluded_workers.length > 0 && <p className="muted">Non idonei: {run.excluded_workers.map((x: Row) => `${nameOf(x.worker_id)} (${x.reason})`).join(", ")}</p>}
          <div className="actions">
            {run.status === "proposed" && <button className="btn" disabled={!run.approvable} onClick={() => post(`planning/runs/${run.id}/approve`, { version: run.version }).then(async () => { setRun(null); setNotice({ kind: "ok", text: "Piano applicato: turni creati." }); await load(); }).catch((e) => setNotice({ kind: "error", text: message(e) }))}>Approva e crea i turni</button>}
            <button className="btn ghost" onClick={() => setRun(null)}>Chiudi</button>
          </div>
        </article>
      )}
    </section>
  );
}
