"""Sterilisation cycle simulation and automatic failure recovery.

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
* Operations are re-evaluated: on schedule -> PLANNED, otherwise AT_RISK.
  Operations are never rescheduled automatically.
"""
from datetime import datetime, timedelta

import psycopg

from app.services import notifications
from app.services.scheduling import (
    OPERATIONAL_STATUSES,
    READY_BUFFER_MIN,
    book_earliest,
    db_now,
    deadline_for,
)

OUT_OF_SERVICE = ("FAILED", "MAINTENANCE")
SETTABLE_STATUSES = ("AVAILABLE", "FAILED", "MAINTENANCE")


class SimulationError(Exception):
    def __init__(self, message: str, status_code: int = 409):
        super().__init__(message)
        self.status_code = status_code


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
            WHERE process_id = %s ORDER BY autoclave_id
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


def evaluate_operations(conn, operation_ids, previous: dict[int, str]) -> list[dict]:
    """Recompute operation status from its batches. Never moves the operation."""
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
        if op is None or op["status"] in ("COMPLETED", "CANCELLED", "DELAYED"):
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

        if outstanding:
            new_status = "AT_RISK"
            ids = ", ".join(f"#{b['batch_id']}" for b in outstanding)
            reason = f"No feasible sterilisation cycle could be booked for batch {ids}."
        elif late:
            new_status = "AT_RISK"
            latest = max(b["expected_end"] for b in late)
            reason = (
                f"Sterile equipment expected ready {notifications.fmt_time(latest)}, after the "
                f"{notifications.fmt_time(deadline)} ready deadline ({READY_BUFFER_MIN}-min buffer before start)."
            )
        elif not pending:
            new_status, reason = "READY", "All sterilisation cycles completed."
        else:
            new_status, reason = "PLANNED", "On schedule."

        if new_status != op["status"]:
            conn.execute(
                "UPDATE scheduled_operations SET status = %s WHERE operation_id = %s",
                (new_status, op_id),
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
    s = report["summary"]
    name = report["autoclave"]["autoclave_name"]
    verb = {"FAILURE": "failed", "MAINTENANCE": "taken into maintenance",
            "RESTORED": "restored"}[report["event"]]
    title = f"Revised plan: {name} {verb}"
    if s["affected_batches"]:
        title += f" ({s['rerouted']} rerouted, {s['no_alternative']} without alternative)"
    lines = []
    for b in report["batches"]:
        head = f"Batch #{b['batch_id']} (op #{b['operation_id']} {b['procedure_name']})"
        if b["interrupted"]:
            head += " - interrupted cycle, NOT sterile"
        if b["outcome"] == "REROUTED":
            n = b["new"]
            lines.append(
                f"{head}: new cycle #{n['batch_id']} on {n['autoclave_name']} "
                f"{notifications.fmt_time(n['start_time'])} -> {notifications.fmt_time(n['expected_end'])}"
                + ("" if b["on_time"] else " (LATE)")
            )
        else:
            lines.append(f"{head}: NO feasible alternative. {b['reason']}")
    for o in report["operations"]:
        lines.append(f"Operation #{o['operation_id']} {o['procedure_name']}: {o['new_status']} - {o['reason']}")
    if not lines:
        lines.append("No sterilisation batches were affected.")
    notifications.notify(conn, notifications.STAFF, "REVISED_PLAN", title, "\n".join(lines), None, report)


# ---------------------------------------------------------------------------
# Autoclave status changes
# ---------------------------------------------------------------------------

def _lock_autoclave(conn, autoclave_id: int) -> dict:
    ac = conn.execute(
        "SELECT autoclave_id, autoclave_name, status FROM autoclaves WHERE autoclave_id = %s FOR UPDATE",
        (autoclave_id,),
    ).fetchone()
    if ac is None:
        raise SimulationError(f"Autoclave {autoclave_id} not found", 404)
    return ac


def take_out_of_service(conn, autoclave_id: int, new_status: str = "FAILED",
                        actor: dict | None = None, now: datetime | None = None) -> dict:
    """Simulate a failure (or planned maintenance) and recover automatically."""
    if new_status not in OUT_OF_SERVICE:
        raise SimulationError(f"Status must be one of {OUT_OF_SERVICE}", 422)
    now = now or db_now(conn)
    ac = _lock_autoclave(conn, autoclave_id)
    if ac["status"] == new_status:
        raise SimulationError(f"{ac['autoclave_name']} is already {new_status}")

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
    operations = evaluate_operations(conn, op_ids, previous)
    event = "FAILURE" if new_status == "FAILED" else "MAINTENANCE"
    report = _report(event, ac, ac["status"], new_status, now, actor, batches, operations)
    _notify_revised_plan(conn, report)
    notifications.notify_operation_changes(conn, operations)
    return report


def restore_autoclave(conn, autoclave_id: int, actor: dict | None = None,
                      now: datetime | None = None) -> dict:
    """Return a machine to service and retry any batch still without a cycle."""
    now = now or db_now(conn)
    ac = _lock_autoclave(conn, autoclave_id)
    if ac["status"] not in OUT_OF_SERVICE:
        raise SimulationError(f"{ac['autoclave_name']} is {ac['status']}, not out of service")

    conn.execute(
        "UPDATE autoclaves SET status = 'AVAILABLE', available_from = NULL WHERE autoclave_id = %s",
        (autoclave_id,),
    )
    batch_ids = outstanding_batch_ids(conn)
    op_ids = {s["operation_id"] for s in batch_snapshots(conn, batch_ids)}
    previous = operation_statuses(conn, op_ids)
    batches = replan_batches(conn, batch_ids, now)
    operations = evaluate_operations(conn, op_ids, previous)
    report = _report("RESTORED", ac, ac["status"], "AVAILABLE", now, actor, batches, operations)
    if batches:
        _notify_revised_plan(conn, report)
        notifications.notify_operation_changes(conn, operations)
    return report


def set_autoclave_status(conn, autoclave_id: int, status: str, actor: dict | None = None,
                         now: datetime | None = None) -> dict:
    if status not in SETTABLE_STATUSES:
        raise SimulationError(
            f"Status must be one of {SETTABLE_STATUSES}; RUNNING is set by starting a cycle", 422
        )
    if status == "AVAILABLE":
        return restore_autoclave(conn, autoclave_id, actor, now)
    return take_out_of_service(conn, autoclave_id, status, actor, now)


# ---------------------------------------------------------------------------
# Cycle simulation
# ---------------------------------------------------------------------------

def _lock_batch(conn, batch_id: int) -> dict:
    batch = conn.execute(
        """
        SELECT b.batch_id, b.operation_id, b.autoclave_id, b.status, a.status AS autoclave_status,
               a.autoclave_name
        FROM sterilisation_batches b JOIN autoclaves a ON a.autoclave_id = b.autoclave_id
        WHERE b.batch_id = %s FOR UPDATE OF b, a
        """,
        (batch_id,),
    ).fetchone()
    if batch is None:
        raise SimulationError(f"Batch {batch_id} not found", 404)
    return batch


def start_cycle(conn, batch_id: int, now: datetime | None = None) -> dict:
    """Load the autoclave and start the cycle now."""
    now = now or db_now(conn)
    batch = _lock_batch(conn, batch_id)
    if batch["status"] != "PLANNED":
        raise SimulationError(f"Batch #{batch_id} is {batch['status']}; only PLANNED batches can start")
    if batch["autoclave_status"] != "AVAILABLE":
        raise SimulationError(f"{batch['autoclave_name']} is {batch['autoclave_status']}; it cannot start a cycle")
    running = conn.execute(
        "SELECT batch_id FROM sterilisation_batches WHERE autoclave_id = %s AND status = 'RUNNING'",
        (batch["autoclave_id"],),
    ).fetchone()
    if running:
        raise SimulationError(f"{batch['autoclave_name']} is already running batch #{running['batch_id']}")

    previous = operation_statuses(conn, {batch["operation_id"]})
    try:
        with conn.transaction():
            # Trigger recomputes expected_end; EXCLUDE rejects an overlap.
            conn.execute(
                "UPDATE sterilisation_batches SET start_time = %s, status = 'RUNNING' WHERE batch_id = %s",
                (now, batch_id),
            )
            # Starting earlier widens the equipment busy window: re-run the
            # equipment-availability trigger on this batch's contents.
            conn.execute("UPDATE batch_contents SET quantity = quantity WHERE batch_id = %s", (batch_id,))
    except psycopg.errors.ExclusionViolation:
        raise SimulationError(
            f"Cannot start batch #{batch_id} now: it would overlap another cycle planned on {batch['autoclave_name']}"
        )
    except psycopg.errors.RaiseException as exc:
        raise SimulationError(f"Cannot start batch #{batch_id} now: {exc.diag.message_primary}")

    conn.execute("UPDATE autoclaves SET status = 'RUNNING' WHERE autoclave_id = %s", (batch["autoclave_id"],))
    ops = evaluate_operations(conn, [batch["operation_id"]], previous)
    notifications.notify_operation_changes(conn, [o for o in ops if o["new_status"] != o["previous_status"]])
    return {"batch_id": batch_id, "status": "RUNNING", "operations": ops}


def complete_cycle(conn, batch_id: int) -> dict:
    """A validated, uninterrupted cycle finished: the equipment is sterile."""
    batch = _lock_batch(conn, batch_id)
    if batch["status"] != "RUNNING":
        raise SimulationError(
            f"Batch #{batch_id} is {batch['status']}; only a RUNNING cycle can complete"
        )
    previous = operation_statuses(conn, {batch["operation_id"]})
    conn.execute("UPDATE sterilisation_batches SET status = 'COMPLETED' WHERE batch_id = %s", (batch_id,))
    conn.execute(
        """
        UPDATE autoclaves SET status = 'AVAILABLE'
        WHERE autoclave_id = %s AND status = 'RUNNING'
          AND NOT EXISTS (SELECT 1 FROM sterilisation_batches
                          WHERE autoclave_id = %s AND status = 'RUNNING')
        """,
        (batch["autoclave_id"], batch["autoclave_id"]),
    )
    ops = evaluate_operations(conn, [batch["operation_id"]], previous)
    notifications.notify_operation_changes(conn, [o for o in ops if o["new_status"] != o["previous_status"]])
    return {"batch_id": batch_id, "status": "COMPLETED", "operations": ops}
