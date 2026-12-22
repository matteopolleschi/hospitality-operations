"use client";

import { useEffect, useMemo, useState } from "react";
import { get, post, Session } from "@/lib/api";
import { SECTIONS } from "@/lib/sections";
import { Calendar } from "./Calendar";
import { Login, SecondFactor } from "./Login";
import { Orders } from "./Orders";
import { Cash, Dashboard, Profitability } from "./Reports";
import { SectionView } from "./SectionView";

type Page = { key: string; title: string; group: string; roles: string[] };
const STAFF = ["admin", "coordinator", "team_lead", "sales", "hr", "finance"];
const PAGES: Page[] = [
  { key: "home", title: "Oggi", group: "Operatività", roles: STAFF },
  { key: "orders", title: "Ordini", group: "Operatività", roles: ["admin", "coordinator", "hotel", "sales", "finance"] },
  { key: "calendar", title: "Calendario turni", group: "Operatività", roles: ["admin", "coordinator"] },
  ...SECTIONS,
  { key: "profit", title: "Margini", group: "Amministrazione", roles: ["admin", "finance"] },
  { key: "cash", title: "Cassa e crediti", group: "Amministrazione", roles: ["admin", "finance"] },
];

export function Console() {
  const [session, setSession] = useState<Session | null | undefined>(undefined);
  const [current, setCurrent] = useState("");
  useEffect(() => {
    get("auth/csrf").then(() => get<Session & { id: string }>("auth/session")).then(setSession).catch(() => setSession(null));
    const read = () => setCurrent(window.location.hash.slice(1));
    read();
    window.addEventListener("hashchange", read);
    return () => window.removeEventListener("hashchange", read);
  }, []);
  const pages = useMemo(() => PAGES.filter((p) => p.roles.some((r) => session?.roles.includes(r))), [session]);

  if (session === undefined) return <main className="center"><p className="muted">Caricamento…</p></main>;
  if (session === null) return <Login onDone={setSession} />;
  if (session.mfa !== "ok") return <SecondFactor mode={session.mfa} onDone={setSession} />;

  const logout = () => post("auth/logout").finally(() => { window.location.hash = ""; setSession(null); });
  if (pages.length === 0)
    return <main className="center"><div className="card stack"><p>Per i tuoi turni usa l&apos;<a href="/app/">app del personale</a>.</p><button className="btn ghost" onClick={logout}>Esci</button></div></main>;

  const page = pages.find((p) => p.key === current) ?? pages[0];
  const section = SECTIONS.find((s) => s.key === page.key);
  const go = (key: string) => { window.location.hash = key; };

  return (
    <div className="layout">
      <nav aria-label="Sezioni">
        <p className="brand">Daphne</p>
        {[...new Set(pages.map((p) => p.group))].map((g) => (
          <div key={g}><h2>{g}</h2>{pages.filter((p) => p.group === g).map((p) => <a key={p.key} href={`#${p.key}`} aria-current={p === page ? "page" : undefined}>{p.title}</a>)}</div>
        ))}
        <div className="user"><span>{session.username}</span><button className="btn small ghost" onClick={logout}>Esci</button></div>
      </nav>
      <main>
        {page.key === "home" && <Dashboard go={go} visible={(k) => pages.some((p) => p.key === k)} />}
        {page.key === "orders" && <Orders roles={session.roles} />}
        {page.key === "calendar" && <Calendar />}
        {page.key === "profit" && <Profitability />}
        {page.key === "cash" && <Cash />}
        {section && <SectionView key={section.key} section={section} roles={session.roles} />}
      </main>
    </div>
  );
}
