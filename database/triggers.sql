-- Sterilink triggers.

-- ---------------------------------------------------------------------------
-- 1. Auto-compute expected_end = start_time + autoclave's process duration
-- ---------------------------------------------------------------------------

CREATE OR REPLACE FUNCTION trg_compute_batch_end_fn()
RETURNS TRIGGER AS $$
DECLARE
    v_duration INTEGER;
BEGIN
    SELECT sp.duration_min INTO v_duration
    FROM autoclaves a
    JOIN sterilisation_processes sp ON sp.process_id = a.process_id
    WHERE a.autoclave_id = NEW.autoclave_id;

    IF v_duration IS NULL THEN
        RAISE EXCEPTION 'Autoclave % has no associated process', NEW.autoclave_id;
    END IF;

    NEW.expected_end := NEW.start_time + make_interval(mins => v_duration);
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- Fire on every INSERT/UPDATE (not only start_time/autoclave_id) so a direct
-- edit to expected_end is always overwritten with the derived value. The
-- result is idempotent for updates that leave start_time and the autoclave
-- unchanged, so it is safe to recompute on any update.
CREATE TRIGGER trg_compute_batch_end
BEFORE INSERT OR UPDATE ON sterilisation_batches
FOR EACH ROW
EXECUTE FUNCTION trg_compute_batch_end_fn();

-- ---------------------------------------------------------------------------
-- 2. Equipment's process must match the batch's autoclave process
-- ---------------------------------------------------------------------------

CREATE OR REPLACE FUNCTION trg_check_process_match_fn()
RETURNS TRIGGER AS $$
DECLARE
    v_autoclave_process INTEGER;
    v_equipment_process  INTEGER;
BEGIN
    SELECT a.process_id INTO v_autoclave_process
    FROM sterilisation_batches b
    JOIN autoclaves a ON a.autoclave_id = b.autoclave_id
    WHERE b.batch_id = NEW.batch_id;

    SELECT e.process_id INTO v_equipment_process
    FROM equipments e
    WHERE e.equipment_id = NEW.equipment_id;

    IF v_autoclave_process IS DISTINCT FROM v_equipment_process THEN
        RAISE EXCEPTION 'Equipment % requires a different sterilisation process than batch % autoclave supports',
            NEW.equipment_id, NEW.batch_id;
    END IF;

    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_check_process_match
BEFORE INSERT OR UPDATE ON batch_contents
FOR EACH ROW
EXECUTE FUNCTION trg_check_process_match_fn();

-- ---------------------------------------------------------------------------
-- 3. Total quantity in a batch must not exceed the autoclave's capacity
-- ---------------------------------------------------------------------------

CREATE OR REPLACE FUNCTION trg_check_batch_capacity_fn()
RETURNS TRIGGER AS $$
DECLARE
    v_capacity INTEGER;
    v_total    INTEGER;
BEGIN
    SELECT a.capacity INTO v_capacity
    FROM sterilisation_batches b
    JOIN autoclaves a ON a.autoclave_id = b.autoclave_id
    WHERE b.batch_id = NEW.batch_id;

    SELECT COALESCE(SUM(quantity), 0) INTO v_total
    FROM batch_contents
    WHERE batch_id = NEW.batch_id;

    IF v_total > v_capacity THEN
        RAISE EXCEPTION 'Batch % exceeds autoclave capacity (% > %)',
            NEW.batch_id, v_total, v_capacity;
    END IF;

    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE CONSTRAINT TRIGGER trg_check_batch_capacity
AFTER INSERT OR UPDATE ON batch_contents
FOR EACH ROW
EXECUTE FUNCTION trg_check_batch_capacity_fn();

-- ---------------------------------------------------------------------------
-- 4. Equipment availability: quantity committed to overlapping busy windows
--    (batch start_time -> operation's scheduled_start + procedure duration)
--    must not exceed the equipment's total_quantity.
-- ---------------------------------------------------------------------------

CREATE OR REPLACE FUNCTION trg_check_equipment_availability_fn()
RETURNS TRIGGER AS $$
DECLARE
    v_total_quantity INTEGER;
    v_busy_start     TIMESTAMPTZ;
    v_busy_end       TIMESTAMPTZ;
    v_committed      BIGINT;
BEGIN
    SELECT total_quantity INTO v_total_quantity
    FROM equipments WHERE equipment_id = NEW.equipment_id;

    SELECT b.start_time, so.scheduled_start + make_interval(mins => p.duration_min)
    INTO v_busy_start, v_busy_end
    FROM sterilisation_batches b
    JOIN scheduled_operations so ON so.operation_id = b.operation_id
    JOIN procedures p ON p.procedure_id = so.procedure_id
    WHERE b.batch_id = NEW.batch_id;

    -- Clip reservations to the proposed window and count the peak simultaneous
    -- use. Summing all intersecting reservations counts back-to-back loads twice.
    WITH reservations AS (
        SELECT b.start_time AS starts_at,
               so.scheduled_start + make_interval(mins => p.duration_min) AS ends_at,
               bc.quantity
        FROM batch_contents bc
        JOIN sterilisation_batches b ON b.batch_id = bc.batch_id
        JOIN scheduled_operations so ON so.operation_id = b.operation_id
        JOIN procedures p ON p.procedure_id = so.procedure_id
        WHERE bc.equipment_id = NEW.equipment_id
          AND bc.batch_id <> NEW.batch_id
          -- Sterilised equipment stays reserved until the operation ends.
          AND b.status IN ('PLANNED', 'RUNNING', 'COMPLETED')
          AND tstzrange(b.start_time, so.scheduled_start + make_interval(mins => p.duration_min))
              && tstzrange(v_busy_start, v_busy_end)
    ),
    usage_at_boundaries AS (
        SELECT SUM(SUM(boundary.delta)) OVER (ORDER BY boundary.at_time) AS committed
        FROM reservations r
        CROSS JOIN LATERAL (VALUES
            (GREATEST(r.starts_at, v_busy_start), r.quantity),
            (LEAST(r.ends_at, v_busy_end), -r.quantity)
        ) AS boundary(at_time, delta)
        -- Group equal times so an ending reservation immediately frees its stock.
        GROUP BY boundary.at_time
    )
    SELECT COALESCE(MAX(committed), 0) INTO v_committed FROM usage_at_boundaries;

    IF v_committed + NEW.quantity > v_total_quantity THEN
        RAISE EXCEPTION 'Equipment % unavailable: % already committed + % requested > % total',
            NEW.equipment_id, v_committed, NEW.quantity, v_total_quantity;
    END IF;

    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE CONSTRAINT TRIGGER trg_check_equipment_availability
AFTER INSERT OR UPDATE ON batch_contents
FOR EACH ROW
EXECUTE FUNCTION trg_check_equipment_availability_fn();

-- ---------------------------------------------------------------------------
-- 5. Autoclave goes out of service (FAILED or MAINTENANCE):
--    * a RUNNING batch is interrupted -> FAILED (never counts as sterilised)
--    * a PLANNED batch can no longer run there -> AFFECTED
--    * operations depending on those batches -> AT_RISK
--    The backend replanner then books recovery batches and clears AT_RISK
--    for operations that are still on schedule, in the same transaction.
-- ---------------------------------------------------------------------------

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

CREATE TRIGGER trg_autoclave_out_of_service
AFTER UPDATE OF status ON autoclaves
FOR EACH ROW
WHEN (NEW.status IN ('FAILED', 'MAINTENANCE') AND OLD.status IS DISTINCT FROM NEW.status)
EXECUTE FUNCTION trg_autoclave_out_of_service_fn();

-- ---------------------------------------------------------------------------
-- 6. Batch status transitions. A cycle is only ever COMPLETED from RUNNING,
--    so a FAILED (interrupted) or AFFECTED batch can never be marked as
--    sterile; its equipment needs a new, full cycle (a recovery batch).
--      PLANNED  -> RUNNING | AFFECTED | CANCELLED
--      RUNNING  -> COMPLETED | FAILED
--      AFFECTED -> CANCELLED
--      COMPLETED, FAILED, CANCELLED are final.
-- ---------------------------------------------------------------------------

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

CREATE TRIGGER trg_batch_status_transition
BEFORE UPDATE OF status ON sterilisation_batches
FOR EACH ROW
EXECUTE FUNCTION trg_batch_status_transition_fn();

-- ---------------------------------------------------------------------------
-- 7. The audit trail is append-only: history cannot be edited or removed.
-- ---------------------------------------------------------------------------

CREATE OR REPLACE FUNCTION trg_audit_log_append_only_fn()
RETURNS TRIGGER AS $$
BEGIN
    RAISE EXCEPTION 'audit_log is append-only';
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_audit_log_append_only
BEFORE UPDATE OR DELETE ON audit_log
FOR EACH ROW
EXECUTE FUNCTION trg_audit_log_append_only_fn();

-- ---------------------------------------------------------------------------
-- 8. Real-time delivery: announce each new notification on a channel the API
--    LISTENs to. pg_notify is delivered only when the transaction commits, so
--    a rolled-back change never produces a pop-up.
-- ---------------------------------------------------------------------------

CREATE OR REPLACE FUNCTION trg_notification_created_fn()
RETURNS TRIGGER AS $$
BEGIN
    PERFORM pg_notify('sterilink_notifications', json_build_object(
        'notification_id', NEW.notification_id,
        'recipient_role', NEW.recipient_role)::text);
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_notification_created ON notifications;
CREATE TRIGGER trg_notification_created
AFTER INSERT ON notifications
FOR EACH ROW
EXECUTE FUNCTION trg_notification_created_fn();
