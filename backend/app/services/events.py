"""Append-only event logging to MongoDB.

Every write is best-effort: if MongoDB is unavailable the exception is
swallowed so the primary PostgreSQL action still succeeds. The event log is a
record of history, never a dependency of the workflow. Logging happens after
the PostgreSQL transaction has committed, so only facts that are true in the
database are ever recorded.
"""
from datetime import datetime, timezone

from fastapi.encoders import jsonable_encoder

from app.mongo import event_collection

# Event types (mirrors docs/PLAN.md §4).
OPERATION_SCHEDULED = "OPERATION_SCHEDULED"
PLAN_SENT = "PLAN_SENT"
CYCLE_STARTED = "CYCLE_STARTED"
CYCLE_COMPLETED = "CYCLE_COMPLETED"
CYCLE_FAILED = "CYCLE_FAILED"
AUTOCLAVE_STATUS_CHANGED = "AUTOCLAVE_STATUS_CHANGED"
REPLAN_DECISION = "REPLAN_DECISION"
DELAY_ALERT = "DELAY_ALERT"
DELAY_CLEARED = "DELAY_CLEARED"
NOTIFICATION_ACK = "NOTIFICATION_ACK"
PLAN_APPROVED = "PLAN_APPROVED"
BATCH_REASSIGNED = "BATCH_REASSIGNED"
MASTER_DATA_CHANGED = "MASTER_DATA_CHANGED"


def log_event(event_type: str, *, actor_user_id: int | None = None,
              operation_id: int | None = None, batch_id: int | None = None,
              autoclave_id: int | None = None, payload: dict | None = None,
              ts: datetime | None = None) -> None:
    """Insert one event document. Best-effort — never raises."""
    try:
        event_collection().insert_one({
            "event_type": event_type,
            "ts": ts or datetime.now(timezone.utc),
            "actor_user_id": actor_user_id,
            "operation_id": operation_id,
            "batch_id": batch_id,
            "autoclave_id": autoclave_id,
            "payload": jsonable_encoder(payload or {}),
        })
    except Exception:
        pass


# ---------------------------------------------------------------------------
# High-level helpers used by the routers
# ---------------------------------------------------------------------------

def log_operation_scheduled(operation: dict, planning_status: str,
                            batches: list[dict], actor_user_id: int | None) -> None:
    log_event(
        OPERATION_SCHEDULED, actor_user_id=actor_user_id,
        operation_id=operation["operation_id"],
        payload={
            "procedure_name": operation.get("procedure_name"),
            "scheduled_start": operation.get("scheduled_start"),
            "status": operation.get("status"),
            "planning_status": planning_status,
        },
    )
    if batches:
        log_event(
            PLAN_SENT, actor_user_id=actor_user_id,
            operation_id=operation["operation_id"],
            payload={
                "batch_count": len(batches),
                "batches": [
                    {"batch_id": b["batch_id"], "autoclave_name": b.get("autoclave_name"),
                     "start_time": b.get("start_time"), "expected_end": b.get("expected_end")}
                    for b in batches
                ],
            },
        )


def log_cycle(event_type: str, result: dict, autoclave_id: int | None,
              actor_user_id: int | None) -> None:
    log_event(
        event_type, actor_user_id=actor_user_id,
        operation_id=_first_op(result), batch_id=result.get("batch_id"),
        autoclave_id=autoclave_id or result.get("autoclave_id"),
        payload={"status": result.get("status"), "actual_start": result.get("actual_start"),
                 "expected_end": result.get("expected_end"), "completed_at": result.get("completed_at")},
    )


def log_simulation_report(report: dict, actor_user_id: int | None) -> None:
    """One autoclave status change produces several events: the status change,
    a failed-cycle event per interrupted batch, a replan decision per affected
    batch, and the resulting delay alerts / clears per operation."""
    ac = report["autoclave"]
    ts = report.get("occurred_at")
    log_event(
        AUTOCLAVE_STATUS_CHANGED, actor_user_id=actor_user_id,
        autoclave_id=ac["autoclave_id"], ts=ts,
        payload={
            "autoclave_name": ac["autoclave_name"],
            "previous_status": ac["previous_status"],
            "new_status": ac["new_status"],
            "event": report["event"],
            "summary": report.get("summary"),
        },
    )
    for b in report.get("batches", []):
        if b.get("interrupted"):
            log_event(
                CYCLE_FAILED, actor_user_id=actor_user_id,
                operation_id=b.get("operation_id"), batch_id=b.get("batch_id"),
                autoclave_id=ac["autoclave_id"], ts=ts,
                payload={"procedure_name": b.get("procedure_name"),
                         "reason": "Running cycle interrupted by autoclave going out of service."},
            )
        new = b.get("new") or {}
        log_event(
            REPLAN_DECISION, actor_user_id=actor_user_id,
            operation_id=b.get("operation_id"), batch_id=b.get("batch_id"),
            autoclave_id=ac["autoclave_id"], ts=ts,
            payload={
                "procedure_name": b.get("procedure_name"),
                "outcome": b.get("outcome"),
                "on_time": b.get("on_time"),
                "reason": b.get("reason"),
                "original": b.get("original"),
                "new": {"batch_id": new.get("batch_id"), "autoclave_name": new.get("autoclave_name"),
                        "start_time": new.get("start_time"), "expected_end": new.get("expected_end")}
                       if new else None,
            },
        )
    for o in report.get("operations", []):
        if o["new_status"] == "AT_RISK":
            log_event(
                DELAY_ALERT, actor_user_id=actor_user_id,
                operation_id=o["operation_id"], ts=ts,
                payload={"procedure_name": o.get("procedure_name"), "reason": o.get("reason")},
            )
        elif o.get("previous_status") == "AT_RISK" and o["new_status"] in ("PLANNED", "READY"):
            log_event(
                DELAY_CLEARED, actor_user_id=actor_user_id,
                operation_id=o["operation_id"], ts=ts,
                payload={"procedure_name": o.get("procedure_name"), "ready_by": o.get("ready_by")},
            )


def log_notification_ack(notification_id: int, actor_user_id: int | None) -> None:
    log_event(NOTIFICATION_ACK, actor_user_id=actor_user_id,
              payload={"notification_id": notification_id})


def query_events(*, operation_id: int | None = None, batch_id: int | None = None,
                 autoclave_id: int | None = None, event_type: str | None = None,
                 limit: int = 100) -> list[dict]:
    """Read the event log, newest first. Best-effort — returns [] if Mongo is down."""
    q: dict = {}
    if operation_id is not None:
        q["operation_id"] = operation_id
    if batch_id is not None:
        q["batch_id"] = batch_id
    if autoclave_id is not None:
        q["autoclave_id"] = autoclave_id
    if event_type:
        q["event_type"] = event_type
    try:
        cur = event_collection().find(q).sort("ts", -1).limit(max(1, min(limit, 500)))
        out = []
        for doc in cur:
            doc["id"] = str(doc.pop("_id"))
            out.append(doc)
        return out
    except Exception:
        return []


def _first_op(result: dict) -> int | None:
    ops = result.get("operations")
    if ops:
        return ops[0].get("operation_id")
    return result.get("operation_id")
