-- Sterilink schema — Day 1 slice: register operation -> generate sterilisation batch.
-- Simulation slice adds: sterilisation_batches.replaces_batch_id, notifications.
-- Role-dashboard slice adds: is_active flags on master data (deactivate, never
-- delete), plan approval and cycle confirmation columns on batches, the
-- IN_PROGRESS operation status, more notification kinds and audit_log.
-- Notification slice adds: per-user read status and alert settings.
-- external_facilities is not implemented (out of scope).

CREATE EXTENSION IF NOT EXISTS btree_gist;

-- ---------------------------------------------------------------------------
-- Master data
-- ---------------------------------------------------------------------------

CREATE TABLE users (
    user_id         SERIAL PRIMARY KEY,
    username        VARCHAR(50) NOT NULL UNIQUE,
    name            VARCHAR(100) NOT NULL,
    password_hash   TEXT NOT NULL,
    role            VARCHAR(20) NOT NULL
        CHECK (role IN ('ENT_SCHEDULER', 'STERILISATION_STAFF', 'ADMIN')),
    is_active       BOOLEAN NOT NULL DEFAULT true
);

CREATE TABLE procedures (
    procedure_id    SERIAL PRIMARY KEY,
    procedure_name  VARCHAR(100) NOT NULL UNIQUE,
    duration_min    INTEGER NOT NULL CHECK (duration_min > 0),
    is_active       BOOLEAN NOT NULL DEFAULT true
);

CREATE TABLE sterilisation_processes (
    process_id      SERIAL PRIMARY KEY,
    process_name    VARCHAR(50) NOT NULL UNIQUE,
    temperature_c   NUMERIC(5,1) NOT NULL CHECK (temperature_c > 0),
    duration_min    INTEGER NOT NULL CHECK (duration_min > 0),
    is_active       BOOLEAN NOT NULL DEFAULT true
);

CREATE TABLE equipments (
    equipment_id    SERIAL PRIMARY KEY,
    equipment_name  VARCHAR(100) NOT NULL,
    category        VARCHAR(20) NOT NULL CHECK (category IN ('INSTRUMENT', 'LINEN')),
    process_id      INTEGER NOT NULL REFERENCES sterilisation_processes(process_id),
    total_quantity  INTEGER NOT NULL CHECK (total_quantity >= 0),
    is_active       BOOLEAN NOT NULL DEFAULT true
);

CREATE TABLE procedure_requirements (
    procedure_id    INTEGER NOT NULL REFERENCES procedures(procedure_id),
    equipment_id    INTEGER NOT NULL REFERENCES equipments(equipment_id),
    quantity        INTEGER NOT NULL CHECK (quantity > 0),
    PRIMARY KEY (procedure_id, equipment_id)
);

CREATE TABLE autoclaves (
    autoclave_id    SERIAL PRIMARY KEY,
    autoclave_name  VARCHAR(50) NOT NULL UNIQUE,
    process_id      INTEGER NOT NULL REFERENCES sterilisation_processes(process_id),
    capacity        INTEGER NOT NULL CHECK (capacity > 0),
    status          VARCHAR(20) NOT NULL DEFAULT 'AVAILABLE'
        CHECK (status IN ('AVAILABLE', 'RUNNING', 'FAILED', 'MAINTENANCE')),
    available_from  TIMESTAMPTZ,
    is_active       BOOLEAN NOT NULL DEFAULT true
);

-- ---------------------------------------------------------------------------
-- Operational data
-- ---------------------------------------------------------------------------

CREATE TABLE patients (
    patient_id     SERIAL PRIMARY KEY,
    patient_number VARCHAR(50) NOT NULL CHECK (btrim(patient_number) <> ''),
    full_name      VARCHAR(120) NOT NULL CHECK (btrim(full_name) <> '')
);

CREATE UNIQUE INDEX idx_patients_number ON patients (lower(patient_number));

CREATE TABLE scheduled_operations (
    operation_id    SERIAL PRIMARY KEY,
    procedure_id    INTEGER NOT NULL REFERENCES procedures(procedure_id),
    user_id         INTEGER NOT NULL REFERENCES users(user_id),
    patient_id      INTEGER REFERENCES patients(patient_id),
    scheduled_start TIMESTAMPTZ NOT NULL,
    status          VARCHAR(20) NOT NULL DEFAULT 'SCHEDULED'
        CHECK (status IN ('SCHEDULED', 'PLANNED', 'READY', 'AT_RISK',
                           'DELAYED', 'IN_PROGRESS', 'COMPLETED', 'CANCELLED'))
);

CREATE TABLE sterilisation_batches (
    batch_id        SERIAL PRIMARY KEY,
    operation_id    INTEGER NOT NULL REFERENCES scheduled_operations(operation_id),
    autoclave_id    INTEGER NOT NULL REFERENCES autoclaves(autoclave_id),
    start_time      TIMESTAMPTZ NOT NULL,
    expected_end    TIMESTAMPTZ NOT NULL,
    status          VARCHAR(20) NOT NULL DEFAULT 'PLANNED'
        CHECK (status IN ('PLANNED', 'RUNNING', 'COMPLETED', 'FAILED',
                           'AFFECTED', 'CANCELLED')),
    -- Set on a recovery batch: the failed/affected batch whose equipment it
    -- re-sterilises. Keeps the interrupted cycle on record (never COMPLETED)
    -- and links it to the new, full cycle that replaces it.
    replaces_batch_id INTEGER REFERENCES sterilisation_batches(batch_id),
    -- Plan approval by sterilisation staff. A batch must be approved before
    -- its cycle can start; reassigning it clears the approval.
    approved_at     TIMESTAMPTZ,
    approved_by     INTEGER REFERENCES users(user_id),
    -- Staff confirmations: equipment physically loaded (start) and a
    -- successful cycle checked (completion). Sterilink never runs a machine.
    actual_start    TIMESTAMPTZ,
    started_by      INTEGER REFERENCES users(user_id),
    completed_at    TIMESTAMPTZ,
    completed_by    INTEGER REFERENCES users(user_id),
    -- Reminder bookkeeping so each reminder is sent once.
    upcoming_notified_at TIMESTAMPTZ,
    due_notified_at TIMESTAMPTZ,
    CHECK (expected_end > start_time),
    CONSTRAINT sterilisation_batches_started_needs_approval
        CHECK (status IN ('PLANNED', 'AFFECTED', 'CANCELLED') OR approved_at IS NOT NULL),
    CONSTRAINT sterilisation_batches_completed_confirmed
        CHECK (status <> 'COMPLETED' OR completed_at IS NOT NULL),
    CONSTRAINT sterilisation_batches_replaces_not_self
        CHECK (replaces_batch_id IS DISTINCT FROM batch_id),
    EXCLUDE USING gist (
        autoclave_id WITH =,
        tstzrange(start_time, expected_end) WITH &&
    ) WHERE (status IN ('PLANNED', 'RUNNING'))
);

CREATE TABLE batch_contents (
    batch_id        INTEGER NOT NULL REFERENCES sterilisation_batches(batch_id),
    equipment_id    INTEGER NOT NULL REFERENCES equipments(equipment_id),
    quantity        INTEGER NOT NULL CHECK (quantity > 0),
    PRIMARY KEY (batch_id, equipment_id)
);

-- In-app notifications, addressed to a role (sterilisation staff receive
-- requests and revised plans; ENT schedulers receive delay alerts only).
CREATE TABLE notifications (
    notification_id SERIAL PRIMARY KEY,
    recipient_role  VARCHAR(20) NOT NULL
        CHECK (recipient_role IN ('ENT_SCHEDULER', 'STERILISATION_STAFF', 'ADMIN')),
    kind            VARCHAR(30) NOT NULL
        CHECK (kind IN ('STERILISATION_REQUEST', 'REVISED_PLAN',
                        'DELAY_ALERT', 'DELAY_CLEARED', 'OPERATION_READY',
                        'CYCLE_UPCOMING', 'CYCLE_DUE', 'MACHINE_FAILURE',
                        'MACHINE_RESTORED', 'PLAN_APPROVED')),
    operation_id    INTEGER REFERENCES scheduled_operations(operation_id),
    title           VARCHAR(200) NOT NULL,
    message         TEXT NOT NULL,
    details         JSONB,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    acknowledged_at TIMESTAMPTZ,
    acknowledged_by INTEGER REFERENCES users(user_id)
);

-- Read status is per user: a notification addressed to a role is read or
-- unread for each person in that role separately.
CREATE TABLE IF NOT EXISTS notification_reads (
    notification_id INTEGER NOT NULL REFERENCES notifications(notification_id) ON DELETE CASCADE,
    user_id         INTEGER NOT NULL REFERENCES users(user_id),
    read_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (notification_id, user_id)
);

-- Per-user alert preferences, kept on the server so they follow the user
-- across logouts, refreshes and devices.
CREATE TABLE IF NOT EXISTS user_settings (
    user_id          INTEGER PRIMARY KEY REFERENCES users(user_id),
    popups_enabled   BOOLEAN NOT NULL DEFAULT TRUE,
    sounds_enabled   BOOLEAN NOT NULL DEFAULT TRUE,
    desktop_enabled  BOOLEAN NOT NULL DEFAULT FALSE,
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Append-only audit trail: who changed what, and when. Written in the same
-- transaction as the change it records, so it can neither miss a committed
-- change nor record one that was rolled back. UPDATE/DELETE are blocked by a
-- trigger (triggers.sql). actor_user_id NULL = a system-derived change.
CREATE TABLE audit_log (
    audit_id        BIGSERIAL PRIMARY KEY,
    occurred_at     TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    actor_user_id   INTEGER REFERENCES users(user_id),
    actor_username  VARCHAR(50),
    actor_role      VARCHAR(20),
    event_type      VARCHAR(40) NOT NULL,
    entity_type     VARCHAR(30) NOT NULL,
    entity_id       INTEGER,
    operation_id    INTEGER,
    batch_id        INTEGER,
    autoclave_id    INTEGER,
    summary         TEXT NOT NULL,
    changes         JSONB
);

CREATE INDEX idx_audit_time ON audit_log(occurred_at DESC);
CREATE INDEX idx_audit_type ON audit_log(event_type);

CREATE INDEX idx_batches_autoclave ON sterilisation_batches(autoclave_id);
CREATE INDEX idx_batches_operation ON sterilisation_batches(operation_id);
CREATE INDEX idx_operations_start ON scheduled_operations(scheduled_start);
CREATE UNIQUE INDEX idx_batches_replaces ON sterilisation_batches(replaces_batch_id)
    WHERE replaces_batch_id IS NOT NULL;
CREATE INDEX idx_notifications_role ON notifications(recipient_role, created_at DESC);

-- Demo Mode simulation clock: one shared row, so every client and every API
-- process sees the same simulated time. Simulated now =
--   anchor_sim + (real now - anchor_real) * speed.
-- Only read when the API runs with DEMO_MODE=true; stored durations and
-- scheduled times are never rewritten, only "now" moves faster.
CREATE TABLE simulation_clock (
    clock_id     SMALLINT PRIMARY KEY DEFAULT 1 CHECK (clock_id = 1),
    speed        INTEGER NOT NULL DEFAULT 1 CHECK (speed IN (1, 100)),
    anchor_real  TIMESTAMPTZ NOT NULL DEFAULT now(),
    anchor_sim   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_by   VARCHAR(50),           -- username; no FK so reseeding users keeps the clock
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
INSERT INTO simulation_clock (clock_id) VALUES (1);
