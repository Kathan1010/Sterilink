-- Migration for databases created before the role-dashboard slice.
-- Fresh installs get the same objects from schema.sql + triggers.sql.
-- Idempotent: safe to run more than once.
--   docker exec -i sterilink-pg psql -U postgres -d sterilink < database/migrations/002_role_dashboards.sql

BEGIN;

-- Master data is deactivated, never deleted.
ALTER TABLE users                   ADD COLUMN IF NOT EXISTS is_active BOOLEAN NOT NULL DEFAULT true;
ALTER TABLE procedures              ADD COLUMN IF NOT EXISTS is_active BOOLEAN NOT NULL DEFAULT true;
ALTER TABLE sterilisation_processes ADD COLUMN IF NOT EXISTS is_active BOOLEAN NOT NULL DEFAULT true;
ALTER TABLE equipments              ADD COLUMN IF NOT EXISTS is_active BOOLEAN NOT NULL DEFAULT true;
ALTER TABLE autoclaves              ADD COLUMN IF NOT EXISTS is_active BOOLEAN NOT NULL DEFAULT true;

-- Operations can be in progress (surgery started) before they are completed.
ALTER TABLE scheduled_operations DROP CONSTRAINT IF EXISTS scheduled_operations_status_check;
ALTER TABLE scheduled_operations ADD CONSTRAINT scheduled_operations_status_check
    CHECK (status IN ('SCHEDULED', 'PLANNED', 'READY', 'AT_RISK',
                      'DELAYED', 'IN_PROGRESS', 'COMPLETED', 'CANCELLED'));

-- Plan approval and staff confirmations on batches.
ALTER TABLE sterilisation_batches
    ADD COLUMN IF NOT EXISTS approved_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS approved_by INTEGER REFERENCES users(user_id),
    ADD COLUMN IF NOT EXISTS actual_start TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS started_by INTEGER REFERENCES users(user_id),
    ADD COLUMN IF NOT EXISTS completed_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS completed_by INTEGER REFERENCES users(user_id),
    ADD COLUMN IF NOT EXISTS upcoming_notified_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS due_notified_at TIMESTAMPTZ;

-- Batches that already ran before approval existed were implicitly approved
-- when they started; their start time is the best record of that.
UPDATE sterilisation_batches SET approved_at = start_time
WHERE approved_at IS NULL AND status IN ('RUNNING', 'COMPLETED', 'FAILED');
UPDATE sterilisation_batches SET actual_start = start_time
WHERE actual_start IS NULL AND status IN ('RUNNING', 'COMPLETED', 'FAILED');
UPDATE sterilisation_batches SET completed_at = expected_end
WHERE completed_at IS NULL AND status = 'COMPLETED';

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'sterilisation_batches_started_needs_approval') THEN
        ALTER TABLE sterilisation_batches ADD CONSTRAINT sterilisation_batches_started_needs_approval
            CHECK (status IN ('PLANNED', 'AFFECTED', 'CANCELLED') OR approved_at IS NOT NULL);
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'sterilisation_batches_completed_confirmed') THEN
        ALTER TABLE sterilisation_batches ADD CONSTRAINT sterilisation_batches_completed_confirmed
            CHECK (status <> 'COMPLETED' OR completed_at IS NOT NULL);
    END IF;
END $$;

-- More notification kinds.
ALTER TABLE notifications DROP CONSTRAINT IF EXISTS notifications_kind_check;
ALTER TABLE notifications ADD CONSTRAINT notifications_kind_check
    CHECK (kind IN ('STERILISATION_REQUEST', 'REVISED_PLAN',
                    'DELAY_ALERT', 'DELAY_CLEARED', 'OPERATION_READY',
                    'CYCLE_UPCOMING', 'CYCLE_DUE', 'MACHINE_FAILURE',
                    'MACHINE_RESTORED', 'PLAN_APPROVED'));

-- Append-only audit trail.
CREATE TABLE IF NOT EXISTS audit_log (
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
CREATE INDEX IF NOT EXISTS idx_audit_time ON audit_log(occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_type ON audit_log(event_type);

CREATE OR REPLACE FUNCTION trg_audit_log_append_only_fn()
RETURNS TRIGGER AS $$
BEGIN
    RAISE EXCEPTION 'audit_log is append-only';
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_audit_log_append_only ON audit_log;
CREATE TRIGGER trg_audit_log_append_only
BEFORE UPDATE OR DELETE ON audit_log
FOR EACH ROW
EXECUTE FUNCTION trg_audit_log_append_only_fn();

-- Batch status transitions: a cycle is only ever COMPLETED from RUNNING.
CREATE OR REPLACE FUNCTION trg_batch_status_transition_fn()
RETURNS TRIGGER AS $$
BEGIN
    IF NEW.status = OLD.status THEN
        RETURN NEW;
    END IF;
    IF (OLD.status = 'PLANNED'  AND NEW.status IN ('RUNNING', 'AFFECTED', 'CANCELLED'))
    OR (OLD.status = 'RUNNING'  AND NEW.status IN ('COMPLETED', 'FAILED'))
    OR (OLD.status = 'AFFECTED' AND NEW.status = 'CANCELLED') THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'Batch % cannot change from % to %', OLD.batch_id, OLD.status, NEW.status;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_batch_status_transition ON sterilisation_batches;
CREATE TRIGGER trg_batch_status_transition
BEFORE UPDATE OF status ON sterilisation_batches
FOR EACH ROW
EXECUTE FUNCTION trg_batch_status_transition_fn();

-- Runtime role: may append to the audit trail but never rewrite it.
DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'sterilink_app') THEN
        GRANT SELECT, INSERT ON audit_log TO sterilink_app;
        REVOKE UPDATE, DELETE, TRUNCATE ON audit_log FROM sterilink_app;
        GRANT USAGE, SELECT ON SEQUENCE audit_log_audit_id_seq TO sterilink_app;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'sterilink_readonly') THEN
        GRANT SELECT ON audit_log TO sterilink_readonly;
    END IF;
END $$;

COMMIT;
