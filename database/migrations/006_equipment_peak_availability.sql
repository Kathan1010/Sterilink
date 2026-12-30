-- Check peak simultaneous equipment reservations for existing databases.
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
