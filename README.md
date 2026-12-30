# Sterilink

Sterilink is a sterilisation scheduling and tracking system for hospital ENT (Ear, Nose and Throat) departments. It links scheduled operations to the sterilisation of the instruments and linen they need, plans autoclave batches so every operation has sterile equipment ready on time, and replans automatically when an autoclave fails or goes into maintenance.

Business rules that must never be broken, such as autoclave double-booking, overloaded batches or the wrong sterilisation process, are enforced by PostgreSQL itself, not only by application code.

---

## Features

- **Operation registration and planning.** Schedulers choose an existing patient or enter a new patient's name and ID, then choose the procedure and start time. An Earliest-Deadline-First planner books the equipment into batches on compatible autoclaves so they finish at least 30 minutes before the operation starts.
- **Plan approval and cycle tracking.** Sterilisation staff review and adjust each plan, approve it, then confirm when every cycle starts and completes. A cycle can only be marked complete once its full duration has passed.
- **Failure recovery.** Reporting an autoclave as failed or in maintenance marks its cycles as failed or affected, books replacement cycles on other compatible machines, and flags operations that can no longer be ready in time.
- **Role-based dashboards.** Separate views for ENT schedulers, sterilisation staff and administrators. The backend enforces the same split.
- **Live notifications.** Plain-English notifications are streamed to open browsers (Server-Sent Events fed by PostgreSQL `LISTEN/NOTIFY`), with pop-ups, alert sounds and desktop notifications that each user controls under **Settings**. Staff also get reminders 15 minutes before a cycle and when it is due to finish.
- **Audit trail.** Every change is written to an append-only `audit_log` table in the same transaction, and operational events are also recorded in a MongoDB event log.
- **Master data.** Administrators manage users, procedures, processes, equipment and autoclaves. Records are deactivated, never deleted.
- **Ask the data.** A natural-language assistant for administrators turns questions into a single read-only `SELECT`, run through a restricted database role. It uses Google Gemini, with an offline keyword-based fallback when no API key is set.
- **Demo Mode clock.** With `DEMO_MODE=true`, a shared clock can run at 100x speed so a full sterilisation cycle can be shown in a presentation.

---

## Architecture

```
React + Vite SPA  ──HTTP/JSON, JWT, SSE──>  FastAPI backend
                                              │  routers/   auth, operations, sterilisation,
                                              │             notifications, admin, assistant, ...
                                              │  services/  planner (EDF), recovery, reminders,
                                              │             notifications, audit, clock, llm
                          ┌───────────────────┴───────────────────┐
                          v                                       v
              PostgreSQL 17                               MongoDB
              tables, CHECK/EXCLUDE constraints,          event_log collection
              triggers, views, app and read-only roles    (operational events)
```

| Layer | Technology |
|-------|------------|
| Database | PostgreSQL 17 (`btree_gist` extension) |
| Event log | MongoDB (pymongo) |
| Backend | Python 3.12, FastAPI, psycopg 3, Uvicorn |
| Authentication | bcrypt password hashing, JSON Web Tokens |
| Frontend | React 19, Vite |
| Assistant | Google Gemini (`gemini-2.0-flash` by default) or offline stub |
| Tests | pytest against a real throwaway PostgreSQL database |

---

## Database Design

**Tables.** Master data: `users`, `procedures`, `sterilisation_processes`, `equipments`, `procedure_requirements`, `autoclaves`. Operational data: `scheduled_operations`, `sterilisation_batches`, `batch_contents`, `notifications`, `notification_reads`, `user_settings`, `audit_log`, `simulation_clock`.

**Constraints.** Positive durations, capacities and quantities; allowed values for roles, categories and statuses; and an `EXCLUDE USING gist` constraint that stops two active batches on the same autoclave from overlapping in time.

**Triggers** (`database/triggers.sql`):

| Trigger | Purpose |
|---------|---------|
| `trg_compute_batch_end` | Sets a batch's `expected_end` from the autoclave's process duration |
| `trg_check_process_match` | Rejects equipment that needs a different process from the autoclave's |
| `trg_check_batch_capacity` | Rejects a batch that exceeds the autoclave's capacity |
| `trg_check_equipment_availability` | Rejects loads that over-commit equipment stock in overlapping windows |
| `trg_autoclave_out_of_service` | On failure or maintenance, fails running batches, marks planned ones affected and operations at risk |
| `trg_batch_status_transition` | Allows only valid batch status changes |
| `trg_audit_log_append_only` | Blocks updates and deletes on `audit_log` |
| `trg_notification_created` | Signals `LISTEN/NOTIFY` so new notifications stream live |

**Views** (`database/views.sql`): `v_operations_at_risk`, `v_autoclave_schedule`, `v_equipment_usage`, `v_operation_readiness`.

**Roles.** The backend runs as `sterilink_app` (`database/app_role.sql`), which can read and write rows but cannot change the schema. The assistant's SQL runs as `sterilink_readonly` (`database/roles.sql`), which has `SELECT` only and cannot read password hashes.

---

## User Roles

| Role | Dashboard tabs | Responsibilities |
|------|----------------|------------------|
| `ENT_SCHEDULER` | Operations, Notifications | Register, start, complete or cancel operations; follow readiness and delays |
| `STERILISATION_STAFF` | Operations Scheduled, Autoclave, Notifications | Review, adjust and approve plans; start and complete cycles; report failures and restore machines |
| `ADMIN` | Operations, Autoclaves, Event logs, Ask the data, Master data | Read-only overviews, audit trail, assistant and master data |

---

## Repository Structure

```
Sterilink/
├── backend/
│   ├── app/
│   │   ├── main.py, config.py, db.py, auth.py, mongo.py, schemas.py
│   │   ├── routers/      HTTP endpoints, one module per area
│   │   └── services/     planning, recovery, notifications, audit, clock, assistant
│   ├── scripts/seed.py   Demo data and users
│   ├── tests/            pytest suite
│   ├── .env.example
│   └── requirements.txt, requirements-dev.txt
├── database/
│   ├── schema.sql, triggers.sql, views.sql
│   ├── app_role.sql, roles.sql
│   ├── migrations/       001 to 005, for upgrading existing databases
│   └── test_invalid_inserts.sql
├── frontend/             React + Vite single-page app
└── docs/PLAN.md          Design decisions and build plan
```

---

## Getting Started

### Prerequisites

PostgreSQL 17, MongoDB 6 or later, Python 3.12 and Node.js 20 or later.

### 1. Create the database

```bash
createdb -U postgres sterilink
psql -U postgres -d sterilink -f database/schema.sql
psql -U postgres -d sterilink -f database/triggers.sql
psql -U postgres -d sterilink -f database/views.sql
psql -U postgres -d sterilink -f database/app_role.sql
psql -U postgres -d sterilink -f database/roles.sql
```

The two role scripts create `sterilink_app` and `sterilink_readonly` with placeholder passwords. Change them before any shared deployment.

An existing database created from an older version can be upgraded with the idempotent scripts in `database/migrations/`, run in order from `001` to `005`. Existing operations can have a blank patient link.

### 2. Configure and run the backend

```bash
cd backend
cp .env.example .env            # then edit the values, see Configuration
python -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt
python scripts/seed.py          # wipes and reloads demo data
uvicorn app.main:app --reload --port 8000
```

Interactive API documentation is available at `http://127.0.0.1:8000/docs`. MongoDB should be running at `MONGO_URL` so events are recorded.

### 3. Run the frontend

```bash
cd frontend
npm install
npm run dev
```

Open `http://127.0.0.1:5173`. The frontend calls the API at `http://127.0.0.1:8000` by default; set `VITE_API_URL` in `frontend/.env.local` to use another address. The backend accepts browser requests only from port 5173.

### Demo logins

| Username | Password | Role |
|----------|----------|------|
| `scheduler1` | `sched123` | ENT scheduler |
| `staff1` | `staff123` | Sterilisation staff |
| `admin1` | `admin123` | Administrator |

The seed script also plans a few operations later the same day, so staff have plans waiting for approval straight away.

---

## Configuration

The backend reads `backend/.env`. See `backend/.env.example` for a template.

| Variable | Purpose |
|----------|---------|
| `DATABASE_URL` | Runtime connection as the `sterilink_app` role |
| `ADMIN_DATABASE_URL` | Superuser connection, used only by the seed script and tests (falls back to `DATABASE_URL`) |
| `READONLY_DATABASE_URL` | Connection for the assistant's SQL, as `sterilink_readonly` |
| `MONGO_URL`, `MONGO_DB` | MongoDB event log location (default database `sterilink_events`) |
| `JWT_SECRET` | Secret for signing login tokens. Replace the placeholder |
| `LLM_PROVIDER` | `gemini` or `stub` |
| `GEMINI_API_KEY` | Gemini API key. Leave blank to use the offline fallback |
| `GEMINI_MODEL` | Gemini model name, default `gemini-2.0-flash` |
| `DEMO_MODE` | `true` enables the 1x/100x demo clock. Keep `false` for real use |

Times are stored as `timestamptz` and shown in Indian Standard Time.

---

## Hosted demo on Render and MongoDB Atlas

`render.yaml` defines a free Render API service, static site, and PostgreSQL 17 database in Singapore. The Render free PostgreSQL database expires after 30 days.

1. **Create a Render Blueprint** from this repository. After Render assigns the service URLs, set `CORS_ORIGINS` on the API to the static site's HTTPS origin. Set `VITE_API_URL` on the static site to the API's HTTPS URL and rebuild the site.
2. **Initialize PostgreSQL** using the owner connection. The Blueprint blocks external database access by default. If running setup from your computer, temporarily allow your public IP, then remove it when setup is complete. On the new `sterilink` database, apply `database/schema.sql`, `database/triggers.sql`, `database/views.sql`, `database/app_role.sql`, and `database/roles.sql` in that order. Use `psql` with `ON_ERROR_STOP=1`. The role scripts are for initial setup. Rotate both script passwords immediately using `\password sterilink_app` and `\password sterilink_readonly` in `psql`.
3. **Set the API database credentials.** Use the Render internal PostgreSQL host for `DATABASE_URL` with the `sterilink_app` login and `READONLY_DATABASE_URL` with the `sterilink_readonly` login. Set `MONGO_URL` to the Atlas driver URL for a database user with access to `sterilink_events`. On Atlas, allow the API service's Render outbound IP ranges. Enter secret values in the Render dashboard.
4. **Seed the hosted demo once.** In a local shell in `backend`, set `ADMIN_DATABASE_URL` to the external owner connection string, and set `DATABASE_URL` and `JWT_SECRET` if they are missing from your local environment configuration. Provide distinct passwords through `DEMO_SCHEDULER1_PASSWORD`, `DEMO_STAFF1_PASSWORD`, and `DEMO_ADMIN1_PASSWORD`. Run `python scripts/seed.py --hosted-demo`. This mode refuses to seed a database that already has users and leaves the patient directory empty.
5. **Verify the demo.** Check the API's `/health`, sign in through the public frontend, register an operation using fictional patient details, and verify the staff plan and notifications. As admin, check the audit and event log. The Blueprint enables the demo clock and the offline assistant.

---

## Testing

```bash
cd backend
pip install -r requirements-dev.txt
python -m pytest
```

The suite creates a throwaway `sterilink_test` database through `ADMIN_DATABASE_URL`, loads the real schema and triggers, and drops it afterwards, so tests run against the actual constraints with nothing mocked. It covers planning, failure recovery, role dashboards, notifications, the assistant and the demo clock.

`database/test_invalid_inserts.sql` demonstrates the database rejecting invalid writes. Run it against an empty database loaded with `schema.sql` and `triggers.sql`, not the seeded one.

---

## Demo Walkthrough

1. Log in as `staff1`. Under **Operations Scheduled**, open a plan, optionally change an autoclave or time, and press **Approve plan**.
2. Open **Autoclave**, choose a machine and press **Report failure**. Its cycles are moved to another compatible autoclave and the revised plan waits for approval. Press **Restore machine** afterwards.
3. With `DEMO_MODE=true`, switch the top-bar clock to **100x** to run a cycle in seconds, then **Start cycle** and **Mark as completed**.
4. Log in as `scheduler1` to see the *Equipment ready* notification, then start and complete the operation.
5. Log in as `admin1` to review **Event logs**, ask a question in **Ask the data**, and manage **Master data**.

---

## Design Reference

`docs/PLAN.md` records the design decisions, schema specification and the mapping from the project's ER diagram and data flow diagrams to the code.
