from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.auth import require_role
from app.db import get_conn
from app.schemas import BatchOut, OperationCreate, OperationOut, OperationPlanResult, PatientOut
from app.services import audit, events, notifications, plans, reads
from app.services.notifications import notify_operation_changes, notify_sterilisation_request
from app.services.planner import PlanningError, plan_operation
from app.services.recovery import WorkflowError, batch_contents, evaluate_operations
from app.services.scheduling import db_now

router = APIRouter(prefix="/operations", tags=["operations"])

SCHEDULER = require_role("ENT_SCHEDULER")
STAFF = require_role("STERILISATION_STAFF")
ANY_ROLE = require_role("ENT_SCHEDULER", "STERILISATION_STAFF", "ADMIN")

OPERATION_STATUSES = ("SCHEDULED", "PLANNED", "READY", "AT_RISK", "DELAYED",
                      "IN_PROGRESS", "COMPLETED", "CANCELLED")


def _fetch_operation_out(conn, operation_id: int) -> OperationOut:
    rows = reads.operations(conn, operation_id=operation_id)
    if not rows:
        raise HTTPException(status_code=404, detail="Operation not found")
    return OperationOut(**rows[0])


def _fetch_batches(conn, operation_id: int) -> list[BatchOut]:
    return [BatchOut(**b) for b in sorted(reads.batches(conn, operation_ids=[operation_id]),
                                          key=lambda b: b["batch_id"])]


def _run(fn, *args, **kwargs):
    with get_conn() as conn:
        try:
            with conn.transaction():
                return fn(conn, *args, **kwargs)
        except WorkflowError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc))


@router.post("", response_model=OperationPlanResult, status_code=status.HTTP_201_CREATED)
def register_operation(body: OperationCreate, user: dict = Depends(SCHEDULER)):
    with get_conn() as conn:
        procedure = conn.execute(
            "SELECT procedure_id, procedure_name, is_active FROM procedures WHERE procedure_id = %s",
            (body.procedure_id,),
        ).fetchone()
        if procedure is None:
            raise HTTPException(status_code=422, detail=f"Unknown procedure_id {body.procedure_id}")
        if not procedure["is_active"]:
            raise HTTPException(status_code=422, detail=f"{procedure['procedure_name']} is deactivated")
        if body.scheduled_start <= db_now(conn):
            raise HTTPException(status_code=422, detail="scheduled_start must be in the future")

        with conn.transaction():
            if body.new_patient is not None:
                patient = conn.execute(
                    """
                    INSERT INTO patients (patient_number, full_name)
                    VALUES (%s, %s)
                    ON CONFLICT (lower(patient_number)) DO NOTHING
                    RETURNING patient_id, patient_number, full_name
                    """,
                    (body.new_patient.patient_number, body.new_patient.full_name),
                ).fetchone()
                if patient is None:
                    raise HTTPException(status_code=409, detail="That patient ID already exists. Select the existing patient.")
            else:
                patient = conn.execute(
                    "SELECT patient_id, patient_number, full_name FROM patients WHERE patient_id = %s",
                    (body.patient_id,),
                ).fetchone()
                if patient is None:
                    raise HTTPException(status_code=422, detail="The selected patient could not be found")

            operation = conn.execute(
                """
                INSERT INTO scheduled_operations (procedure_id, user_id, scheduled_start, patient_id)
                VALUES (%s, %s, %s, %s)
                RETURNING operation_id
                """,
                (body.procedure_id, user["user_id"], body.scheduled_start, patient["patient_id"]),
            ).fetchone()
            operation_id = operation["operation_id"]
            audit.record(
                conn, audit.OPERATION_SCHEDULED, "operation", operation_id,
                f"Operation #{operation_id} {procedure['procedure_name']} scheduled for "
                f"{notifications.fmt_time(body.scheduled_start)}",
                actor=user, operation_id=operation_id,
                changes={"procedure_id": body.procedure_id, "scheduled_start": body.scheduled_start},
            )

    planning_status = "planned"
    message = None
    with get_conn() as conn:
        try:
            with conn.transaction():
                batch_ids = plan_operation(conn, operation_id)
                # PLANNED, or AT_RISK if even the best slot misses the ready deadline.
                op_results = evaluate_operations(conn, [operation_id], {operation_id: "SCHEDULED"}, user)
                planned = [b for b in reads.batches(conn, operation_ids=[operation_id]) if b["batch_id"] in batch_ids]
                audit.record(
                    conn, audit.PLAN_GENERATED, "operation", operation_id,
                    f"Proposed plan for operation #{operation_id}: "
                    + ", ".join(f"batch #{b['batch_id']} on {b['autoclave_name']} "
                                f"{notifications.fmt_time(b['start_time'])}" for b in planned)
                    + "; awaiting staff approval",
                    actor=user, operation_id=operation_id, changes={"batch_ids": batch_ids},
                )
                # The sterilisation department receives the request (new batch assignments).
                notify_sterilisation_request(
                    conn,
                    _fetch_operation_out(conn, operation_id).model_dump(),
                    [{**b, "contents": batch_contents(conn, b["batch_id"])} for b in planned],
                )
                # ENT is notified only when the operation is at risk.
                notify_operation_changes(conn, op_results)
        except PlanningError as exc:
            planning_status = "failed"
            message = str(exc)
            with conn.transaction():
                audit.record(conn, audit.PLANNING_FAILED, "operation", operation_id,
                             f"Planning failed for operation #{operation_id}: {message}",
                             actor=user, operation_id=operation_id)

    with get_conn() as conn:
        operation_out = _fetch_operation_out(conn, operation_id)
        batches = _fetch_batches(conn, operation_id)

    # History log (best-effort mirror): the operation was scheduled and a plan sent.
    events.log_operation_scheduled(
        operation_out.model_dump(), planning_status,
        [b.model_dump() for b in batches], user["user_id"],
    )

    return OperationPlanResult(
        operation=operation_out,
        planning_status=planning_status,
        message=message,
        batches=batches,
        patient=patient,
    )


@router.get("", response_model=list[OperationOut])
def list_operations(
    status_: list[str] | None = Query(None, alias="status"),
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    q: str | None = None,
    upcoming: bool = False,
    user: dict = Depends(ANY_ROLE),
):
    statuses = None
    if status_:
        statuses = [s.strip().upper() for part in status_ for s in part.split(",") if s.strip()]
        bad = [s for s in statuses if s not in OPERATION_STATUSES]
        if bad:
            raise HTTPException(status_code=422, detail=f"Unknown status: {', '.join(bad)}")
    if date_from and date_to and date_to <= date_from:
        raise HTTPException(status_code=422, detail="date_to must be after date_from")
    with get_conn() as conn:
        rows = reads.operations(
            conn, statuses=statuses, date_from=date_from, date_to=date_to, q=q,
            upcoming_since=db_now(conn) if upcoming else None,
        )
    return [OperationOut(**row) for row in rows]


@router.get("/patients", response_model=list[PatientOut])
def list_patients(user: dict = Depends(SCHEDULER)):
    with get_conn() as conn:
        return conn.execute(
            "SELECT patient_id, patient_number, full_name FROM patients ORDER BY lower(full_name), patient_number"
        ).fetchall()


@router.get("/{operation_id}", response_model=OperationPlanResult)
def get_operation(operation_id: int, user: dict = Depends(ANY_ROLE)):
    with get_conn() as conn:
        operation_out = _fetch_operation_out(conn, operation_id)
        batches = _fetch_batches(conn, operation_id)
        reqs = reads.requirements(conn, [operation_out.procedure_id]).get(operation_out.procedure_id, [])
        patient = None
        if user["role"] == "ENT_SCHEDULER":
            patient = conn.execute(
                """
                SELECT p.patient_id, p.patient_number, p.full_name
                FROM scheduled_operations so JOIN patients p USING (patient_id)
                WHERE so.operation_id = %s
                """,
                (operation_id,),
            ).fetchone()

    return OperationPlanResult(
        operation=operation_out,
        planning_status="failed" if operation_out.status == "SCHEDULED" and not batches else "planned",
        batches=batches,
        requirements=reqs,
        patient=patient,
    )


# ---------------------------------------------------------------------------
# Sterilisation staff: approve the proposed (or revised) plan
# ---------------------------------------------------------------------------

@router.post("/{operation_id}/approve-plan")
def approve_plan(operation_id: int, user: dict = Depends(STAFF)):
    result = _run(plans.approve_plan, operation_id, user)
    events.log_event(events.PLAN_APPROVED, actor_user_id=user["user_id"], operation_id=operation_id,
                     payload={"batch_ids": result["approved_batch_ids"]})
    return result


# ---------------------------------------------------------------------------
# Scheduler: operation lifecycle. Sterilisation readiness (READY) is derived;
# the surgery itself is started and completed only by the scheduler.
# ---------------------------------------------------------------------------

def _transition(conn, operation_id: int, allowed_from: tuple, new_status: str, user: dict, why: str):
    op = conn.execute(
        """
        SELECT so.operation_id, so.status, so.scheduled_start, p.procedure_name
        FROM scheduled_operations so JOIN procedures p ON p.procedure_id = so.procedure_id
        WHERE so.operation_id = %s FOR UPDATE OF so
        """,
        (operation_id,),
    ).fetchone()
    if op is None:
        raise WorkflowError("Operation not found", 404)
    if op["status"] not in allowed_from:
        raise WorkflowError(f"Operation #{operation_id} is {op['status']}; {why}")
    conn.execute("UPDATE scheduled_operations SET status = %s WHERE operation_id = %s", (new_status, operation_id))
    audit.record(
        conn, audit.OPERATION_STATUS_CHANGED, "operation", operation_id,
        f"Operation #{operation_id} {op['procedure_name']}: {op['status']} -> {new_status}",
        actor=user, operation_id=operation_id,
        changes={"status": {"from": op["status"], "to": new_status}},
    )
    return op


@router.post("/{operation_id}/start")
def start_operation(operation_id: int, user: dict = Depends(SCHEDULER)):
    _run(_transition, operation_id, ("READY",), "IN_PROGRESS", user,
         "only an operation whose sterile equipment is READY can start")
    with get_conn() as conn:
        return _fetch_operation_out(conn, operation_id)


@router.post("/{operation_id}/complete")
def complete_operation(operation_id: int, user: dict = Depends(SCHEDULER)):
    _run(_transition, operation_id, ("IN_PROGRESS",), "COMPLETED", user,
         "only an operation in progress can be marked completed")
    with get_conn() as conn:
        return _fetch_operation_out(conn, operation_id)


@router.post("/{operation_id}/cancel")
def cancel_operation(operation_id: int, user: dict = Depends(SCHEDULER)):
    def cancel(conn):
        running = conn.execute(
            "SELECT batch_id FROM sterilisation_batches WHERE operation_id = %s AND status = 'RUNNING'",
            (operation_id,),
        ).fetchone()
        if running:
            raise WorkflowError(
                f"Batch #{running['batch_id']} is being sterilised for this operation; "
                "wait for the cycle to finish before cancelling"
            )
        op = _transition(conn, operation_id, ("SCHEDULED", "PLANNED", "READY", "AT_RISK", "DELAYED"),
                         "CANCELLED", user, "it can no longer be cancelled")
        released = conn.execute(
            """
            UPDATE sterilisation_batches SET status = 'CANCELLED'
            WHERE operation_id = %s AND status IN ('PLANNED', 'AFFECTED')
            RETURNING batch_id
            """,
            (operation_id,),
        ).fetchall()
        ids = [r["batch_id"] for r in released]
        if ids:
            notifications.notify_operation_cancelled(conn, operation_id, op["procedure_name"], op["scheduled_start"])
        return ids

    _run(cancel)
    with get_conn() as conn:
        return _fetch_operation_out(conn, operation_id)
