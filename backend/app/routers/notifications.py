from fastapi import APIRouter, Depends, HTTPException

from app.auth import get_current_user
from app.db import get_conn
from app.services import events, reminders

router = APIRouter(prefix="/notifications", tags=["notifications"])


def _visible_clause(user: dict) -> tuple[str, tuple]:
    # Each role sees (and acknowledges) only the notices addressed to it.
    return "recipient_role = %s", (user["role"],)


@router.get("")
def list_notifications(unread_only: bool = False, limit: int = 50, user: dict = Depends(get_current_user)):
    # Bring time-based reminders (upcoming / overdue cycles) up to date first.
    reminders.run_sweep()
    clause, params = _visible_clause(user)
    if unread_only:
        clause += " AND acknowledged_at IS NULL"
    with get_conn() as conn:
        rows = conn.execute(
            f"""
            SELECT notification_id, recipient_role, kind, operation_id, title, message,
                   created_at, acknowledged_at
            FROM notifications WHERE {clause}
            ORDER BY created_at DESC, notification_id DESC
            LIMIT %s
            """,
            (*params, max(1, min(limit, 200))),
        ).fetchall()
    return rows


@router.post("/{notification_id}/ack")
def acknowledge(notification_id: int, user: dict = Depends(get_current_user)):
    clause, params = _visible_clause(user)
    with get_conn() as conn:
        row = conn.execute(
            f"""
            UPDATE notifications
            SET acknowledged_at = COALESCE(acknowledged_at, now()),
                acknowledged_by = COALESCE(acknowledged_by, %s)
            WHERE notification_id = %s AND {clause}
            RETURNING notification_id, acknowledged_at
            """,
            (user["user_id"], notification_id, *params),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Notification not found")
    events.log_notification_ack(notification_id, user["user_id"])
    return row
