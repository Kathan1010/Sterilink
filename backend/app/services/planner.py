"""Earliest-deadline-first sterilisation batch planner.

For a scheduled operation, groups its required equipment by sterilisation
process, and for each group tries to book a compatible, operational autoclave
such that the batch finishes at least READY_BUFFER_MIN before the operation
starts (the EDF baseline: latest start that still meets the deadline).
If no autoclave is free at that time, it falls back to the slot with the
earliest completion. Autoclave rows are locked FOR UPDATE during assignment
so two concurrent plan attempts can't race for the same slot; the database's
own EXCLUDE constraint and triggers are the final authority.
"""
from datetime import datetime, timedelta

import psycopg

from app.services.scheduling import (
    READY_BUFFER_MIN,  # noqa: F401  (re-exported for existing imports)
    book_earliest,
    db_now,
    deadline_for,
    try_book,
)


class PlanningError(Exception):
    pass


def get_requirements(conn: psycopg.Connection, procedure_id: int) -> list[dict]:
    """The predefined instrument and linen requirements for a procedure."""
    return conn.execute(
        """
        SELECT e.equipment_id, e.equipment_name, e.category, e.process_id,
               sp.process_name, pr.quantity, sp.duration_min, e.is_active
        FROM procedure_requirements pr
        JOIN equipments e ON e.equipment_id = pr.equipment_id
        JOIN sterilisation_processes sp ON sp.process_id = e.process_id
        WHERE pr.procedure_id = %s
        ORDER BY e.process_id, e.equipment_id
        """,
        (procedure_id,),
    ).fetchall()


def plan_operation(conn: psycopg.Connection, operation_id: int, now: datetime | None = None) -> list[int]:
    operation = conn.execute(
        """
        SELECT so.operation_id, so.procedure_id, so.scheduled_start
        FROM scheduled_operations so
        WHERE so.operation_id = %s
        """,
        (operation_id,),
    ).fetchone()
    if operation is None:
        raise PlanningError(f"Operation {operation_id} not found")

    requirements = get_requirements(conn, operation["procedure_id"])
    if not requirements:
        raise PlanningError(f"Procedure {operation['procedure_id']} has no equipment requirements defined")

    inactive = [r["equipment_name"] for r in requirements if not r["is_active"]]
    if inactive:
        raise PlanningError(f"Required equipment is deactivated: {', '.join(inactive)}")

    now = now or db_now(conn)
    by_process: dict[int, list[dict]] = {}
    for row in requirements:
        by_process.setdefault(row["process_id"], []).append(row)

    created_batch_ids: list[int] = []

    for process_id, items in by_process.items():
        duration = timedelta(minutes=items[0]["duration_min"])
        deadline = deadline_for(operation["scheduled_start"])
        # A cycle cannot start in the past.
        start_time = max(deadline - duration, now)

        candidates = conn.execute(
            """
            SELECT autoclave_id, autoclave_name, capacity FROM autoclaves
            WHERE process_id = %s AND status IN ('AVAILABLE', 'RUNNING') AND is_active
            ORDER BY autoclave_id
            """,
            (process_id,),
        ).fetchall()
        if not candidates:
            raise PlanningError(f"No available autoclave supports process {items[0]['process_name']}")

        batch_id = _try_assign_batch(conn, operation_id, candidates, start_time, items)
        if batch_id is None:
            booked, _ = book_earliest(conn, operation_id, candidates, now, duration, items)
            batch_id = booked["batch_id"] if booked else None
        if batch_id is None:
            raise PlanningError(
                f"Could not book a batch for process {items[0]['process_name']}: "
                f"all candidate autoclaves are booked, over capacity, or equipment unavailable"
            )
        created_batch_ids.append(batch_id)

    return created_batch_ids


def _try_assign_batch(conn, operation_id, candidates, start_time, items) -> int | None:
    for candidate in candidates:
        batch, _ = try_book(conn, operation_id, candidate["autoclave_id"], start_time, items)
        if batch is not None:
            return batch["batch_id"]
    return None
