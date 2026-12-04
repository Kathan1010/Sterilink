-- Sterilink reporting views.
--
-- Read-only summaries over the base tables. They are the safe surface the
-- restricted role (sterilink_readonly) and the future NL->SQL assistant read
-- from, so a reader never needs to touch raw tables or know the join logic.
--
-- Ready deadline = 30 minutes before the operation starts (the configurable
-- buffer the planner enforces). Kept in one place here as interval '30 minutes'.

-- ---------------------------------------------------------------------------
-- 1. Operations currently at risk of delay, with how late and why.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE VIEW v_operations_at_risk AS
SELECT
    so.operation_id,
    p.procedure_name,
    so.scheduled_start,
    so.scheduled_start - interval '30 minutes'                         AS ready_deadline,
    MAX(b.expected_end) FILTER (
        WHERE b.status IN ('PLANNED', 'RUNNING', 'COMPLETED')
    )                                                                  AS expected_ready,
    COUNT(*) FILTER (
        WHERE b.status IN ('AFFECTED', 'FAILED')
          AND NOT EXISTS (SELECT 1 FROM sterilisation_batches r
                          WHERE r.replaces_batch_id = b.batch_id)
    )                                                                  AS unresolved_batches,
    GREATEST(
        0,
        CEIL(EXTRACT(EPOCH FROM (
            MAX(b.expected_end) FILTER (WHERE b.status IN ('PLANNED', 'RUNNING', 'COMPLETED'))
            - (so.scheduled_start - interval '30 minutes')
        )) / 60)
    )::int                                                             AS minutes_late
FROM scheduled_operations so
JOIN procedures p ON p.procedure_id = so.procedure_id
LEFT JOIN sterilisation_batches b ON b.operation_id = so.operation_id
WHERE so.status = 'AT_RISK'
GROUP BY so.operation_id, p.procedure_name, so.scheduled_start
ORDER BY so.scheduled_start;

-- ---------------------------------------------------------------------------
-- 2. Each autoclave's active schedule (planned and running cycles).
-- ---------------------------------------------------------------------------
CREATE OR REPLACE VIEW v_autoclave_schedule AS
SELECT
    a.autoclave_id,
    a.autoclave_name,
    a.status                AS autoclave_status,
    sp.process_name,
    a.capacity,
    b.batch_id,
    b.operation_id,
    p.procedure_name,
    b.start_time,
    b.expected_end,
    b.status                AS batch_status,
    COALESCE(SUM(bc.quantity), 0)::int AS load
FROM autoclaves a
JOIN sterilisation_processes sp ON sp.process_id = a.process_id
LEFT JOIN sterilisation_batches b
       ON b.autoclave_id = a.autoclave_id AND b.status IN ('PLANNED', 'RUNNING')
LEFT JOIN scheduled_operations so ON so.operation_id = b.operation_id
LEFT JOIN procedures p ON p.procedure_id = so.procedure_id
LEFT JOIN batch_contents bc ON bc.batch_id = b.batch_id
GROUP BY a.autoclave_id, a.autoclave_name, a.status, sp.process_name, a.capacity,
         b.batch_id, b.operation_id, p.procedure_name, b.start_time, b.expected_end, b.status
ORDER BY a.autoclave_id, b.start_time;

-- ---------------------------------------------------------------------------
-- 3. Equipment stock vs what is currently committed to active cycles.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE VIEW v_equipment_usage AS
SELECT
    e.equipment_id,
    e.equipment_name,
    e.category,
    sp.process_name,
    e.total_quantity,
    COALESCE(SUM(bc.quantity) FILTER (
        WHERE b.status IN ('PLANNED', 'RUNNING')
    ), 0)::int                                                 AS committed,
    (e.total_quantity - COALESCE(SUM(bc.quantity) FILTER (
        WHERE b.status IN ('PLANNED', 'RUNNING')
    ), 0))::int                                                AS available
FROM equipments e
JOIN sterilisation_processes sp ON sp.process_id = e.process_id
LEFT JOIN batch_contents bc ON bc.equipment_id = e.equipment_id
LEFT JOIN sterilisation_batches b ON b.batch_id = bc.batch_id
GROUP BY e.equipment_id, e.equipment_name, e.category, sp.process_name, e.total_quantity
ORDER BY e.equipment_id;

-- ---------------------------------------------------------------------------
-- 4. Per operation: when its sterile equipment is ready vs the deadline.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE VIEW v_operation_readiness AS
SELECT
    so.operation_id,
    p.procedure_name,
    so.status,
    so.scheduled_start,
    so.scheduled_start - interval '30 minutes'                 AS ready_deadline,
    MAX(b.expected_end) FILTER (
        WHERE b.status IN ('PLANNED', 'RUNNING', 'COMPLETED')
    )                                                          AS expected_ready,
    COUNT(b.batch_id) FILTER (
        WHERE b.status IN ('PLANNED', 'RUNNING', 'COMPLETED')
    )                                                          AS active_batches,
    COUNT(b.batch_id) FILTER (WHERE b.status = 'COMPLETED')    AS completed_batches,
    CASE
        WHEN MAX(b.expected_end) FILTER (WHERE b.status IN ('PLANNED', 'RUNNING', 'COMPLETED'))
             IS NULL THEN NULL
        WHEN MAX(b.expected_end) FILTER (WHERE b.status IN ('PLANNED', 'RUNNING', 'COMPLETED'))
             <= so.scheduled_start - interval '30 minutes' THEN true
        ELSE false
    END                                                        AS on_time
FROM scheduled_operations so
JOIN procedures p ON p.procedure_id = so.procedure_id
LEFT JOIN sterilisation_batches b ON b.operation_id = so.operation_id
GROUP BY so.operation_id, p.procedure_name, so.status, so.scheduled_start
ORDER BY so.scheduled_start;
