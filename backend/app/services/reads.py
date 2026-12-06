"""Shared read queries for the dashboards. Everything here is derived from the
current database rows; nothing is cached or synthesised."""
from datetime import datetime

from app.services.recovery import batch_display_status
from app.services.scheduling import deadline_for

OPERATION_SUMMARY_SQL = """
SELECT so.operation_id, so.procedure_id, p.procedure_name, so.user_id, so.scheduled_start,
       so.status, u.name AS scheduled_by,
       COUNT(b.batch_id) FILTER (WHERE b.status IN ('PLANNED', 'RUNNING', 'COMPLETED'))::int AS batch_count,
       COUNT(b.batch_id) FILTER (WHERE b.status = 'COMPLETED')::int AS completed_batches,
       COUNT(b.batch_id) FILTER (WHERE b.status = 'PLANNED' AND b.approved_at IS NULL)::int AS pending_approval,
       COUNT(b.batch_id) FILTER (
           WHERE b.status IN ('AFFECTED', 'FAILED')
             AND NOT EXISTS (SELECT 1 FROM sterilisation_batches r WHERE r.replaces_batch_id = b.batch_id)
       )::int AS unresolved_batches,
       MAX(b.expected_end) FILTER (WHERE b.status IN ('PLANNED', 'RUNNING', 'COMPLETED')) AS expected_ready
FROM scheduled_operations so
JOIN procedures p ON p.procedure_id = so.procedure_id
JOIN users u ON u.user_id = so.user_id
LEFT JOIN sterilisation_batches b ON b.operation_id = so.operation_id
WHERE {where}
GROUP BY so.operation_id, p.procedure_name, u.name
ORDER BY so.scheduled_start, so.operation_id
"""


def operations(conn, *, statuses: list[str] | None = None, date_from: datetime | None = None,
               date_to: datetime | None = None, q: str | None = None,
               operation_id: int | None = None, upcoming_since: datetime | None = None) -> list[dict]:
    where, params = ["TRUE"], []
    if operation_id is not None:
        where.append("so.operation_id = %s"); params.append(operation_id)
    if statuses:
        where.append("so.status = ANY(%s)"); params.append(statuses)
    if date_from is not None:
        where.append("so.scheduled_start >= %s"); params.append(date_from)
    if date_to is not None:
        where.append("so.scheduled_start < %s"); params.append(date_to)
    if upcoming_since is not None:
        # Upcoming = not started, finished or cancelled, and still ahead.
        where.append("so.status NOT IN ('IN_PROGRESS', 'COMPLETED', 'CANCELLED')")
        where.append("so.scheduled_start >= %s")
        params.append(upcoming_since)
    if q:
        q = q.strip()
        if q.lstrip("#").isdigit():
            where.append("(so.operation_id = %s OR p.procedure_name ILIKE %s)")
            params += [int(q.lstrip("#")), f"%{q}%"]
        else:
            where.append("(p.procedure_name ILIKE %s OR u.name ILIKE %s)")
            params += [f"%{q}%", f"%{q}%"]
    rows = conn.execute(OPERATION_SUMMARY_SQL.format(where=" AND ".join(where)), params).fetchall()
    for r in rows:
        r["ready_deadline"] = deadline_for(r["scheduled_start"])
    return rows


def batches(conn, *, operation_ids: list[int] | None = None, autoclave_ids: list[int] | None = None,
            statuses: list[str] | None = None) -> list[dict]:
    where, params = ["TRUE"], []
    if operation_ids is not None:
        where.append("b.operation_id = ANY(%s)"); params.append(operation_ids)
    if autoclave_ids is not None:
        where.append("b.autoclave_id = ANY(%s)"); params.append(autoclave_ids)
    if statuses:
        where.append("b.status = ANY(%s)"); params.append(statuses)
    rows = conn.execute(
        f"""
        SELECT b.batch_id, b.operation_id, b.autoclave_id, a.autoclave_name, a.capacity,
               sp.process_name, sp.duration_min, b.start_time, b.expected_end, b.status,
               b.replaces_batch_id, r.batch_id AS replaced_by_batch_id,
               b.approved_at, ua.name AS approved_by_name,
               b.actual_start, us.name AS started_by_name,
               b.completed_at, uc.name AS completed_by_name,
               so.scheduled_start, so.status AS operation_status, p.procedure_name
        FROM sterilisation_batches b
        JOIN autoclaves a ON a.autoclave_id = b.autoclave_id
        JOIN sterilisation_processes sp ON sp.process_id = a.process_id
        JOIN scheduled_operations so ON so.operation_id = b.operation_id
        JOIN procedures p ON p.procedure_id = so.procedure_id
        LEFT JOIN sterilisation_batches r ON r.replaces_batch_id = b.batch_id
        LEFT JOIN users ua ON ua.user_id = b.approved_by
        LEFT JOIN users us ON us.user_id = b.started_by
        LEFT JOIN users uc ON uc.user_id = b.completed_by
        WHERE {' AND '.join(where)}
        ORDER BY b.start_time, b.batch_id
        """,
        params,
    ).fetchall()
    ids = [r["batch_id"] for r in rows]
    contents: dict[int, list] = {}
    if ids:
        for c in conn.execute(
            """
            SELECT bc.batch_id, bc.equipment_id, e.equipment_name, e.category, bc.quantity
            FROM batch_contents bc JOIN equipments e ON e.equipment_id = bc.equipment_id
            WHERE bc.batch_id = ANY(%s) ORDER BY bc.batch_id, bc.equipment_id
            """,
            (ids,),
        ).fetchall():
            contents.setdefault(c["batch_id"], []).append(c)
    for r in rows:
        r["contents"] = contents.get(r["batch_id"], [])
        r["load"] = sum(c["quantity"] for c in r["contents"])
        r["deadline"] = deadline_for(r["scheduled_start"])
        r["on_time"] = r["expected_end"] <= r["deadline"]
        r["display_status"] = batch_display_status(
            r["status"], r["expected_end"], r["deadline"], r["replaced_by_batch_id"] is not None
        )
    return rows


def requirements(conn, procedure_ids: list[int]) -> dict[int, list[dict]]:
    out: dict[int, list] = {}
    if not procedure_ids:
        return out
    for r in conn.execute(
        """
        SELECT pr.procedure_id, e.equipment_id, e.equipment_name, e.category, pr.quantity,
               sp.process_name, sp.duration_min
        FROM procedure_requirements pr
        JOIN equipments e ON e.equipment_id = pr.equipment_id
        JOIN sterilisation_processes sp ON sp.process_id = e.process_id
        WHERE pr.procedure_id = ANY(%s)
        ORDER BY e.process_id, e.equipment_id
        """,
        (procedure_ids,),
    ).fetchall():
        out.setdefault(r["procedure_id"], []).append(r)
    return out
