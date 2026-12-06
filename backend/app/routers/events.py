"""Admin event history.

GET /audit is the reliable history: the PostgreSQL audit_log, written in the
same transaction as every change. GET /events reads the MongoDB event log
(best-effort mirror of the same workflow events).
"""
from datetime import datetime

from fastapi import APIRouter, Depends

from app.auth import require_role
from app.db import get_conn
from app.services import audit, events

router = APIRouter(tags=["events"])

ADMIN = require_role("ADMIN")


@router.get("/audit")
def list_audit(
    event_type: str | None = None,
    entity_type: str | None = None,
    actor: str | None = None,
    operation_id: int | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    q: str | None = None,
    limit: int = 200,
    user: dict = Depends(ADMIN),
):
    with get_conn() as conn:
        return audit.query(conn, event_type=event_type, entity_type=entity_type, actor=actor,
                           operation_id=operation_id, date_from=date_from, date_to=date_to,
                           q=q, limit=limit)


@router.get("/events")
def list_events(
    operation_id: int | None = None,
    batch_id: int | None = None,
    autoclave_id: int | None = None,
    event_type: str | None = None,
    limit: int = 100,
    user: dict = Depends(ADMIN),
):
    return events.query_events(
        operation_id=operation_id, batch_id=batch_id,
        autoclave_id=autoclave_id, event_type=event_type, limit=limit,
    )
