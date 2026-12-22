# Deploying on Cloudflare (Python Workers + D1 + R2)

The same codebase runs in two topologies:

| | Database | Documents | Runtime |
|---|---|---|---|
| **A. Cloudflare-native** | D1 (binding `DB`) | R2 (binding `DOCUMENTS`) | Python Worker via [`django-cf`](https://github.com/cloudflare/workers-py/tree/main/packages/django-cf) |
| **B. Server** | PostgreSQL (`DATABASE_URL`) | R2 via S3 API (`DOCUMENT_STORAGE=r2-s3`) or local disk | gunicorn / container |

The settings pick the topology from environment variables (`HOSPITALITY_RUNTIME`, `DB_ENGINE`, `DOCUMENT_STORAGE`).

## A. Python Worker + D1 + R2

Requirements: a **Workers Paid** plan (Django's boot exceeds the free CPU budget), Node 22+, Python 3.12+ and `uv` ≥ 0.13.4.

```bash
npm install
npx wrangler d1 create hospitality-operations          # copy database_id into wrangler.jsonc
npx wrangler r2 bucket create hospitality-documents
```

In `wrangler.jsonc`, replace `REPLACE_WITH_D1_DATABASE_ID` and `REPLACE_WITH_SUBDOMAIN`. Then set the secrets:

```bash
uv run pywrangler secret put DJANGO_SECRET_KEY
uv run pywrangler secret put OPS_TOKEN        # long random token for /ops/* and the cron jobs
uv run pywrangler secret put MFA_KEY          # long random key; changing it resets every second factor
```

Deploy. This vendors the Python dependencies from `pyproject.toml` and collects static files into `./staticfiles`, which Workers Static Assets serves:

```bash
npm run deploy
```

`npm run build:assets` also builds the worker PWA (`/app/`) and the console (`/console/`).

There is no shell on Workers, so migrations and the first admin go through token-protected endpoints. Both return 404 when `OPS_TOKEN` is unset.

```bash
WORKER_URL=https://<worker-url> OPS_TOKEN=... npm run ops:migrate
curl -X POST -H "Authorization: Bearer $OPS_TOKEN" -H "Content-Type: application/json" \
  -d '{"organization":"Daphne Solutions S.r.l.","username":"admin","password":"<strong password>"}' \
  https://<worker-url>/ops/bootstrap
```

D1 limits the queries of one Worker invocation and a new installation needs more than 1000, so `/ops/migrate` works in batches: `npm run ops:migrate` calls it until it answers `ok`. Run it after each deploy that adds migrations. `/ops/bootstrap` works only once.

Admin, finance and HR users set up a TOTP second factor at their first sign-in to `/console/`.

**Demo data** (never on an installation with real data): set the variable `ALLOW_DEMO_SEED=1`, then

```bash
curl -X POST -H "Authorization: Bearer $OPS_TOKEN" -d '{"password":"<at least 12 characters>"}' https://<worker-url>/ops/seed
```

**Periodic jobs** run every 5 minutes through the cron trigger in `wrangler.jsonc`, which uses `OPS_TOKEN`. Email is not sent from Workers (no SMTP); in-app notifications are.

### Local development on the Workers runtime

Create `.dev.vars` (git-ignored):

```
DJANGO_SECRET_KEY=local-dev-secret
OPS_TOKEN=local-ops-token
DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1
DJANGO_CSRF_TRUSTED_ORIGINS=http://localhost:8787
DJANGO_DEBUG=1
```

```bash
npm run sync && npm run dev      # Miniflare: local D1 + R2 in .wrangler/
```

### Documents in R2

- Uploads go through `POST /api/v1/documents` (multipart, field `file`). Allowed types are PDF, PNG/JPEG, TXT/CSV, XML, DOCX and XLSX, up to 20 MB by default (`DOCUMENT_MAX_BYTES`).
- Keys are `org/<organization>/documents/<uuid>/<sanitised name>`. The SHA-256 is stored with the metadata.
- The bucket is never public. `GET /api/v1/documents/{id}/download` checks authorisation, writes an audit event, then streams the object. With the S3 API (topology B) it redirects to a signed URL valid for 5 minutes instead.
- Hotel users can download only documents attached to their own contracts.

### What D1 changes, and how the code copes

D1 has **no interactive transactions**: each statement commits on its own, so `transaction.atomic` cannot roll anything back, and `SELECT … FOR UPDATE` does not exist. The services are written to stay correct anyway:

| Concern | PostgreSQL | D1 |
|---|---|---|
| Concurrent edits of an aggregate | `SELECT … FOR UPDATE` | Compare-and-swap on `version` at the first write (`apps/core/db.py`: `lock_row` / `claim`); the loser gets `409 VERSION_CONFLICT` |
| Failed validation | rolled back | Every check runs **before** the first write, so a rejected command writes nothing and keeps the version |
| Idempotency-Key | unique row inserted in the transaction (duplicates wait) | Placeholder row: a concurrent duplicate gets `409 IDEMPOTENCY_IN_PROGRESS`; failed commands release the key |
| Outbox delivery | — | Leases claimed with an atomic `UPDATE` (same code on both) |
| Audit immutability | PL/pgSQL trigger | SQLite triggers (`RAISE(ABORT)`), checked on local D1 |
| Overlapping shifts for one worker | `FOR UPDATE` on the worker's `ScheduleLock` + exclusion constraint (`btree_gist`) | 30-second lease on `ScheduleLock` (atomic `UPDATE`); a concurrent request gets `409 SCHEDULE_BUSY` |
| Billing and payroll batches | one transaction under a lock | a two-minute lease; the batch stays `building` until complete, and the next run removes an interrupted one |
| "Did my UPDATE win?" | row count 1 | D1 counts index entries too: code must use `db.changed()`, never compare with 1 |
| Applying a planning run | single transaction | resumable: the run is `applying` until done, and re-approving completes the missing items (`Shift.planning_item` is unique) |

**Residual risks on D1. Read these before choosing it for production:**

1. **Crashes in multi-write commands.** If the Worker dies partway through a command that writes several rows (for example accepting a quote creates a draft contract and its rate lines), the earlier rows stay. Nothing can undo them.
2. **Cross-aggregate invariants.** Checks such as "no two contracts in force for the same site" are serialised by claiming the site row. Invariants that span unrelated rows have no database-level guarantee.
3. **Billing and payroll.** Double billing is prevented by a unique index, and interrupted batches are cleaned up. Other multi-step financial commands (approving an invoice, matching a payment) have only the protection of point 1.
4. **Platform limits.** D1 caps the number of queries per Worker invocation and the database size (check Cloudflare's current limits). django-cf also caps bound parameters per query at 100.

**Recommendation:** use D1 for the pilot. Before real invoicing, prefer topology B (PostgreSQL), which also adds row-level security.

The test suite runs on all three engines in CI (`postgres`, `sqlite`, `d1-emulation`). The emulation backend (`apps/core/db_backends/d1_emulation`) is SQLite in true autocommit, with savepoints disabled and `FOR UPDATE` emitted (it fails, as on D1). Any code that still relies on transactions or row locks therefore breaks in CI.

## B. Server deployment with R2 for documents

```bash
pip install -r backend/requirements.txt -r backend/requirements-r2.txt
export DATABASE_URL=postgres://...
export DOCUMENT_STORAGE=r2-s3 R2_ACCOUNT_ID=... R2_BUCKET=hospitality-documents \
       R2_ACCESS_KEY_ID=... R2_SECRET_ACCESS_KEY=...
```

Create an R2 API token restricted to the bucket, with Object Read & Write permissions.
