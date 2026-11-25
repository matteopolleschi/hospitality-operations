"use client";

import { FormEvent, useState } from "react";
import { api, errorMessage, Session } from "@/lib/api";

export function LoginForm({ onLogin }: { onLogin: (s: Session) => void }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api.csrf();
      onLogin(await api.login(username, password));
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="card stack" onSubmit={submit} aria-labelledby="login-title">
      <h1 id="login-title">Accedi</h1>
      <p className="muted">Personale Daphne Solutions</p>
      <label>Utente
        <input autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} required />
      </label>
      <label>Password
        <input type="password" autoComplete="current-password" value={password}
               onChange={(e) => setPassword(e.target.value)} required />
      </label>
      {error && <p className="alert error" role="alert">{error}</p>}
      <button className="btn" disabled={busy}>{busy ? "Accesso…" : "Entra"}</button>
    </form>
  );
}
