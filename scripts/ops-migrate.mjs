// Applies the migrations of a deployed Worker, in as many calls as it takes.
// Usage: WORKER_URL=https://... OPS_TOKEN=... npm run ops:migrate
const { WORKER_URL, OPS_TOKEN } = process.env;
if (!WORKER_URL || !OPS_TOKEN) throw new Error("Set WORKER_URL and OPS_TOKEN");

for (let call = 1; call <= 50; call++) {
  const res = await fetch(new URL("/ops/migrate", WORKER_URL), { method: "POST", headers: { Authorization: `Bearer ${OPS_TOKEN}` } });
  if (!res.ok) throw new Error(`HTTP ${res.status}: ${(await res.text()).slice(0, 500)}`);
  const { status, applied, remaining } = await res.json();
  console.log(`call ${call}: ${status}, applied ${applied.length}, remaining ${remaining}`);
  if (status === "ok") process.exit(0);
}
throw new Error("Migrations did not finish");
