"""Plan review by sterilisation staff: assignment options, reassignment and
approval.

A plan (the batches booked for an operation, including recovery batches from
a revised plan) is a proposal until staff approve it. Staff may change a
batch's autoclave or start time first; every change is re-validated by the
database (process match, capacity, EXCLUDE overlap, equipment availability)
and clears that batch's approval. Only approved batches can start a cycle.
"""
from datetime import datetime, timedelta

import psycopg

from app.services import audit, notifications
from app.services.recovery import (
    WorkflowError,
    batch_contents,
    evaluate_operations,
    operation_statuses,
)
from app.services.scheduling import (
    OPERATIONAL_STATUSES,
    busy_intervals,
    classify_db_error,
    db_now,
    deadline_for,
    free_slots,
    slot_is_free,
    try_book,
)

CLOSED_OPERATION = ("CANCELLED", "COMPLETED", "IN_PROGRESS")


def _batch(conn, batch_id: int, lock: bool = False) -> dict:
    row = conn.execute(
        f"""
        SELECT b.batch_id, b.operation_id, b.autoclave_id, b.start_time, b.expected_end, b.status,
               b.approved_at, b.replaces_batch_id, a.autoclave_name, a.process_id,
               sp.process_name, sp.duration_min, so.scheduled_start, so.status AS operation_status,
               p.procedure_name,
               EXISTS (SELECT 1 FROM sterilisation_batches r WHERE r.replaces_batch_id = b.batch_id) AS replaced
        FROM sterilisation_batches b
        JOIN autoclaves a ON a.autoclave_id = b.autoclave_id
        JOIN sterilisation_processes sp ON sp.process_id = a.process_id
        JOIN scheduled_operations so ON so.operation_id = b.operation_id
        JOIN procedures p ON p.procedure_id = so.procedure_id
        WHERE b.batch_id = %s {"FOR UPDATE OF b, so" if lock else ""}
        """,
        (batch_id,),
    ).fetchone()
    if row is None:
        raise WorkflowError(f"Batch {batch_id} not found", 404)
    row["contents"] = batch_contents(conn, batch_id)
    row["load"] = sum(c["quantity"] for c in row["contents"])
    row["deadline"] = deadline_for(row["scheduled_start"])
    return row


def _assignable(b: dict) -> bool:
    """PLANNED batches can be moved; an interrupted/affected batch with no
    recovery cycle yet can be given one."""
    return b["status"] == "PLANNED" or (b["status"] in ("AFFECTED", "FAILED") and not b["replaced"])


def batch_options(conn, batch_id: int, now: datetime | None = None) -> dict:
    """Every active autoclave, with whether this batch could go there and the
    earliest free slot. Advisory only: the reassignment itself is validated
    again by the database."""
    now = now or db_now(conn)
    b = _batch(conn, batch_id)
    duration = timedelta(minutes=b["duration_min"])
    autoclaves = conn.execute(
        """
        SELECT a.autoclave_id, a.autoclave_name, a.capacity, a.status, a.process_id, sp.process_name
        FROM autoclaves a JOIN sterilisation_processes sp ON sp.process_id = a.process_id
        WHERE a.is_active ORDER BY a.autoclave_id
        """
    ).fetchall()
    options = []
    for a in autoclaves:
        opt = {**{k: a[k] for k in ("autoclave_id", "autoclave_name", "capacity", "status", "process_name")},
               "current": a["autoclave_id"] == b["autoclave_id"] and b["status"] == "PLANNED",
               "compatible": True, "reason": None, "earliest_start": None,
               "earliest_end": None, "meets_deadline": None}
        if a["process_id"] != b["process_id"]:
            opt.update(compatible=False, reason=f"Runs {a['process_name']}; this load needs {b['process_name']}")
        elif b["load"] > a["capacity"]:
            opt.update(compatible=False, reason=f"Load of {b['load']} exceeds capacity {a['capacity']}")
        elif a["status"] not in OPERATIONAL_STATUSES:
            opt.update(compatible=False, reason=f"Machine is {a['status']}")
        else:
            intervals = [
                (s, e) for s, e in busy_intervals(conn, a["autoclave_id"], now)
                # The batch's own current slot does not block it.
                if not (a["autoclave_id"] == b["autoclave_id"] and s == b["start_time"] and b["status"] == "PLANNED")
            ]
            slots = free_slots(intervals, now, duration, limit=1)
            if slots:
                opt["earliest_start"] = slots[0]
                opt["earliest_end"] = slots[0] + duration
                opt["meets_deadline"] = opt["earliest_end"] <= b["deadline"]
            else:
                opt.update(compatible=False, reason="No free slot")
        options.append(opt)
    return {
        "batch_id": b["batch_id"], "operation_id": b["operation_id"], "status": b["status"],
        "process_name": b["process_name"], "duration_min": b["duration_min"], "load": b["load"],
        "deadline": b["deadline"], "start_time": b["start_time"], "autoclave_id": b["autoclave_id"],
        "options": options,
    }


def reassign_batch(conn, batch_id: int, autoclave_id: int, start_time: datetime | None,
                   actor: dict | None = None, now: datetime | None = None) -> dict:
    """Move a proposed batch to another autoclave and/or start time (or give an
    unresolved affected batch a new cycle). Clears approval for that batch."""
    now = now or db_now(conn)
    b = _batch(conn, batch_id, lock=True)
    if b["operation_status"] in CLOSED_OPERATION:
        raise WorkflowError(f"Operation #{b['operation_id']} is {b['operation_status']}; its plan can't change")
    if not _assignable(b):
        raise WorkflowError(
            f"Batch #{batch_id} is {b['status']}"
            + (" and already has a recovery cycle" if b["replaced"] else "")
            + "; only planned batches (or interrupted ones without a new cycle) can be reassigned"
        )
    ac = conn.execute(
        """
        SELECT a.autoclave_id, a.autoclave_name, a.capacity, a.status, a.is_active, a.process_id,
               sp.process_name
        FROM autoclaves a JOIN sterilisation_processes sp ON sp.process_id = a.process_id
        WHERE a.autoclave_id = %s FOR UPDATE OF a
        """,
        (autoclave_id,),
    ).fetchone()
    if ac is None:
        raise WorkflowError(f"Autoclave {autoclave_id} not found", 404)
    if not ac["is_active"]:
        raise WorkflowError(f"{ac['autoclave_name']} is deactivated", 422)
    if ac["process_id"] != b["process_id"]:
        raise WorkflowError(
            f"{ac['autoclave_name']} runs {ac['process_name']}, but this load needs {b['process_name']}", 422
        )
    if b["load"] > ac["capacity"]:
        raise WorkflowError(f"Load of {b['load']} items exceeds {ac['autoclave_name']}'s capacity of {ac['capacity']}", 422)
    if ac["status"] not in OPERATIONAL_STATUSES:
        raise WorkflowError(f"{ac['autoclave_name']} is {ac['status']}", 422)

    duration = timedelta(minutes=b["duration_min"])
    moving_planned = b["status"] == "PLANNED"
    if start_time is None:
        intervals = [
            (s, e) for s, e in busy_intervals(conn, autoclave_id, now)
            if not (moving_planned and autoclave_id == b["autoclave_id"] and s == b["start_time"])
        ]
        slots = free_slots(intervals, now, duration, limit=1)
        if not slots:
            raise WorkflowError(f"{ac['autoclave_name']} has no free slot")
        start_time = slots[0]
    if start_time < now - timedelta(minutes=1):
        raise WorkflowError("The start time is in the past", 422)
    if start_time + duration > b["scheduled_start"]:
        raise WorkflowError("The cycle would finish after the operation is due to start", 422)

    previous = operation_statuses(conn, {b["operation_id"]})
    before = {"autoclave_id": b["autoclave_id"], "autoclave_name": b["autoclave_name"],
              "start_time": b["start_time"], "expected_end": b["expected_end"]}

    if moving_planned:
        try:
            with conn.transaction():
                conn.execute(
                    """
                    UPDATE sterilisation_batches
                    SET autoclave_id = %s, start_time = %s, approved_at = NULL, approved_by = NULL,
                        upcoming_notified_at = NULL
                    WHERE batch_id = %s
                    """,
                    (autoclave_id, start_time, batch_id),
                )
                # Re-run process-match, capacity and equipment-availability triggers.
                conn.execute("UPDATE batch_contents SET quantity = quantity WHERE batch_id = %s", (batch_id,))
        except psycopg.errors.Error as exc:
            _, reason = classify_db_error(exc)
            raise WorkflowError(f"Can't move batch #{batch_id} there: {reason}")
        new_batch_id = batch_id
    else:
        if start_time is not None and not slot_is_free(busy_intervals(conn, autoclave_id, now), start_time, start_time + duration):
            raise WorkflowError(f"Can't book that slot: overlaps another active cycle on {ac['autoclave_name']}")
        booked, error = try_book(conn, b["operation_id"], autoclave_id, start_time, b["contents"],
                                 replaces_batch_id=batch_id)
        if booked is None:
            raise WorkflowError(f"Can't book a new cycle there: {error[1]}")
        new_batch_id = booked["batch_id"]

    after = conn.execute(
        "SELECT start_time, expected_end FROM sterilisation_batches WHERE batch_id = %s", (new_batch_id,)
    ).fetchone()
    after = {"autoclave_id": autoclave_id, "autoclave_name": ac["autoclave_name"], **after}
    changes = audit.diff(before, after, ("autoclave_name", "start_time", "expected_end"))
    audit.record(
        conn, audit.BATCH_REASSIGNED, "batch", new_batch_id,
        (f"Batch #{batch_id} (op #{b['operation_id']}) moved from {before['autoclave_name']} "
         f"{notifications.fmt_time(before['start_time'])} to {ac['autoclave_name']} "
         f"{notifications.fmt_time(after['start_time'])}; awaiting approval")
        if moving_planned else
        (f"New cycle #{new_batch_id} booked for interrupted batch #{batch_id} (op #{b['operation_id']}) "
         f"on {ac['autoclave_name']} {notifications.fmt_time(after['start_time'])}; awaiting approval"),
        actor=actor, operation_id=b["operation_id"], batch_id=new_batch_id, autoclave_id=autoclave_id,
        changes={**changes, "replaces_batch_id": None if moving_planned else batch_id,
                 "approval": {"from": "APPROVED" if moving_planned and b["approved_at"] else "AWAITING_APPROVAL",
                              "to": "AWAITING_APPROVAL"}},
    )
    ops = evaluate_operations(conn, [b["operation_id"]], previous, actor)
    notifications.notify_operation_changes(conn, [o for o in ops if o["new_status"] != o["previous_status"]])
    return {"batch_id": new_batch_id, "replaces_batch_id": None if moving_planned else batch_id,
            **after, "meets_deadline": after["expected_end"] <= b["deadline"], "operations": ops}


def approve_plan(conn, operation_id: int, actor: dict, now: datetime | None = None) -> dict:
    """Approve every proposed (unapproved, planned) batch of an operation."""
    now = now or db_now(conn)
    op = conn.execute(
        """
        SELECT so.operation_id, so.status, so.scheduled_start, p.procedure_name
        FROM scheduled_operations so JOIN procedures p ON p.procedure_id = so.procedure_id
        WHERE so.operation_id = %s FOR UPDATE OF so
        """,
        (operation_id,),
    ).fetchone()
    if op is None:
        raise WorkflowError(f"Operation {operation_id} not found", 404)
    if op["status"] in CLOSED_OPERATION:
        raise WorkflowError(f"Operation #{operation_id} is {op['status']}")

    outstanding = conn.execute(
        """
        SELECT b.batch_id FROM sterilisation_batches b
        WHERE b.operation_id = %s AND b.status IN ('AFFECTED', 'FAILED')
          AND NOT EXISTS (SELECT 1 FROM sterilisation_batches r WHERE r.replaces_batch_id = b.batch_id)
        """,
        (operation_id,),
    ).fetchall()
    if outstanding:
        ids = ", ".join(f"#{r['batch_id']}" for r in outstanding)
        raise WorkflowError(
            f"The plan is incomplete: batch {ids} has no cycle booked. Assign it to an autoclave "
            "(or restore a machine) before approving."
        )
    pending = conn.execute(
        """
        SELECT b.batch_id, b.autoclave_id, a.autoclave_name, a.status AS autoclave_status,
               a.is_active, b.start_time, b.expected_end
        FROM sterilisation_batches b JOIN autoclaves a ON a.autoclave_id = b.autoclave_id
        WHERE b.operation_id = %s AND b.status = 'PLANNED' AND b.approved_at IS NULL
        ORDER BY b.batch_id FOR UPDATE OF b
        """,
        (operation_id,),
    ).fetchall()
    if not pending:
        raise WorkflowError(f"Operation #{operation_id} has no plan awaiting approval")
    for p in pending:
        if not p["is_active"] or p["autoclave_status"] not in OPERATIONAL_STATUSES:
            raise WorkflowError(f"Batch #{p['batch_id']} is assigned to {p['autoclave_name']}, which is not in service")

    ids = [p["batch_id"] for p in pending]
    conn.execute(
        "UPDATE sterilisation_batches SET approved_at = %s, approved_by = %s WHERE batch_id = ANY(%s)",
        (now, actor["user_id"], ids),
    )
    audit.record(
        conn, audit.PLAN_APPROVED, "operation", operation_id,
        f"Plan for operation #{operation_id} {op['procedure_name']} approved: "
        + ", ".join(f"batch #{p['batch_id']} on {p['autoclave_name']} "
                    f"{notifications.fmt_time(p['start_time'])}" for p in pending),
        actor=actor, operation_id=operation_id,
        changes={"approved_batches": ids, "approval": {"from": "AWAITING_APPROVAL", "to": "APPROVED"}},
    )
    return {"operation_id": operation_id, "approved_batch_ids": ids, "approved_at": now}
