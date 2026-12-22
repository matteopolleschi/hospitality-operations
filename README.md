# Hospitality Operations Platform

ERP for hotel-services outsourcing (Daphne Solutions), built from
[`specifiche_software_hospitality.md`](specifiche_software_hospitality.md).
It is a modular monolith: Django 5.2, Django REST Framework and PostgreSQL. It can also be deployed on **Cloudflare Python Workers with D1 as the database and R2 for documents**. See [docs/deploy-cloudflare.md](docs/deploy-cloudflare.md).

Implemented: **Sprints 1 to 4** of the roadmap (§13) and part of the Sprint 5 hardening. What is still open is listed at the end.

## Quick start

```bash
docker compose up -d db                 # or any PostgreSQL 16 (see DATABASE_URL)
cd backend
pip install -r requirements-dev.txt
python manage.py migrate
python manage.py seed_demo              # demo org, one user per role: demo_<role>
python manage.py runserver
```

- API: `http://localhost:8000/api/v1/` (log in via `/api-auth/login/`)
- OpenAPI: `/api/v1/schema/`, Swagger UI: `/api/v1/docs/`
- Console (back office and hotel portal): `http://localhost:8000/console/`. Worker app: `http://localhost:8000/app/`. Build each one first with `npm ci && npm run build` in `frontend/console` and `frontend/worker-app`.
- Demo users: `demo_<role>`, password printed by `seed_demo`. Run the server with `DJANGO_DEBUG=1` locally.
- Periodic jobs: `python manage.py run_jobs`, every 5 minutes (recurring orders, reminders, overdue invoices, notifications). On Cloudflare a cron trigger does it.
- Tests: `python -m pytest -n auto`. In CI, PostgreSQL also runs with `TEST_REAL_TRANSACTIONS=1`, i.e. without a transaction around each test, as in production.
- Backup: `scripts/backup.sh` (encrypted) and `scripts/restore.sh` (only into an empty database).

`DATABASE_URL` defaults to `postgres://hospitality:hospitality@localhost:5432/hospitality`.

| Variable | Values |
|---|---|
| `DB_ENGINE` | `postgres` (default), `sqlite`, `d1` (Cloudflare binding), `d1-emulation` (tests) |
| `DOCUMENT_STORAGE` | `local` (default), `r2-binding` (Workers), `r2-s3` (R2 via S3 API), `memory` |
| `HOSPITALITY_RUNTIME` | `server` (default) or `cloudflare` |
| `DJANGO_SECRET_KEY`, `MFA_KEY` | Secrets. Changing `MFA_KEY` (default: the secret key) makes everyone enrol their second factor again |
| `MFA_ENFORCED` | On unless `DJANGO_DEBUG=1`: TOTP for admin, finance and HR |
| `INVOICING_PROVIDER` | `manual` (default) or `sandbox` (only with `DJANGO_DEBUG=1`) |
| `INVOICING_WEBHOOK_SECRET` | Enables the signed provider webhook |
| `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `DEFAULT_FROM_EMAIL`, `PUBLIC_URL` | Email notifications over SMTP (servers only) |
| `SENTRY_DSN` | Error monitoring, if `sentry-sdk` is installed |

The application's database user must not be a PostgreSQL superuser: superusers bypass row-level security.

Cloudflare: `npm install && npm run dev` runs the Worker locally (Miniflare D1 and R2); `npm run deploy` publishes it.

## Layout

| App | Responsibility |
|---|---|
| `apps.core` | Organization (tenant), UUID/UTC base models, append-only `AuditEvent` (+ PostgreSQL trigger), `OutboxEvent`, `IdempotencyRecord`, `Document`, error contract, correlation id, state machines, DST-safe time helpers |
| `apps.access` | Roles (§2), `Membership` (user/org/role, hotel → client + optional sites), `Actor`, deny-by-default per-action permissions, row scoping |
| `apps.crm` | Client, Site, Lead (+ stage history), Quote/QuoteLine with revisions |
| `apps.catalog` | Service catalog, variants, SLA |
| `apps.contracts` | Contract, ContractVersion, attachments, RateCardLine, rate resolution, activation and amendments |
| `apps.orders` | ServiceOrder/OrderLine, lifecycle, cutoff, change requests with penalties |
| `apps.workforce` | HR file (worker, employment contract, cost versions, qualifications), availability and absences, HR-validated work rulesets, derogations, rules engine, rule-check decision log |
| `apps.planning` | Capacity estimate (PLN-01), shifts, assignments (§5 shift state machine), call notices, replacement tasks, planning runs (greedy scheduler) and the worker self-service API |
| `apps.attendance` | Check-in/out events, timesheets with append-only revisions, site codes |
| `apps.quality` | Work units, versioned checklists, inspections, delivery, acceptance, disputes, incidents |
| `apps.finance` | Cost ledger, payroll export, VAT rules, invoices and credit notes, invoicing adapters, payments, reports |
| `apps.notifications` | In-app and email notifications from the outbox, periodic jobs |
| `frontend/worker-app` | Worker PWA at `/app/`: agenda, check-in/out with an offline queue, room checklists, availability, absences, incidents |
| `frontend/console` | Back office and hotel portal at `/console/`: sections by role, drag-and-drop shift calendar, planning, reports |

Concurrency goes through `apps.core.db` (`lock_row` / `claim`). On PostgreSQL that means row locks; on D1, which has no transactions, it means a compare-and-swap on `version`.

## Implemented spec items

| ID | Status | Notes |
|---|---|---|
| CRM-01 | ✅ | Leads need a site and a volume to be qualified; stage history and audit are kept |
| CRM-02 | ✅ | Lines freeze on `send` (standard minutes snapshotted). `revise` creates revision+1 and marks the old quote `superseded` |
| CTR-01 | ✅ | Activation requires approval, `valid_from`, a Daphne owner, a price list and an SLA attachment. Accepting a quote creates a **draft** contract only. Active versions are immutable; changes go through amendments |
| CTR-02 | ✅ | No overlapping rates per service/variant. Only one contract in force per site per date. The rate is resolved at the service date (variant first, then generic) |
| ORD-01 | ✅ | The hotel gives service, quantity, windows, priority and site. `worker_id`/`shift_id`/… return **403 `FORBIDDEN_FIELD`** and are audited |
| ORD-02 | ✅ | Before cutoff, changes apply immediately. After cutoff they need a reason and a coordinator decision; the contract penalty % applies to reductions |
| PLN-01 | ✅ | Standard minutes × quantity + buffer + transfers vs. available minutes. A gap is reported as a status, not an error |
| AUD-01 | ✅ | Each record holds actor, roles, event, object, reason, correlation id and data. Append-only at both app and DB level |
| §8 API | ✅ partial | Versioning via `If-Match` or a `version` field (409 `VERSION_CONFLICT`, 428 if missing). `Idempotency-Key` on commands, cursor pagination, errors as `{code, detail, fields, correlation_id}` |

Acceptance tests from §12 that are covered: hotel A cannot read hotel B's order (404); a hotel trying to assign a worker gets a 403 and an audit event; DST durations are computed on UTC.

### Sprint 2

| ID | Status | Notes |
|---|---|---|
| HR-01 | ✅ | Worker file. HR sees everything; coordinators get an operational view without contacts, contracts or costs; costs are visible to HR and Finance only. Health data is limited to a fitness status. Absence reasons are visible to HR only |
| HR-02 | ✅ | Rulesets (daily/weekly limits, 11h rest, consecutive days, minimum shift length) must be **validated by HR with a professional reference** before use, and become immutable once validated. Derogations: HR only, and only for rules the ruleset marks as derogable. Every evaluation is stored as a `RuleCheck`, including failed ones |
| PLN-02 | ✅ | Only Daphne staff create shifts and assignments. Overlaps, rest, limits, expired training, absences and declared unavailability block an assignment. Changes to one worker's schedule are serialised (row lock on PostgreSQL plus an exclusion constraint; a lease on D1) |
| PLN-03 | ✅ | Intermittent (on-call) contracts: the worker must confirm, HR records the preventive communication with its receipt, and the shift cannot start without it (`CALL_NOTICE_REQUIRED`). Cancelling a call that had a notice queues an "annul the communication" task for HR |
| PLN-04 | ✅ | Absences, declines and no-shows create replacement tasks. Team leads propose, coordinators replace. The old assignment stays as `replaced` and is linked to the new one |
| WRK-01 | ✅ | `/api/v1/me/...` and the PWA: the worker sees only their own shifts and tasks, with no prices. A shift can be declined only if the contract allows it |
| §7 planning | ✅ | `POST /planning/runs` builds a deterministic greedy proposal (deadline → priority; prefers workers already in the plan, then site continuity, then cost). Uncovered demand makes the run non-approvable (`CAPACITY_GAP`). Coordinators can reassign items (a reason is required). Approval creates shifts and assignments and marks orders as planned; on D1 an interrupted approval can be re-run to finish |

§12 tests covered in Sprint 2:
- Concurrent overlapping assignments: only one wins. Tested with threads on PostgreSQL and with parallel requests on the Worker with D1.
- An on-call worker without the required notice is blocked before starting.
- Expired training blocks the assignment.
- DST: a 22:00→06:00 night counts as 7h in spring and 9h in autumn (this test caught a wall-clock arithmetic bug).

### Sprints 3 and 4

| ID | Status | Notes |
|---|---|---|
| ORD-01 | ✅ | Recurring orders: created up to 14 days ahead, one per day, and they stop on request |
| WRK-02 | ✅ | Server time; optional site code (QR). Offline events keep their `event_uuid`, are recorded once and stay unverified until a coordinator approves them. Corrections add a revision |
| QA-01/02 | ✅ | The checklist used is stored with each execution. A failed inspection sends the room back. Nobody inspects their own work |
| QA-03 | ✅ | Accepted + rejected must equal delivered. An open dispute stops the order from becoming billable |
| PAY-01 | ✅ | CSV by code, only approved hours, HR approval before the consultant can see it. Later corrections go out as differences. The mapping must be validated by HR |
| FIN-01 | ✅ | Approved minutes × the cost valid that day; fixed costs allocated separately with a declared driver |
| FIN-02 | ✅ | Accepted quantities, late-change penalties and the monthly minimum as a differential line. A database constraint lets each result be billed once. VAT codes must be validated first |
| FIN-03 | ✅ adapter | The state is saved before the provider is called; a timeout goes to `reconciling` and is looked up, never resent. **No real provider is connected**: with `manual`, Finance issues the document elsewhere and records its number |
| FIN-04 | ✅ | Partial payments, credit notes on the original lines, aging, duplicate-proof bank import |
| REP-01/02 | ✅ | Profitability by site; 13-week cash forecast with its assumptions shown |
| §11 | ✅ partial | TOTP with recovery codes, row-level security on every tenant table, encrypted backup with a tested restore |

All the §12 acceptance tests are automated, except the backup restore, which is run with the scripts above.

Users are managed through `POST /api/v1/users` (admin only). The PWA signs in with `POST /api/v1/auth/login`, which is session-based, CSRF-protected, rate-limited and audited.

## Deviations and decisions (to confirm)

- **Contract activation endpoint**: `POST /api/v1/contract-versions/{id}/activate`, not `/contracts/{id}/activate`, because a contract has several versions once it is amended. The same applies to `approve`, `suspend`, `resume`, `end` and `rate-lines`.
- **Quote status `superseded`**: added to the §5 state machine so a revised quote can no longer be accepted.
- **`POST /orders`** submits the order immediately by default. Send `"submit": false` to keep a draft, then `POST /orders/{id}/submit`.
- **Cutoff** = local midnight of the service day (site timezone) minus `cutoff_hours` from the contract version.
- **Amendment activation** closes the previous version: its `valid_to` becomes the day before the new start. This change is audited.
- **VAT rules** are stored as opaque codes (`vat_rule`). They are not inferred from the service name (§10); validating them is part of FIN-02.

- **Payroll precedence**: each minute gets one code, in the order overtime, holiday, night, ordinary. To confirm with the payroll consultant.
- **Tacit acceptance** of results is not applied: the hotel or a coordinator must confirm (§14 leaves the policy open).
- **PMS import** is a CSV with `room_ref`, `service_code`, `variant`. Files with any other column are refused, so that guest data never gets in.
- **Absence changes after an export** (an exported absence that is later cancelled) are not sent as a correction: tell the consultant.

## Not yet implemented

- **Needs a decision or a contract (§14):** a real invoicing/SDI provider, the payroll consultant's own format, PMS adapters, CCNL and on-call rules, VAT rates, retention periods. The shipped values are placeholders that a professional must validate.
- **OIDC login**, mobile push, and email from Cloudflare (Workers have no SMTP: in-app notifications work there).
- **OR-Tools** scheduling: the spec makes it conditional on volumes.
- **Sprint 5:** user acceptance testing, load testing against the p95 target, a security review, GDPR documents, French and English translations, a WCAG audit.
