"""In-app notifications, addressed to a role.

Sterilisation staff receive new batch assignments (sterilisation requests),
revised plans, machine failures/restores, upcoming-cycle and cycle-due
reminders. ENT schedulers are notified when an operation becomes at risk of
delay (and again if that risk clears), when its plan is approved, and when all
of its sterilisation batches are complete (the operation is READY).
Every notification is written in the same transaction as the change it reports.
"""
from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi.encoders import jsonable_encoder
from psycopg.types.json import Jsonb

from app.config import settings

STAFF = "STERILISATION_STAFF"
ENT = "ENT_SCHEDULER"


def fmt_time(value: datetime | None) -> str:
    if value is None:
        return "-"
    return value.astimezone(ZoneInfo(settings.display_timezone)).strftime("%d %b %H:%M")


def notify(conn, recipient_role: str, kind: str, title: str, message: str,
           operation_id: int | None = None, details: dict | None = None) -> int:
    row = conn.execute(
        """
        INSERT INTO notifications (recipient_role, kind, operation_id, title, message, details)
        VALUES (%s, %s, %s, %s, %s, %s)
        RETURNING notification_id
        """,
        (recipient_role, kind, operation_id, title[:200], message,
         Jsonb(jsonable_encoder(details)) if details is not None else None),
    ).fetchone()
    return row["notification_id"]


def notify_sterilisation_request(conn, operation: dict, batches: list[dict]) -> int:
    lines = [
        f"Operation #{operation['operation_id']} {operation['procedure_name']} "
        f"starts {fmt_time(operation['scheduled_start'])}.",
        "Sterilisation plan:",
    ]
    for b in batches:
        contents = ", ".join(f"{c['quantity']}x {c['equipment_name']}" for c in b["contents"])
        lines.append(
            f"- Batch #{b['batch_id']} on {b['autoclave_name']} "
            f"{fmt_time(b['start_time'])} -> {fmt_time(b['expected_end'])}: {contents}"
        )
    return notify(
        conn, STAFF, "STERILISATION_REQUEST",
        f"New sterilisation request: operation #{operation['operation_id']} {operation['procedure_name']}",
        "\n".join(lines), operation["operation_id"],
        {"operation": operation, "batches": batches},
    )


def notify_delay_alert(conn, op: dict) -> int:
    return notify(
        conn, ENT, "DELAY_ALERT",
        f"Operation #{op['operation_id']} {op['procedure_name']} is at risk of delay",
        f"Scheduled start {fmt_time(op['scheduled_start'])}. {op['reason']} "
        f"The operation has NOT been rescheduled; please review with the sterilisation department.",
        op["operation_id"], op,
    )


def notify_delay_cleared(conn, op: dict) -> int:
    return notify(
        conn, ENT, "DELAY_CLEARED",
        f"Operation #{op['operation_id']} {op['procedure_name']} is back on schedule",
        f"Sterile equipment is now expected ready by {fmt_time(op['ready_by'])}, "
        f"in time for the {fmt_time(op['scheduled_start'])} start.",
        op["operation_id"], op,
    )


def notify_operation_ready(conn, op: dict) -> int:
    return notify(
        conn, ENT, "OPERATION_READY",
        f"Operation #{op['operation_id']} {op['procedure_name']} is ready",
        f"All required sterilisation batches were completed and confirmed by sterilisation staff. "
        f"Sterile equipment is ready for the {fmt_time(op['scheduled_start'])} start.",
        op["operation_id"], op,
    )


def notify_plan_approved(conn, operation: dict, batch_count: int, approver: dict) -> int:
    return notify(
        conn, ENT, "PLAN_APPROVED",
        f"Sterilisation plan approved: operation #{operation['operation_id']} {operation['procedure_name']}",
        f"{approver['name']} approved {batch_count} sterilisation "
        f"{'batch' if batch_count == 1 else 'batches'} for the {fmt_time(operation['scheduled_start'])} start.",
        operation["operation_id"],
        {"operation_id": operation["operation_id"], "batch_count": batch_count},
    )


def notify_operation_changes(conn, op_results: list[dict]) -> None:
    """ENT hears about operations at risk, recovered, or ready (all batches done)."""
    for op in op_results:
        if op["new_status"] == "AT_RISK":
            notify_delay_alert(conn, op)
        elif op["new_status"] == "READY" and op["previous_status"] != "READY":
            notify_operation_ready(conn, op)
        elif op["previous_status"] == "AT_RISK" and op["new_status"] == "PLANNED":
            notify_delay_cleared(conn, op)
