// Builds both static frontends in parallel into ./staticfiles (served by Workers Static Assets).
import { exec } from "node:child_process";
import { cpSync, rmSync } from "node:fs";
import { promisify } from "node:util";

const run = promisify(exec);
const apps = { "worker-app": "app", console: "console" };

await Promise.all(Object.entries(apps).map(async ([folder, target]) => {
  const cwd = `frontend/${folder}`;
  await run("npm ci --no-audit --no-fund", { cwd });
  await run("npm run build", { cwd, maxBuffer: 1 << 26 });
  rmSync(`staticfiles/${target}`, { recursive: true, force: true });
  cpSync(`${cwd}/out`, `staticfiles/${target}`, { recursive: true });
  console.log(`${folder} -> staticfiles/${target}`);
}));
