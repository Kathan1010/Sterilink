"""Admin event history.

GET /audit is the reliable history: the PostgreSQL audit_log, written in the
same transaction as every change. GET /events reads the MongoDB event log
(best-effort mirror of the same workflow events).
"""
from datetime import datetime
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends
from pymongo import timeout
from pymongo.errors import ConfigurationError, ConnectionFailure, OperationFailure, PyMongoError

from app.auth import require_role
from app.config import settings
from app.db import get_conn
from app.mongo import event_collection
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


@router.get("/events/status")
def event_log_status(user: dict = Depends(ADMIN)):
    """Check the event collection without returning connection details or event data."""
    try:
        target = urlsplit(settings.mongo_url)
        with timeout(4):
            event_collection().find_one({}, projection={"_id": 1})
    except (ConfigurationError, ValueError):
        return {"status": "unavailable", "reason": "connection_string_or_dns"}
    except OperationFailure as exc:
        message = str(exc).lower()
        if exc.code == 18 or "bad auth" in message or "authentication failed" in message:
            return {"status": "unavailable", "reason": "authentication_failed"}
        if exc.code == 13:
            return {"status": "unavailable", "reason": "permission_denied"}
        return {"status": "unavailable", "reason": "request_rejected"}
    except ConnectionFailure:
        if target.hostname in ("localhost", "127.0.0.1", "::1"):
            return {"status": "unavailable", "reason": "local_mongo_unreachable"}
        return {"status": "unavailable", "reason": "mongo_unreachable"}
    except PyMongoError:
        return {"status": "unavailable", "reason": "mongo_error"}
    return {"status": "connected"}
