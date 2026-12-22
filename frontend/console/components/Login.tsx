"use client";

import { FormEvent, useEffect, useState } from "react";
import { get, message, post, Session } from "@/lib/api";

export function Login({ onDone }: { onDone: (s: Session) => void }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");

  async function submit(e: FormEvent) {
    e.preventDefault();
    setError("");
    try {
      await get("auth/csrf");
      onDone(await post<Session>("auth/login", { username, password }));
    } catch (err) {
      setError(message(err));
    }
  }

  return (
    <main className="center">
      <form className="card stack" onSubmit={submit}>
        <h1>Console Daphne</h1>
        <label>Utente<input autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} required /></label>
        <label>Password<input type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} required /></label>
        {error && <p className="alert error" role="alert">{error}</p>}
        <button className="btn">Accedi</button>
      </form>
    </main>
  );
}

/** Second factor for admin, finance and HR. */
export function SecondFactor({ mode, onDone }: { mode: "setup" | "verify"; onDone: (s: Session) => void }) {
  const [device, setDevice] = useState<{ secret: string; otpauth_url: string } | null>(null);
  const [code, setCode] = useState("");
  const [error, setError] = useState("");
  const [done, setDone] = useState<Session | null>(null);

  useEffect(() => {
    if (mode === "setup") post<{ secret: string; otpauth_url: string }>("auth/mfa/setup").then(setDevice).catch((e) => setError(message(e)));
  }, [mode]);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setError("");
    try {
      const session = await post<Session>("auth/mfa/verify", { code });
      if (session.recovery_codes) setDone(session);
      else onDone(session);
    } catch (err) {
      setError(message(err));
    }
  }

  if (done)
    return (
      <main className="center">
        <div className="card stack">
          <h1>Codici di recupero</h1>
          <p>Conservali in un posto sicuro: ognuno funziona una volta sola, se perdi il telefono. Non verranno mostrati di nuovo.</p>
          <pre>{done.recovery_codes?.join("\n")}</pre>
          <button className="btn" onClick={() => onDone(done)}>Li ho salvati</button>
        </div>
      </main>
    );
  return (
    <main className="center">
      <form className="card stack" onSubmit={submit}>
        <h1>Verifica in due passaggi</h1>
        {mode === "setup" && device && (
          <>
            <p>Aggiungi l&apos;account a un&apos;app di autenticazione: <a href={device.otpauth_url}>apri l&apos;app</a> oppure inserisci questa chiave.</p>
            <pre>{device.secret.match(/.{1,4}/g)?.join(" ")}</pre>
          </>
        )}
        <label>Codice a 6 cifre{mode === "verify" && " o di recupero"}
          <input autoComplete="one-time-code" value={code} onChange={(e) => setCode(e.target.value)} required autoFocus />
        </label>
        {error && <p className="alert error" role="alert">{error}</p>}
        <button className="btn">Verifica</button>
      </form>
    </main>
  );
}
