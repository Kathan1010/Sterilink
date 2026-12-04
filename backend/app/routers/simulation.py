"""Simulation endpoints: drive the sterilisation workflow against the real
database without autoclave hardware. Reads are open to every role; actions
are limited to sterilisation staff and admins."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.auth import require_role
from app.db import get_conn
from app.services import events, recovery
from app.services.scheduling import deadline_for

router = APIRouter(prefix="/simulation", tags=["simulation"])

ANY_ROLE = require_role("ENT_SCHEDULER", "STERILISATION_STAFF", "ADMIN")
OPERATOR = require_role("STERILISATION_STAFF", "ADMIN")


class StatusChange(BaseModel):
    status: str


def _run(fn, *args, **kwargs):
    """Run one simulation action in a single transaction; map domain errors."""
    with get_conn() as conn:
        try:
            with conn.transaction():
                return fn(conn, *args, **kwargs)
        except recovery.SimulationError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc))


@router.get("/state")
def simulation_state(user: dict = Depends(ANY_ROLE)):
    with get_conn() as conn:
        now = conn.execute("SELECT now() AS now").fetchone()["now"]
        autoclaves = conn.execute(
            """
            SELECT a.autoclave_id, a.autoclave_name, a.capacity, a.status, a.available_from,
                   sp.process_name, sp.temperature_c, sp.duration_min
            FROM autoclaves a JOIN sterilisation_processes sp ON sp.process_id = a.process_id
            ORDER BY a.autoclave_id
            """
        ).fetchall()
        batches = conn.execute(
            """
            SELECT b.batch_id, b.operation_id, b.autoclave_id, a.autoclave_name, sp.process_name,
                   b.start_time, b.expected_end, b.status, b.replaces_batch_id,
                   r.batch_id AS replaced_by_batch_id,
                   so.scheduled_start, so.status AS operation_status, p.procedure_name,
                   COALESCE(SUM(bc.quantity), 0)::int AS load, a.capacity
            FROM sterilisation_batches b
            JOIN autoclaves a ON a.autoclave_id = b.autoclave_id
            JOIN sterilisation_processes sp ON sp.process_id = a.process_id
            JOIN scheduled_operations so ON so.operation_id = b.operation_id
            JOIN procedures p ON p.procedure_id = so.procedure_id
            LEFT JOIN sterilisation_batches r ON r.replaces_batch_id = b.batch_id
            LEFT JOIN batch_contents bc ON bc.batch_id = b.batch_id
            GROUP BY b.batch_id, a.autoclave_id, sp.process_id, so.operation_id, p.procedure_id, r.batch_id
            ORDER BY b.start_time, b.batch_id
            """
        ).fetchall()
        contents = conn.execute(
            """
            SELECT bc.batch_id, bc.equipment_id, e.equipment_name, e.category, bc.quantity
            FROM batch_contents bc JOIN equipments e ON e.equipment_id = bc.equipment_id
            ORDER BY bc.batch_id, bc.equipment_id
            """
        ).fetchall()

    by_batch: dict[int, list] = {}
    for c in contents:
        by_batch.setdefault(c["batch_id"], []).append(c)
    for b in batches:
        b["contents"] = by_batch.get(b["batch_id"], [])
        b["deadline"] = deadline_for(b["scheduled_start"])
        b["on_time"] = b["expected_end"] <= b["deadline"]

    for a in autoclaves:
        mine = [b for b in batches if b["autoclave_id"] == a["autoclave_id"]]
        a["current_batch"] = next((b for b in mine if b["status"] == "RUNNING"), None)
        a["next_batch"] = next((b for b in mine if b["status"] == "PLANNED"), None)
        a["planned_count"] = sum(1 for b in mine if b["status"] == "PLANNED")

    return {"now": now, "autoclaves": autoclaves, "batches": batches}


@router.post("/autoclaves/{autoclave_id}/fail")
def fail_autoclave(autoclave_id: int, user: dict = Depends(OPERATOR)):
    """Simulate an autoclave breakdown and automatically reroute its work."""
    report = _run(recovery.take_out_of_service, autoclave_id, "FAILED", actor=user)
    events.log_simulation_report(report, user["user_id"])
    return report


@router.post("/autoclaves/{autoclave_id}/status")
def change_autoclave_status(autoclave_id: int, body: StatusChange, user: dict = Depends(OPERATOR)):
    """AVAILABLE restores a machine (and retries unresolved batches);
    FAILED / MAINTENANCE take it out of service and trigger rerouting."""
    report = _run(recovery.set_autoclave_status, autoclave_id, body.status.upper(), actor=user)
    events.log_simulation_report(report, user["user_id"])
    return report


@router.post("/batches/{batch_id}/start")
def start_batch(batch_id: int, user: dict = Depends(OPERATOR)):
    result = _run(recovery.start_cycle, batch_id)
    events.log_cycle(events.CYCLE_STARTED, result, None, user["user_id"])
    return result


@router.post("/batches/{batch_id}/complete")
def complete_batch(batch_id: int, user: dict = Depends(OPERATOR)):
    result = _run(recovery.complete_cycle, batch_id)
    events.log_cycle(events.CYCLE_COMPLETED, result, None, user["user_id"])
    return result


@router.get("/replans/latest")
def latest_replan(user: dict = Depends(ANY_ROLE)):
    """The most recent replanning report (stored with the revised-plan notice)."""
    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT details FROM notifications
            WHERE kind = 'REVISED_PLAN' AND details IS NOT NULL
            ORDER BY created_at DESC, notification_id DESC LIMIT 1
            """
        ).fetchone()
    return row["details"] if row else None
