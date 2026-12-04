"""Read the MongoDB event log (the append-only history / timeline)."""
from fastapi import APIRouter, Depends

from app.auth import require_role
from app.services import events

router = APIRouter(prefix="/events", tags=["events"])

ANY_ROLE = require_role("ENT_SCHEDULER", "STERILISATION_STAFF", "ADMIN")


@router.get("")
def list_events(
    operation_id: int | None = None,
    batch_id: int | None = None,
    autoclave_id: int | None = None,
    event_type: str | None = None,
    limit: int = 100,
    user: dict = Depends(ANY_ROLE),
):
    return events.query_events(
        operation_id=operation_id, batch_id=batch_id,
        autoclave_id=autoclave_id, event_type=event_type, limit=limit,
    )
