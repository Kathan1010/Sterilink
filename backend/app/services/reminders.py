"""Time-based staff reminders, derived from the real batch records.

* CYCLE_UPCOMING: an approved, planned cycle is due to start within
  UPCOMING_LEAD_MIN minutes, so staff can load the autoclave.
* CYCLE_DUE: a running cycle has passed its expected end, so staff should
  check the batch and confirm completion (only staff can mark it completed).

Each reminder is sent once per batch: the batch row records when it was sent
(`upcoming_notified_at` / `due_notified_at`), claimed with a conditional
UPDATE so concurrent sweeps never duplicate one. `sweep` runs on a background
thread in the API process and before notification and autoclave reads.
"""
import logging
import threading
from datetime import datetime, timedelta

from app.db import get_conn
from app.services import audit, notifications
from app.services.scheduling import db_now

UPCOMING_LEAD_MIN = 15
SWEEP_SECONDS = 30

log = logging.getLogger(__name__)


def sweep(conn, now: datetime | None = None) -> dict:
    now = now or db_now(conn)
    upcoming = conn.execute(
        """
        UPDATE sterilisation_batches b SET upcoming_notified_at = %s
        FROM autoclaves a, scheduled_operations so, procedures p
        WHERE a.autoclave_id = b.autoclave_id AND so.operation_id = b.operation_id
          AND p.procedure_id = so.procedure_id
          AND b.status = 'PLANNED' AND b.approved_at IS NOT NULL
          AND b.upcoming_notified_at IS NULL
          AND b.start_time <= %s AND b.start_time > %s - interval '1 hour'
        RETURNING b.batch_id, b.operation_id, b.start_time, b.expected_end,
                  a.autoclave_name, p.procedure_name
        """,
        (now, now + timedelta(minutes=UPCOMING_LEAD_MIN), now),
    ).fetchall()
    for b in upcoming:
        contents = ", ".join(f"{c['quantity']}x {c['equipment_name']}" for c in _contents(conn, b["batch_id"]))
        notifications.notify(
            conn, notifications.STAFF, "CYCLE_UPCOMING",
            f"Upcoming cycle: batch #{b['batch_id']} on {b['autoclave_name']} at {notifications.fmt_time(b['start_time'])}",
            f"Load {contents} for operation #{b['operation_id']} {b['procedure_name']}, then press Start Cycle.",
            b["operation_id"], {"batch_id": b["batch_id"]},
        )

    due = conn.execute(
        """
        UPDATE sterilisation_batches b SET due_notified_at = %s
        FROM autoclaves a, scheduled_operations so, procedures p
        WHERE a.autoclave_id = b.autoclave_id AND so.operation_id = b.operation_id
          AND p.procedure_id = so.procedure_id
          AND b.status = 'RUNNING' AND b.due_notified_at IS NULL AND b.expected_end <= %s
        RETURNING b.batch_id, b.operation_id, b.autoclave_id, b.actual_start, b.expected_end,
                  a.autoclave_name, p.procedure_name
        """,
        (now, now),
    ).fetchall()
    for b in due:
        notifications.notify(
            conn, notifications.STAFF, "CYCLE_DUE",
            f"Check batch #{b['batch_id']} on {b['autoclave_name']}: cycle time has elapsed",
            f"The cycle started {notifications.fmt_time(b['actual_start'])} and was expected to end "
            f"{notifications.fmt_time(b['expected_end'])}. Check the load and indicators, then mark the "
            f"batch as completed, or report a failure if the cycle did not finish correctly.",
            b["operation_id"], {"batch_id": b["batch_id"]},
        )
        audit.record(
            conn, audit.CYCLE_DUE, "batch", b["batch_id"],
            f"Batch #{b['batch_id']} on {b['autoclave_name']} passed its expected end "
            f"{notifications.fmt_time(b['expected_end'])}; staff reminded to check it",
            operation_id=b["operation_id"], batch_id=b["batch_id"], autoclave_id=b["autoclave_id"],
        )
    return {"upcoming": [b["batch_id"] for b in upcoming], "due": [b["batch_id"] for b in due]}


def _contents(conn, batch_id):
    return conn.execute(
        """SELECT bc.quantity, e.equipment_name FROM batch_contents bc
           JOIN equipments e ON e.equipment_id = bc.equipment_id WHERE bc.batch_id = %s
           ORDER BY bc.equipment_id""",
        (batch_id,),
    ).fetchall()


def run_sweep() -> None:
    """One sweep in its own transaction. Never raises."""
    try:
        with get_conn() as conn:
            with conn.transaction():
                sweep(conn)
    except Exception:  # pragma: no cover - logged, retried next tick
        log.exception("reminder sweep failed")


_stop = threading.Event()


def start_background() -> None:
    def loop():
        while not _stop.wait(SWEEP_SECONDS):
            run_sweep()

    _stop.clear()
    threading.Thread(target=loop, name="reminder-sweep", daemon=True).start()


def stop_background() -> None:
    _stop.set()
