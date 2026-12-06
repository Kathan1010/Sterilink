"""Sterilisation cycle confirmations and automatic failure recovery.

Every function here expects to run inside a single database transaction
supplied by the caller (`with conn.transaction():`). A failure, the trigger
cascade it causes, all recovery bookings, the operation-status updates and
the notifications either commit together or not at all.

Failure model
-------------
* Taking an autoclave out of service (FAILED / MAINTENANCE) fires the
  database trigger `trg_autoclave_out_of_service`: a RUNNING batch becomes
  FAILED (the interrupted cycle is never treated as sterilised), a PLANNED
  batch becomes AFFECTED, and the dependent operations become AT_RISK.
* The replanner then books a *new, complete* cycle for each of those batches
  (`replaces_batch_id` points back to the batch it recovers), choosing among
  compatible operational autoclaves in earliest-deadline-first order.
* Recovery batches are proposals: they are booked unapproved, and staff must
  review (and may reassign) and approve the revised plan before any cycle on
  it can start.
* Operations are re-evaluated: on schedule -> PLANNED, otherwise AT_RISK, and
  READY once every required batch is COMPLETED (never COMPLETED: that is the
  surgery itself, which the scheduler records). Operations are never
  rescheduled automatically.
* Starting and completing a cycle are staff confirmations of physical events
  (equipment loaded; cycle finished and checked). Nothing here operates a
  machine.
"""
from datetime import datetime, timedelta

import psycopg

from app.services import audit, notifications
from app.services.scheduling import (
    OPERATIONAL_STATUSES,
    READY_BUFFER_MIN,
    book_earliest,
    db_now,
    deadline_for,
)

OUT_OF_SERVICE = ("FAILED", "MAINTENANCE")
SETTABLE_STATUSES = ("AVAILABLE", "FAILED", "MAINTENANCE")


class WorkflowError(Exception):
    def __init__(self, message: str, status_code: int = 409):
        super().__init__(message)
        self.status_code = status_code


# Backwards-compatible name used by older imports.
SimulationError = WorkflowError


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------

def batch_contents(conn, batch_id: int) -> list[dict]:
    return conn.execute(
        """
        SELECT bc.equipment_id, e.equipment_name, e.category, bc.quantity
        FROM batch_contents bc JOIN equipments e ON e.equipment_id = bc.equipment_id
        WHERE bc.batch_id = %s ORDER BY bc.equipment_id
        """,
        (batch_id,),
    ).fetchall()


def batch_display_status(status: str, expected_end, deadline, replaced: bool) -> str:
    """Scheduling view of a batch, kept separate from machine statuses:
    PLANNED, DELAYED (misses the ready deadline, or has no cycle yet),
    RUNNING, COMPLETED, FAILED (interrupted, not sterile), REROUTED (moved to
    a new cycle elsewhere) or CANCELLED."""
    if status == "PLANNED":
        return "DELAYED" if expected_end > deadline else "PLANNED"
    if status == "AFFECTED":
        return "REROUTED" if replaced else "DELAYED"
    return status


def batch_snapshots(conn, batch_ids: list[int]) -> list[dict]:
    if not batch_ids:
        return []
    rows = conn.execute(
        """
        SELECT b.batch_id, b.operation_id, b.autoclave_id, a.autoclave_name, a.process_id,
               sp.process_name, sp.duration_min, b.start_time, b.expected_end, b.status,
               so.scheduled_start, so.status AS operation_status, p.procedure_name
        FROM sterilisation_batches b
        JOIN autoclaves a ON a.autoclave_id = b.autoclave_id
        JOIN sterilisation_processes sp ON sp.process_id = a.process_id
        JOIN scheduled_operations so ON so.operation_id = b.operation_id
        JOIN procedures p ON p.procedure_id = so.procedure_id
        WHERE b.batch_id = ANY(%s)
        """,
        (batch_ids,),
    ).fetchall()
    for r in rows:
        r["contents"] = batch_contents(conn, r["batch_id"])
        r["load"] = sum(c["quantity"] for c in r["contents"])
        r["deadline"] = deadline_for(r["scheduled_start"])
    # Earliest deadline first; ties broken by batch id for determinism.
    return sorted(rows, key=lambda r: (r["deadline"], r["batch_id"]))


def outstanding_batch_ids(conn) -> list[int]:
    """Failed/affected batches that still have no recovery cycle booked."""
    rows = conn.execute(
        """
        SELECT b.batch_id FROM sterilisation_batches b
        JOIN scheduled_operations so ON so.operation_id = b.operation_id
        WHERE b.status IN ('AFFECTED', 'FAILED')
          AND so.status NOT IN ('COMPLETED', 'CANCELLED')
          AND NOT EXISTS (SELECT 1 FROM sterilisation_batches r WHERE r.replaces_batch_id = b.batch_id)
        ORDER BY b.batch_id
        """
    ).fetchall()
    return [r["batch_id"] for r in rows]


def operation_statuses(conn, operation_ids) -> dict[int, str]:
    if not operation_ids:
        return {}
    rows = conn.execute(
        "SELECT operation_id, status FROM scheduled_operations WHERE operation_id = ANY(%s)",
        (list(operation_ids),),
    ).fetchall()
    return {r["operation_id"]: r["status"] for r in rows}


# ---------------------------------------------------------------------------
# Replanning
# ---------------------------------------------------------------------------

def replan_batches(conn, batch_ids: list[int], now: datetime) -> list[dict]:
    """Book a fresh, complete cycle for each failed/affected batch, EDF order."""
    results = []
    for snap in batch_snapshots(conn, batch_ids):
        interrupted = snap["status"] == "FAILED"
        # An operation whose scheduled start is already in the past can no
        # longer be recovered: a fresh cycle would finish after the operation
        # was due, and the sterile window has closed. Report it plainly instead
        # of attempting a booking the database would reject.
        if snap["scheduled_start"] <= now:
            results.append({
                "batch_id": snap["batch_id"],
                "operation_id": snap["operation_id"],
                "procedure_name": snap["procedure_name"],
                "process_name": snap["process_name"],
                "scheduled_start": snap["scheduled_start"],
                "deadline": snap["deadline"],
                "interrupted": interrupted,
                "batch_status": snap["status"],
                "load": snap["load"],
                "contents": snap["contents"],
                "original": {
                    "autoclave_id": snap["autoclave_id"],
                    "autoclave_name": snap["autoclave_name"],
                    "start_time": snap["start_time"],
                    "expected_end": snap["expected_end"],
                },
                "candidates": [],
                "outcome": "NO_ALTERNATIVE",
                "new": None,
                "on_time": False,
                "reason": "The operation's scheduled time has already passed; it can no longer be recovered automatically.",
            })
            continue
        compatible = conn.execute(
            """
            SELECT autoclave_id, autoclave_name, capacity, status FROM autoclaves
            WHERE process_id = %s AND is_active ORDER BY autoclave_id
            """,
            (snap["process_id"],),
        ).fetchall()
        operational = [a for a in compatible if a["status"] in OPERATIONAL_STATUSES]
        out_of_service = [
            {
                "autoclave_id": a["autoclave_id"], "autoclave_name": a["autoclave_name"],
                "capacity": a["capacity"], "result": "OUT_OF_SERVICE",
                "reason": f"Autoclave is {a['status']}",
            }
            for a in compatible
            # The machine that just went down is implied; don't list it as a candidate.
            if a["status"] not in OPERATIONAL_STATUSES and a["autoclave_id"] != snap["autoclave_id"]
        ]

        # A planned batch keeps its original time on another machine when it
        # can (completion unchanged); an interrupted cycle restarts from now.
        preferred = None if interrupted or snap["start_time"] < now else snap["start_time"]
        booked, attempts = book_earliest(
            conn, snap["operation_id"], operational, now,
            timedelta(minutes=snap["duration_min"]), snap["contents"],
            replaces_batch_id=snap["batch_id"], preferred_start=preferred,
        )

        result = {
            "batch_id": snap["batch_id"],
            "operation_id": snap["operation_id"],
            "procedure_name": snap["procedure_name"],
            "process_name": snap["process_name"],
            "scheduled_start": snap["scheduled_start"],
            "deadline": snap["deadline"],
            "interrupted": interrupted,
            "batch_status": snap["status"],
            "load": snap["load"],
            "contents": snap["contents"],
            "original": {
                "autoclave_id": snap["autoclave_id"],
                "autoclave_name": snap["autoclave_name"],
                "start_time": snap["start_time"],
                "expected_end": snap["expected_end"],
            },
            "candidates": attempts + out_of_service,
        }
        if booked:
            result.update(
                outcome="REROUTED",
                new={
                    "batch_id": booked["batch_id"],
                    "autoclave_id": booked["autoclave_id"],
                    "autoclave_name": booked["autoclave_name"],
                    "start_time": booked["start_time"],
                    "expected_end": booked["expected_end"],
                },
                on_time=booked["expected_end"] <= snap["deadline"],
                reason=None,
            )
        else:
            result.update(
                outcome="NO_ALTERNATIVE", new=None, on_time=False,
                reason=_no_alternative_reason(result["candidates"]),
            )
        results.append(result)
    return results


def _no_alternative_reason(candidates: list[dict]) -> str:
    if not candidates:
        return "No other autoclave supports this sterilisation process."
    parts = [f"{c['autoclave_name']}: {c['reason']}" for c in candidates]
    return "No compatible autoclave can take this batch. " + "; ".join(parts)


def evaluate_operations(conn, operation_ids, previous: dict[int, str],
                        actor: dict | None = None) -> list[dict]:
    """Recompute operation status from its batches. Never moves the operation.

    The audit entry compares against ``previous`` (the status before the action),
    not the row's current status: triggers may set a transient AT_RISK mid-action
    that nobody ever saw, and the log should show the real change.
    """
    out = []
    for op_id in sorted(set(operation_ids)):
        op = conn.execute(
            """
            SELECT so.operation_id, so.scheduled_start, so.status, p.procedure_name
            FROM scheduled_operations so JOIN procedures p ON p.procedure_id = so.procedure_id
            WHERE so.operation_id = %s FOR UPDATE OF so
            """,
            (op_id,),
        ).fetchone()
        if op is None or op["status"] in ("IN_PROGRESS", "COMPLETED", "CANCELLED", "DELAYED"):
            continue

        batches = conn.execute(
            """
            SELECT b.batch_id, b.status, b.expected_end,
                   EXISTS (SELECT 1 FROM sterilisation_batches r WHERE r.replaces_batch_id = b.batch_id) AS replaced
            FROM sterilisation_batches b WHERE b.operation_id = %s
            """,
            (op_id,),
        ).fetchall()
        current = [b for b in batches if b["status"] in ("PLANNED", "RUNNING", "COMPLETED")]
        outstanding = [b for b in batches if b["status"] in ("AFFECTED", "FAILED") and not b["replaced"]]
        if not current and not outstanding:
            continue

        deadline = deadline_for(op["scheduled_start"])
        pending = [b for b in current if b["status"] != "COMPLETED"]
        ready_by = max((b["expected_end"] for b in current), default=None)
        late = [b for b in pending if b["expected_end"] > deadline]

        risk = None
        if outstanding:
            new_status, risk = "AT_RISK", "no_slot"
            ids = ", ".join(f"#{b['batch_id']}" for b in outstanding)
            reason = f"No feasible sterilisation cycle could be booked for batch {ids}."
        elif late:
            new_status, risk = "AT_RISK", "late"
            latest = max(b["expected_end"] for b in late)
            reason = (
                f"Sterile equipment expected ready {notifications.fmt_time(latest)}, after the "
                f"{notifications.fmt_time(deadline)} ready deadline ({READY_BUFFER_MIN}-min buffer before start)."
            )
        elif not pending:
            new_status, reason = "READY", "All sterilisation cycles completed."
        else:
            new_status, reason = "PLANNED", "On schedule."

        before = previous.get(op_id, op["status"])
        if new_status != op["status"]:
            conn.execute(
                "UPDATE scheduled_operations SET status = %s WHERE operation_id = %s",
                (new_status, op_id),
            )
        if new_status != before:
            audit.record(
                conn, audit.OPERATION_STATUS_CHANGED, "operation", op_id,
                f"Operation #{op_id} {op['procedure_name']}: {before} -> {new_status}. {reason}",
                actor=actor, operation_id=op_id,
                changes={"status": {"from": before, "to": new_status}, "reason": reason},
            )
        out.append({
            "operation_id": op_id,
            "procedure_name": op["procedure_name"],
            "scheduled_start": op["scheduled_start"],
            "deadline": deadline,
            "ready_by": ready_by,
            "previous_status": previous.get(op_id, op["status"]),
            "new_status": new_status,
            "on_schedule": new_status in ("PLANNED", "READY"),
            "reason": reason,
            "risk": risk,
        })
    return out


def _report(event: str, autoclave: dict, previous_status: str, new_status: str,
            now: datetime, actor: dict | None, batches: list[dict], operations: list[dict]) -> dict:
    return {
        "event": event,
        "occurred_at": now,
        "triggered_by": actor["username"] if actor else None,
        "autoclave": {
            "autoclave_id": autoclave["autoclave_id"],
            "autoclave_name": autoclave["autoclave_name"],
            "previous_status": previous_status,
            "new_status": new_status,
        },
        "batches": batches,
        "operations": operations,
        "summary": {
            "affected_batches": len(batches),
            "rerouted": sum(1 for b in batches if b["outcome"] == "REROUTED"),
            "no_alternative": sum(1 for b in batches if b["outcome"] == "NO_ALTERNATIVE"),
            "operations_on_schedule": sum(1 for o in operations if o["on_schedule"]),
            "operations_at_risk": sum(1 for o in operations if not o["on_schedule"]),
        },
    }


def _notify_revised_plan(conn, report: dict) -> None:
    """Plain-English revised plan for sterilisation staff (details are in the audit log)."""
    name = report["autoclave"]["autoclave_name"]
    title = {"FAILURE": f"Revised plan to approve: {name} stopped working",
             "MAINTENANCE": f"Revised plan to approve: {name} is in maintenance",
             "RESTORED": f"Revised plan to approve: {name} is working again"}[report["event"]]
    lines = []
    for b in report["batches"]:
        op = notifications.operation_text(b["procedure_name"], b["scheduled_start"])
        items = notifications.items_text(b.get("contents"))
        if b["outcome"] == "REROUTED":
            n = b["new"]
            line = (f"- {items} for the {op}: now on {n['autoclave_name']}, "
                    f"{notifications.fmt_window(n['start_time'], n['expected_end'])}")
            if b["interrupted"]:
                line += " (must be sterilised again)"
            if not b["on_time"]:
                line += ". This finishes after the equipment is needed"
            lines.append(line + ".")
        else:
            lines.append(f"- {items} for the {op}: no other machine is free. "
                         "Choose a machine and time under Operations Scheduled.")
    if not lines:
        title = {"FAILURE": f"{name} stopped working", "MAINTENANCE": f"{name} is in maintenance",
                 "RESTORED": f"{name} is working again"}[report["event"]]
        msg = "No planned cycles were affected, so there is nothing to approve."
    else:
        msg = ("These cycles have changed:\n" + "\n".join(lines)
               + "\nPlease review and approve the revised plan under Operations Scheduled "
               "before starting these cycles.")
    notifications.notify(conn, notifications.STAFF, "REVISED_PLAN", title, msg, None, report)


# ---------------------------------------------------------------------------
# Autoclave status changes
# ---------------------------------------------------------------------------

def _lock_autoclave(conn, autoclave_id: int) -> dict:
    ac = conn.execute(
        "SELECT autoclave_id, autoclave_name, status, is_active FROM autoclaves WHERE autoclave_id = %s FOR UPDATE",
        (autoclave_id,),
    ).fetchone()
    if ac is None:
        raise WorkflowError(f"Autoclave {autoclave_id} not found", 404)
    if not ac["is_active"]:
        raise WorkflowError(f"{ac['autoclave_name']} is deactivated")
    return ac


def _audit_report(conn, report: dict, actor: dict | None) -> None:
    """Record a machine status change and every replanning decision it caused."""
    ac = report["autoclave"]
    event = {"FAILURE": audit.MACHINE_FAILED, "MAINTENANCE": audit.MACHINE_MAINTENANCE,
             "RESTORED": audit.MACHINE_RESTORED}[report["event"]]
    s = report["summary"]
    audit.record(
        conn, event, "autoclave", ac["autoclave_id"],
        f"{ac['autoclave_name']}: {ac['previous_status']} -> {ac['new_status']}"
        + (f"; {s['affected_batches']} batch(es) affected, {s['rerouted']} rerouted, "
           f"{s['no_alternative']} without alternative" if s["affected_batches"] else ""),
        actor=actor, autoclave_id=ac["autoclave_id"],
        changes={"status": {"from": ac["previous_status"], "to": ac["new_status"]}, "summary": s},
    )
    retry = report["event"] == "RESTORED"  # batches were already FAILED/AFFECTED before
    for b in report["batches"]:
        if retry:
            prev = new_state = b.get("batch_status") or ("FAILED" if b["interrupted"] else "AFFECTED")
        elif b["interrupted"]:
            prev, new_state = "RUNNING", "FAILED"
        else:
            prev, new_state = "PLANNED", "AFFECTED"
        # Only a real transition is recorded; a retried batch keeps its status.
        status_change = {"status": {"from": prev, "to": new_state}} if prev != new_state else {}
        if b["interrupted"] and not retry:
            audit.record(
                conn, audit.CYCLE_FAILED, "batch", b["batch_id"],
                f"Batch #{b['batch_id']} (op #{b['operation_id']}) interrupted on "
                f"{b['original']['autoclave_name']}: RUNNING -> FAILED, load is NOT sterile",
                actor=actor, operation_id=b["operation_id"], batch_id=b["batch_id"],
                autoclave_id=b["original"]["autoclave_id"],
                changes=status_change,
            )
        if b["outcome"] == "REROUTED":
            n = b["new"]
            audit.record(
                conn, audit.BATCH_REROUTED, "batch", b["batch_id"],
                f"Batch #{b['batch_id']} (op #{b['operation_id']}, {prev}"
                + ("" if prev == new_state else f" -> {new_state}")
                + f") rerouted from {b['original']['autoclave_name']} to {n['autoclave_name']} as proposed batch "
                f"#{n['batch_id']} (PLANNED, awaiting approval), {notifications.fmt_time(n['start_time'])} -> "
                f"{notifications.fmt_time(n['expected_end'])}"
                + ("" if b["on_time"] else " (late)"),
                actor=actor, operation_id=b["operation_id"], batch_id=b["batch_id"],
                autoclave_id=n["autoclave_id"],
                changes={**status_change, "original": b["original"], "new": n, "on_time": b["on_time"]},
            )
        else:
            audit.record(
                conn, audit.NO_ALTERNATIVE, "batch", b["batch_id"],
                f"Batch #{b['batch_id']} (op #{b['operation_id']}, {prev}"
                + ("" if prev == new_state else f" -> {new_state}")
                + f"): no alternative. {b['reason']}",
                actor=actor, operation_id=b["operation_id"], batch_id=b["batch_id"],
                autoclave_id=b["original"]["autoclave_id"],
                changes={**status_change, "reason": b["reason"]},
            )


def take_out_of_service(conn, autoclave_id: int, new_status: str = "FAILED",
                        actor: dict | None = None, now: datetime | None = None) -> dict:
    """Simulate a failure (or planned maintenance) and recover automatically."""
    if new_status not in OUT_OF_SERVICE:
        raise WorkflowError(f"Status must be one of {OUT_OF_SERVICE}", 422)
    now = now or db_now(conn)
    ac = _lock_autoclave(conn, autoclave_id)
    if ac["status"] == new_status:
        raise WorkflowError(f"{ac['autoclave_name']} is already {new_status}")

    affected = conn.execute(
        """
        SELECT batch_id, operation_id FROM sterilisation_batches
        WHERE autoclave_id = %s AND status IN ('PLANNED', 'RUNNING')
        """,
        (autoclave_id,),
    ).fetchall()
    batch_ids = [r["batch_id"] for r in affected]
    op_ids = {r["operation_id"] for r in affected}
    previous = operation_statuses(conn, op_ids)

    # The trigger marks RUNNING -> FAILED, PLANNED -> AFFECTED, operations -> AT_RISK.
    conn.execute(
        "UPDATE autoclaves SET status = %s, available_from = NULL WHERE autoclave_id = %s",
        (new_status, autoclave_id),
    )

    batches = replan_batches(conn, batch_ids, now)
    operations = evaluate_operations(conn, op_ids, previous, actor)
    event = "FAILURE" if new_status == "FAILED" else "MAINTENANCE"
    report = _report(event, ac, ac["status"], new_status, now, actor, batches, operations)
    _audit_report(conn, report, actor)
    if new_status == "FAILED":
        notifications.notify_machine_failure(
            conn, ac, now, actor,
            moved=sum(1 for b in batches if b["outcome"] == "REROUTED"),
            without_machine=sum(1 for b in batches if b["outcome"] != "REROUTED"),
            interrupted=sum(1 for b in batches if b["interrupted"]),
        )
    if batches or new_status == "MAINTENANCE":
        _notify_revised_plan(conn, report)
    notifications.notify_operation_changes(conn, operations)
    return report


def restore_autoclave(conn, autoclave_id: int, actor: dict | None = None,
                      now: datetime | None = None) -> dict:
    """Return a machine to service and retry any batch still without a cycle."""
    now = now or db_now(conn)
    ac = _lock_autoclave(conn, autoclave_id)
    if ac["status"] not in OUT_OF_SERVICE:
        raise WorkflowError(f"{ac['autoclave_name']} is {ac['status']}, not out of service")

    conn.execute(
        "UPDATE autoclaves SET status = 'AVAILABLE', available_from = NULL WHERE autoclave_id = %s",
        (autoclave_id,),
    )
    batch_ids = outstanding_batch_ids(conn)
    op_ids = {s["operation_id"] for s in batch_snapshots(conn, batch_ids)}
    previous = operation_statuses(conn, op_ids)
    batches = replan_batches(conn, batch_ids, now)
    operations = evaluate_operations(conn, op_ids, previous, actor)
    report = _report("RESTORED", ac, ac["status"], "AVAILABLE", now, actor, batches, operations)
    _audit_report(conn, report, actor)
    notifications.notify_machine_restored(
        conn, ac, now, actor, rebooked=sum(1 for b in batches if b["outcome"] == "REROUTED"))
    if batches:
        _notify_revised_plan(conn, report)
        notifications.notify_operation_changes(conn, operations)
    return report


def set_autoclave_status(conn, autoclave_id: int, status: str, actor: dict | None = None,
                         now: datetime | None = None) -> dict:
    if status not in SETTABLE_STATUSES:
        raise WorkflowError(
            f"Status must be one of {SETTABLE_STATUSES}; RUNNING is set by starting a cycle", 422
        )
    if status == "AVAILABLE":
        return restore_autoclave(conn, autoclave_id, actor, now)
    return take_out_of_service(conn, autoclave_id, status, actor, now)


# ---------------------------------------------------------------------------
# Cycle confirmations
# ---------------------------------------------------------------------------

def _lock_batch(conn, batch_id: int) -> dict:
    batch = conn.execute(
        """
        SELECT b.batch_id, b.operation_id, b.autoclave_id, b.status, b.approved_at,
               b.start_time, b.expected_end, b.actual_start,
               a.status AS autoclave_status, a.autoclave_name, a.is_active AS autoclave_active,
               so.status AS operation_status, p.procedure_name
        FROM sterilisation_batches b
        JOIN autoclaves a ON a.autoclave_id = b.autoclave_id
        JOIN scheduled_operations so ON so.operation_id = b.operation_id
        JOIN procedures p ON p.procedure_id = so.procedure_id
        WHERE b.batch_id = %s FOR UPDATE OF b, a
        """,
        (batch_id,),
    ).fetchone()
    if batch is None:
        raise WorkflowError(f"Batch {batch_id} not found", 404)
    return batch


def start_cycle(conn, batch_id: int, now: datetime | None = None, actor: dict | None = None) -> dict:
    """Staff confirm the equipment is physically loaded and the cycle has started.

    Records the actual start time; the expected end follows from the
    process duration. This does not operate the machine.
    """
    now = now or db_now(conn)
    batch = _lock_batch(conn, batch_id)
    if batch["status"] != "PLANNED":
        raise WorkflowError(f"Batch #{batch_id} is {batch['status']}; only PLANNED batches can start")
    if batch["approved_at"] is None:
        raise WorkflowError(
            f"Batch #{batch_id} is part of a plan that has not been approved yet. "
            "Approve the plan under Operations Scheduled first."
        )
    if batch["operation_status"] in ("CANCELLED", "COMPLETED", "IN_PROGRESS"):
        raise WorkflowError(f"Operation #{batch['operation_id']} is {batch['operation_status']}")
    if batch["autoclave_status"] != "AVAILABLE":
        raise WorkflowError(f"{batch['autoclave_name']} is {batch['autoclave_status']}; it cannot start a cycle")
    running = conn.execute(
        "SELECT batch_id FROM sterilisation_batches WHERE autoclave_id = %s AND status = 'RUNNING'",
        (batch["autoclave_id"],),
    ).fetchone()
    if running:
        raise WorkflowError(f"{batch['autoclave_name']} is already running batch #{running['batch_id']}")

    previous = operation_statuses(conn, {batch["operation_id"]})
    try:
        with conn.transaction():
            # Trigger recomputes expected_end; EXCLUDE rejects an overlap.
            conn.execute(
                """
                UPDATE sterilisation_batches
                SET start_time = %s, actual_start = %s, started_by = %s, status = 'RUNNING'
                WHERE batch_id = %s
                """,
                (now, now, actor["user_id"] if actor else None, batch_id),
            )
            # Starting earlier widens the equipment busy window: re-run the
            # equipment-availability trigger on this batch's contents.
            conn.execute("UPDATE batch_contents SET quantity = quantity WHERE batch_id = %s", (batch_id,))
    except psycopg.errors.ExclusionViolation:
        raise WorkflowError(
            f"Cannot start batch #{batch_id} now: it would overlap another cycle planned on {batch['autoclave_name']}"
        )
    except psycopg.errors.RaiseException as exc:
        raise WorkflowError(f"Cannot start batch #{batch_id} now: {exc.diag.message_primary}")

    conn.execute("UPDATE autoclaves SET status = 'RUNNING' WHERE autoclave_id = %s", (batch["autoclave_id"],))
    expected_end = conn.execute(
        "SELECT expected_end FROM sterilisation_batches WHERE batch_id = %s", (batch_id,)
    ).fetchone()["expected_end"]
    audit.record(
        conn, audit.CYCLE_STARTED, "batch", batch_id,
        f"Batch #{batch_id} (op #{batch['operation_id']} {batch['procedure_name']}) loaded and started on "
        f"{batch['autoclave_name']} at {notifications.fmt_time(now)}; expected end "
        f"{notifications.fmt_time(expected_end)}",
        actor=actor, operation_id=batch["operation_id"], batch_id=batch_id,
        autoclave_id=batch["autoclave_id"],
        changes={"status": {"from": "PLANNED", "to": "RUNNING"}, "actual_start": now,
                 "expected_end": expected_end, "planned_start": batch["start_time"]},
    )
    ops = evaluate_operations(conn, [batch["operation_id"]], previous, actor)
    notifications.notify_operation_changes(conn, [o for o in ops if o["new_status"] != o["previous_status"]])
    return {"batch_id": batch_id, "status": "RUNNING", "actual_start": now,
            "expected_end": expected_end, "autoclave_id": batch["autoclave_id"], "operations": ops}


def complete_cycle(conn, batch_id: int, now: datetime | None = None, actor: dict | None = None) -> dict:
    """Staff confirm a cycle finished successfully: the equipment is sterile.

    Only a RUNNING cycle whose full duration has elapsed can be confirmed. A
    FAILED (interrupted) or AFFECTED batch can never be completed; its
    equipment needs a new, full cycle (the database enforces this too).
    """
    now = now or db_now(conn)
    batch = _lock_batch(conn, batch_id)
    if batch["status"] != "RUNNING":
        detail = ""
        if batch["status"] in ("FAILED", "AFFECTED"):
            detail = " The cycle was interrupted or never ran, so its load is not sterile; it needs a new cycle."
        raise WorkflowError(
            f"Batch #{batch_id} is {batch['status']}; only a RUNNING cycle can be marked completed.{detail}"
        )
    if now < batch["expected_end"]:
        remaining = int((batch["expected_end"] - now).total_seconds() // 60) + 1
        raise WorkflowError(
            f"Batch #{batch_id} has not run its full cycle yet: expected end "
            f"{notifications.fmt_time(batch['expected_end'])} (about {remaining} min left)."
        )
    previous = operation_statuses(conn, {batch["operation_id"]})
    conn.execute(
        """
        UPDATE sterilisation_batches SET status = 'COMPLETED', completed_at = %s, completed_by = %s
        WHERE batch_id = %s
        """,
        (now, actor["user_id"] if actor else None, batch_id),
    )
    conn.execute(
        """
        UPDATE autoclaves SET status = 'AVAILABLE'
        WHERE autoclave_id = %s AND status = 'RUNNING'
          AND NOT EXISTS (SELECT 1 FROM sterilisation_batches
                          WHERE autoclave_id = %s AND status = 'RUNNING')
        """,
        (batch["autoclave_id"], batch["autoclave_id"]),
    )
    audit.record(
        conn, audit.CYCLE_COMPLETED, "batch", batch_id,
        f"Batch #{batch_id} (op #{batch['operation_id']} {batch['procedure_name']}) confirmed completed on "
        f"{batch['autoclave_name']}: load is sterile",
        actor=actor, operation_id=batch["operation_id"], batch_id=batch_id,
        autoclave_id=batch["autoclave_id"],
        changes={"status": {"from": "RUNNING", "to": "COMPLETED"}, "completed_at": now},
    )
    ops = evaluate_operations(conn, [batch["operation_id"]], previous, actor)
    notifications.notify_operation_changes(conn, [o for o in ops if o["new_status"] != o["previous_status"]])
    return {"batch_id": batch_id, "status": "COMPLETED", "completed_at": now,
            "autoclave_id": batch["autoclave_id"], "operations": ops}
