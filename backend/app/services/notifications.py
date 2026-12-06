"""In-app notifications, addressed to a role.

Sterilisation staff receive new plans to approve, revised plans, machine
failures/restores, upcoming-cycle and cycle-due reminders. ENT schedulers are
told only what affects their operation: it may be delayed, it is back on
track, or its equipment is ready. All wording is plain English for
non-technical readers; the technical record is the audit log.
Every notification is written in the same transaction as the change it reports.
"""
from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi.encoders import jsonable_encoder
from psycopg.types.json import Jsonb

from app.config import settings
from app.services import clock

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


# ---------------------------------------------------------------------------
# Plain-English wording. Notifications tell people what they need to know or
# do; technical detail (batch ids, statuses, algorithms) belongs in the audit
# log, not here.
# ---------------------------------------------------------------------------

def _local(value: datetime) -> datetime:
    return value.astimezone(ZoneInfo(settings.display_timezone))


def fmt_clock(value: datetime | None) -> str:
    """'9:05 AM'."""
    if value is None:
        return "-"
    return _local(value).strftime("%I:%M %p").lstrip("0")


def fmt_day(value: datetime) -> str:
    """'today', 'tomorrow' or 'on 8 Dec'."""
    day = _local(value).date()
    today = clock.approx_now().astimezone(ZoneInfo(settings.display_timezone)).date()
    if day == today:
        return "today"
    if (day - today).days == 1:
        return "tomorrow"
    return "on " + _local(value).strftime("%d %b").lstrip("0")


def fmt_window(start: datetime, end: datetime) -> str:
    """'4:58 PM to 5:28 PM'."""
    return f"{fmt_clock(start)} to {fmt_clock(end)}"


def items_text(contents: list[dict]) -> str:
    """'1 Tonsillectomy Set and 2 OT Linen Pack'."""
    parts = [f"{c['quantity']} {c['equipment_name']}" for c in contents or []]
    if len(parts) <= 1:
        return "".join(parts) or "the equipment"
    return ", ".join(parts[:-1]) + " and " + parts[-1]


def operation_text(procedure_name: str, start: datetime) -> str:
    """'Tonsillectomy at 5:58 PM today'."""
    return f"{procedure_name} at {fmt_clock(start)} {fmt_day(start)}"


# --- Sterilisation staff ----------------------------------------------------

def notify_sterilisation_request(conn, operation: dict, batches: list[dict]) -> int:
    lines = [
        f"{'An' if operation['procedure_name'][:1].upper() in 'AEIOU' else 'A'} "
        f"{operation_text(operation['procedure_name'], operation['scheduled_start'])} needs sterile equipment. "
        f"Please check the plan and approve it under Operations Scheduled.",
        "",
        "Planned cycles:",
    ]
    for b in batches:
        lines.append(
            f"- {b['autoclave_name']}, {fmt_window(b['start_time'], b['expected_end'])}: "
            f"{items_text(b['contents'])}"
        )
    return notify(
        conn, STAFF, "STERILISATION_REQUEST",
        f"New plan to approve: {operation['procedure_name']} at {fmt_clock(operation['scheduled_start'])}",
        "\n".join(lines), operation["operation_id"],
        {"operation": operation, "batches": batches},
    )


def notify_cycle_upcoming(conn, b: dict, contents: list[dict]) -> int:
    return notify(
        conn, STAFF, "CYCLE_UPCOMING",
        f"Cycle starting soon on {b['autoclave_name']} at {fmt_clock(b['start_time'])}",
        f"At {fmt_clock(b['start_time'])}, load {items_text(contents)} into {b['autoclave_name']} "
        f"for the {operation_text(b['procedure_name'], b['scheduled_start'])}. "
        f"Press Start cycle once the machine is loaded and running.",
        b["operation_id"], {"batch_id": b["batch_id"]},
    )


def notify_cycle_due(conn, b: dict) -> int:
    return notify(
        conn, STAFF, "CYCLE_DUE",
        f"Check {b['autoclave_name']}: the cycle should be finished",
        f"The cycle on {b['autoclave_name']} for the {operation_text(b['procedure_name'], b['scheduled_start'])} "
        f"was due to finish at {fmt_clock(b['expected_end'])}. Check the load, then press Mark as completed. "
        f"If the cycle did not finish properly, press Report failure instead.",
        b["operation_id"], {"batch_id": b["batch_id"]},
    )


def notify_machine_failure(conn, autoclave: dict, when: datetime, actor: dict | None,
                           moved: int, without_machine: int, interrupted: int) -> int:
    who = f"{actor['name']} reported" if actor else "It was reported"
    lines = [f"{who} {autoclave['autoclave_name']} as not working at {fmt_clock(when)}. Do not use it until it is repaired."]
    if interrupted:
        lines.append("The load that was inside it is not sterile and has to be sterilised again.")
    if moved:
        lines.append(f"{moved} planned {'cycle has' if moved == 1 else 'cycles have'} been moved to other machines. "
                     "Please review and approve the revised plan.")
    if without_machine:
        lines.append(f"{without_machine} {'cycle' if without_machine == 1 else 'cycles'} could not be moved: "
                     f"choose a machine for {'it' if without_machine == 1 else 'them'} under Operations Scheduled.")
    if not (moved or without_machine or interrupted):
        lines.append("No planned cycles were affected.")
    return notify(
        conn, STAFF, "MACHINE_FAILURE", f"{autoclave['autoclave_name']} has stopped working",
        " ".join(lines), None, {"autoclave_id": autoclave["autoclave_id"]},
    )


def notify_machine_restored(conn, autoclave: dict, when: datetime, actor: dict | None, rebooked: int) -> int:
    who = f"{actor['name']} returned" if actor else "Returned"
    msg = f"{who} {autoclave['autoclave_name']} to service at {fmt_clock(when)}. It can be used again."
    if rebooked:
        msg += (f" {rebooked} {'cycle that was waiting for a machine now has' if rebooked == 1 else 'cycles that were waiting for a machine now have'} "
                "one. Please review and approve the revised plan.")
    return notify(
        conn, STAFF, "MACHINE_RESTORED", f"{autoclave['autoclave_name']} is working again",
        msg, None, {"autoclave_id": autoclave["autoclave_id"]},
    )


def notify_operation_cancelled(conn, operation_id: int, procedure_name: str, start: datetime) -> int:
    return notify(
        conn, STAFF, "REVISED_PLAN",
        f"Cancelled: {procedure_name} at {fmt_clock(start)}",
        f"The {operation_text(procedure_name, start)} has been cancelled. Its planned cycles were removed, "
        f"so do not load its equipment.",
        operation_id, None,
    )


# --- ENT scheduler ----------------------------------------------------------

def notify_delay_alert(conn, op: dict) -> int:
    when = f"{fmt_clock(op['scheduled_start'])} {op['procedure_name']} {fmt_day(op['scheduled_start'])}"
    if op.get("risk") == "late" and op.get("ready_by"):
        impact = (f" It is now expected to be ready at {fmt_clock(op['ready_by'])}, "
                  f"but it is needed by {fmt_clock(op['deadline'])}.")
    else:
        impact = " A sterilisation machine is not available and another one has not been found yet."
    return notify(
        conn, ENT, "DELAY_ALERT",
        f"May be delayed: {op['procedure_name']} at {fmt_clock(op['scheduled_start'])}",
        f"The equipment for your {when} may not be ready on time.{impact} "
        f"The sterilisation team is arranging an alternative. Your operation has not been moved; "
        f"we will let you know as soon as this is sorted.",
        op["operation_id"], op,
    )


def notify_delay_cleared(conn, op: dict) -> int:
    when = f"{fmt_clock(op['scheduled_start'])} {op['procedure_name']} {fmt_day(op['scheduled_start'])}"
    return notify(
        conn, ENT, "DELAY_CLEARED",
        f"Back on track: {op['procedure_name']} at {fmt_clock(op['scheduled_start'])}",
        f"Good news! The equipment for your {when} is back on track and will be ready in time. "
        f"No action is needed.",
        op["operation_id"], op,
    )


def notify_operation_ready(conn, op: dict) -> int:
    when = f"{fmt_clock(op['scheduled_start'])} {op['procedure_name']} {fmt_day(op['scheduled_start'])}"
    lead = "Good news! " if op.get("previous_status") == "AT_RISK" else ""
    return notify(
        conn, ENT, "OPERATION_READY",
        f"Equipment ready: {op['procedure_name']} at {fmt_clock(op['scheduled_start'])}",
        f"{lead}All equipment for your {when} is sterilised and ready. The operation can go ahead as planned.",
        op["operation_id"], op,
    )


def notify_operation_changes(conn, op_results: list[dict]) -> None:
    """ENT hears when an operation may be delayed, is back on track, or is ready."""
    for op in op_results:
        prev, new = op["previous_status"], op["new_status"]
        if new == "AT_RISK" and prev != "AT_RISK":
            notify_delay_alert(conn, op)
        elif new == "READY" and prev != "READY":
            notify_operation_ready(conn, op)
        elif prev == "AT_RISK" and new == "PLANNED":
            notify_delay_cleared(conn, op)
