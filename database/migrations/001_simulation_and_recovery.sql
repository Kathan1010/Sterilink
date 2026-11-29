-- Migration for databases created before the simulation/recovery slice.
-- Fresh installs get the same objects from schema.sql + triggers.sql.
-- Idempotent: safe to run more than once.
--   docker exec -i sterilink-pg psql -U postgres -d sterilink < database/migrations/001_simulation_and_recovery.sql

BEGIN;

ALTER TABLE sterilisation_batches
    ADD COLUMN IF NOT EXISTS replaces_batch_id INTEGER REFERENCES sterilisation_batches(batch_id);

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'sterilisation_batches_replaces_not_self') THEN
        ALTER TABLE sterilisation_batches
            ADD CONSTRAINT sterilisation_batches_replaces_not_self
            CHECK (replaces_batch_id IS DISTINCT FROM batch_id);
    END IF;
END $$;

CREATE UNIQUE INDEX IF NOT EXISTS idx_batches_replaces ON sterilisation_batches(replaces_batch_id)
    WHERE replaces_batch_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS notifications (
    notification_id SERIAL PRIMARY KEY,
    recipient_role  VARCHAR(20) NOT NULL
        CHECK (recipient_role IN ('ENT_SCHEDULER', 'STERILISATION_STAFF', 'ADMIN')),
    kind            VARCHAR(30) NOT NULL
        CHECK (kind IN ('STERILISATION_REQUEST', 'REVISED_PLAN',
                        'DELAY_ALERT', 'DELAY_CLEARED')),
    operation_id    INTEGER REFERENCES scheduled_operations(operation_id),
    title           VARCHAR(200) NOT NULL,
    message         TEXT NOT NULL,
    details         JSONB,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    acknowledged_at TIMESTAMPTZ,
    acknowledged_by INTEGER REFERENCES users(user_id)
);

CREATE INDEX IF NOT EXISTS idx_notifications_role ON notifications(recipient_role, created_at DESC);

CREATE OR REPLACE FUNCTION trg_autoclave_out_of_service_fn()
RETURNS TRIGGER AS $$
BEGIN
    UPDATE scheduled_operations so
    SET status = 'AT_RISK'
    WHERE so.status IN ('SCHEDULED', 'PLANNED', 'READY')
      AND EXISTS (
          SELECT 1 FROM sterilisation_batches b
          WHERE b.operation_id = so.operation_id
            AND b.autoclave_id = NEW.autoclave_id
            AND b.status IN ('PLANNED', 'RUNNING')
      );

    UPDATE sterilisation_batches
    SET status = CASE status WHEN 'RUNNING' THEN 'FAILED' ELSE 'AFFECTED' END
    WHERE autoclave_id = NEW.autoclave_id
      AND status IN ('PLANNED', 'RUNNING');

    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_autoclave_out_of_service ON autoclaves;
CREATE TRIGGER trg_autoclave_out_of_service
AFTER UPDATE OF status ON autoclaves
FOR EACH ROW
WHEN (NEW.status IN ('FAILED', 'MAINTENANCE') AND OLD.status IS DISTINCT FROM NEW.status)
EXECUTE FUNCTION trg_autoclave_out_of_service_fn();

-- Equipment availability: completed (sterile) sets stay reserved until the
-- operation ends, so they are counted as committed too.
CREATE OR REPLACE FUNCTION trg_check_equipment_availability_fn()
RETURNS TRIGGER AS $$
DECLARE
    v_total_quantity INTEGER;
    v_busy_start     TIMESTAMPTZ;
    v_busy_end       TIMESTAMPTZ;
    v_committed      INTEGER;
BEGIN
    SELECT total_quantity INTO v_total_quantity
    FROM equipments WHERE equipment_id = NEW.equipment_id;

    SELECT b.start_time, so.scheduled_start + make_interval(mins => p.duration_min)
    INTO v_busy_start, v_busy_end
    FROM sterilisation_batches b
    JOIN scheduled_operations so ON so.operation_id = b.operation_id
    JOIN procedures p ON p.procedure_id = so.procedure_id
    WHERE b.batch_id = NEW.batch_id;

    SELECT COALESCE(SUM(bc.quantity), 0) INTO v_committed
    FROM batch_contents bc
    JOIN sterilisation_batches b ON b.batch_id = bc.batch_id
    JOIN scheduled_operations so ON so.operation_id = b.operation_id
    JOIN procedures p ON p.procedure_id = so.procedure_id
    WHERE bc.equipment_id = NEW.equipment_id
      AND bc.batch_id <> NEW.batch_id
      -- COMPLETED counts too: sterilised sets stay reserved until the
      -- operation ends, so they cannot be promised to another operation.
      AND b.status IN ('PLANNED', 'RUNNING', 'COMPLETED')
      AND tstzrange(b.start_time, so.scheduled_start + make_interval(mins => p.duration_min))
          && tstzrange(v_busy_start, v_busy_end);

    IF v_committed + NEW.quantity > v_total_quantity THEN
        RAISE EXCEPTION 'Equipment % unavailable: % already committed + % requested > % total',
            NEW.equipment_id, v_committed, NEW.quantity, v_total_quantity;
    END IF;

    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- The read-only assistant role can see notifications too (default privileges
-- only cover tables created after roles.sql ran).
DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'sterilink_readonly') THEN
        GRANT SELECT ON notifications TO sterilink_readonly;
    END IF;
END $$;

COMMIT;
