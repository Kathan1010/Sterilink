"""Autoclaves and batches: the sterilisation department's workflow.

Every action records a staff confirmation of something that physically
happened (equipment loaded, cycle finished, machine failed or repaired);
nothing here operates a machine. Actions are limited to sterilisation staff;
admins can read the overview.
"""
from fastapi import APIRouter, Depends, HTTPException

from app.auth import require_role
from app.db import get_conn
from app.schemas import BatchAssignment
from app.services import events, plans, reads, recovery, reminders
from app.services.scheduling import db_now

router = APIRouter(tags=["sterilisation"])

STAFF = require_role("STERILISATION_STAFF")
STAFF_OR_ADMIN = require_role("STERILISATION_STAFF", "ADMIN")


def _run(fn, *args, **kwargs):
    """Run one action in a single transaction; map domain errors."""
    with get_conn() as conn:
        try:
            with conn.transaction():
                return fn(conn, *args, **kwargs)
        except recovery.WorkflowError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc))


@router.get("/autoclaves")
def autoclave_overview(include_inactive: bool = False, user: dict = Depends(STAFF_OR_ADMIN)):
    """Every autoclave with its machine status, current cycle and upcoming batches."""
    reminders.run_sweep()
    with get_conn() as conn:
        now = db_now(conn)
        autoclaves = conn.execute(
            f"""
            SELECT a.autoclave_id, a.autoclave_name, a.capacity, a.status, a.is_active,
                   sp.process_id, sp.process_name, sp.temperature_c, sp.duration_min
            FROM autoclaves a JOIN sterilisation_processes sp ON sp.process_id = a.process_id
            {"" if include_inactive else "WHERE a.is_active"}
            ORDER BY a.autoclave_id
            """
        ).fetchall()
        ids = [a["autoclave_id"] for a in autoclaves]
        batches = reads.batches(conn, autoclave_ids=ids)

    for a in autoclaves:
        mine = [b for b in batches if b["autoclave_id"] == a["autoclave_id"]]
        a["current_batch"] = next((b for b in mine if b["status"] == "RUNNING"), None)
        a["upcoming_batches"] = [b for b in mine if b["status"] == "PLANNED"]
        a["recent_batches"] = sorted(
            [b for b in mine if b["status"] not in ("PLANNED", "RUNNING")],
            key=lambda b: b["expected_end"], reverse=True,
        )[:5]
        a["planned_count"] = len(a["upcoming_batches"])
        a["pending_approval"] = sum(1 for b in a["upcoming_batches"] if b["approved_at"] is None)
        cur = a["current_batch"]
        a["cycle_overdue"] = bool(cur and cur["expected_end"] <= now)
    return {"now": now, "autoclaves": autoclaves}


@router.post("/autoclaves/{autoclave_id}/report-failure")
def report_failure(autoclave_id: int, user: dict = Depends(STAFF)):
    """Mark the machine failed, find affected batches and operations, book
    compatible alternatives and send the revised plan for approval."""
    report = _run(recovery.take_out_of_service, autoclave_id, "FAILED", actor=user)
    events.log_simulation_report(report, user["user_id"])
    return report


@router.post("/autoclaves/{autoclave_id}/maintenance")
def start_maintenance(autoclave_id: int, user: dict = Depends(STAFF)):
    report = _run(recovery.take_out_of_service, autoclave_id, "MAINTENANCE", actor=user)
    events.log_simulation_report(report, user["user_id"])
    return report


@router.post("/autoclaves/{autoclave_id}/restore")
def restore_machine(autoclave_id: int, user: dict = Depends(STAFF)):
    """Return a machine to service after maintenance/repair."""
    report = _run(recovery.restore_autoclave, autoclave_id, actor=user)
    events.log_simulation_report(report, user["user_id"])
    return report


@router.post("/batches/{batch_id}/start")
def start_cycle(batch_id: int, user: dict = Depends(STAFF)):
    """Staff confirm the equipment is loaded and the cycle has started."""
    result = _run(recovery.start_cycle, batch_id, actor=user)
    events.log_cycle(events.CYCLE_STARTED, result, None, user["user_id"])
    return result


@router.post("/batches/{batch_id}/complete")
def complete_cycle(batch_id: int, user: dict = Depends(STAFF)):
    """Staff confirm the cycle finished successfully: the load is sterile."""
    result = _run(recovery.complete_cycle, batch_id, actor=user)
    events.log_cycle(events.CYCLE_COMPLETED, result, None, user["user_id"])
    return result


@router.get("/batches/{batch_id}/options")
def batch_options(batch_id: int, user: dict = Depends(STAFF)):
    return _run(plans.batch_options, batch_id)


@router.put("/batches/{batch_id}/assignment")
def reassign_batch(batch_id: int, body: BatchAssignment, user: dict = Depends(STAFF)):
    result = _run(plans.reassign_batch, batch_id, body.autoclave_id, body.start_time, actor=user)
    events.log_event(events.BATCH_REASSIGNED, actor_user_id=user["user_id"],
                     operation_id=result["operations"][0]["operation_id"] if result["operations"] else None,
                     batch_id=result["batch_id"], autoclave_id=body.autoclave_id,
                     payload={"start_time": result["start_time"], "replaces_batch_id": result["replaces_batch_id"]})
    return result


@router.get("/replans/latest")
def latest_replan(user: dict = Depends(STAFF_OR_ADMIN)):
    """The most recent replanning report (stored with the revised-plan notice)."""
    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT details FROM notifications
            WHERE kind = 'REVISED_PLAN' AND details ? 'summary'
            ORDER BY created_at DESC, notification_id DESC LIMIT 1
            """
        ).fetchone()
    return row["details"] if row else None
