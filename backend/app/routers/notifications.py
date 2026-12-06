"""Notifications for schedulers and sterilisation staff.

Each role sees only the notifications addressed to it; read/unread is kept
per user. New notifications are pushed to open browsers through a Server-Sent
Events stream fed by PostgreSQL LISTEN/NOTIFY (trigger trg_notification_created),
so nothing is simulated on the client.
"""
import json

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse
from psycopg.rows import dict_row

from app.auth import get_current_user
from app.config import settings
from app.db import get_conn
from app.services import events, reminders

router = APIRouter(prefix="/notifications", tags=["notifications"])

CHANNEL = "sterilink_notifications"
# Roles with a notification centre. Admins read the audit log instead.
RECIPIENT_ROLES = ("ENT_SCHEDULER", "STERILISATION_STAFF")
KEEPALIVE_SECONDS = 15

SELECT_SQL = """
    SELECT n.notification_id, n.recipient_role, n.kind, n.operation_id, n.title, n.message,
           n.created_at, r.read_at, (r.read_at IS NOT NULL) AS read
    FROM notifications n
    LEFT JOIN notification_reads r ON r.notification_id = n.notification_id AND r.user_id = %s
"""


def _require_recipient(user: dict) -> None:
    if user["role"] not in RECIPIENT_ROLES:
        raise HTTPException(status_code=403, detail="Notifications are for schedulers and sterilisation staff")


@router.get("")
def list_notifications(unread_only: bool = False, limit: int = 50, user: dict = Depends(get_current_user)):
    _require_recipient(user)
    # Bring time-based reminders (upcoming / overdue cycles) up to date first.
    reminders.run_sweep()
    where = "WHERE n.recipient_role = %s" + (" AND r.read_at IS NULL" if unread_only else "")
    with get_conn() as conn:
        return conn.execute(
            SELECT_SQL + where + " ORDER BY n.created_at DESC, n.notification_id DESC LIMIT %s",
            (user["user_id"], user["role"], max(1, min(limit, 200))),
        ).fetchall()


@router.get("/unread-count")
def unread_count(user: dict = Depends(get_current_user)):
    _require_recipient(user)
    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT count(*) AS unread FROM notifications n
            WHERE n.recipient_role = %s
              AND NOT EXISTS (SELECT 1 FROM notification_reads r
                              WHERE r.notification_id = n.notification_id AND r.user_id = %s)
            """,
            (user["role"], user["user_id"]),
        ).fetchone()
    return row


def _mark_read(conn, user: dict, notification_id: int) -> dict:
    found = conn.execute(
        "SELECT 1 FROM notifications WHERE notification_id = %s AND recipient_role = %s",
        (notification_id, user["role"]),
    ).fetchone()
    if found is None:
        raise HTTPException(status_code=404, detail="Notification not found")
    conn.execute(
        """
        INSERT INTO notification_reads (notification_id, user_id) VALUES (%s, %s)
        ON CONFLICT DO NOTHING
        """,
        (notification_id, user["user_id"]),
    )
    # Keep the legacy "first acknowledged" columns filled in as well.
    conn.execute(
        """
        UPDATE notifications SET acknowledged_at = COALESCE(acknowledged_at, now()),
                                 acknowledged_by = COALESCE(acknowledged_by, %s)
        WHERE notification_id = %s
        """,
        (user["user_id"], notification_id),
    )
    return conn.execute(SELECT_SQL + "WHERE n.notification_id = %s", (user["user_id"], notification_id)).fetchone()


@router.post("/{notification_id}/read")
def mark_read(notification_id: int, user: dict = Depends(get_current_user)):
    _require_recipient(user)
    with get_conn() as conn:
        row = _mark_read(conn, user, notification_id)
    events.log_notification_ack(notification_id, user["user_id"])
    return row


# Older clients call /ack; it is the same action.
router.post("/{notification_id}/ack", include_in_schema=False)(mark_read)


@router.post("/read-all")
def mark_all_read(user: dict = Depends(get_current_user)):
    _require_recipient(user)
    with get_conn() as conn:
        rows = conn.execute(
            """
            INSERT INTO notification_reads (notification_id, user_id)
            SELECT notification_id, %s FROM notifications WHERE recipient_role = %s
            ON CONFLICT DO NOTHING
            RETURNING notification_id
            """,
            (user["user_id"], user["role"]),
        ).fetchall()
    return {"marked": len(rows)}


def _sse(event: str, data) -> str:
    return f"event: {event}\ndata: {json.dumps(jsonable_encoder(data))}\n\n"


@router.get("/stream")
async def stream(request: Request, user: dict = Depends(get_current_user)):
    """Push each new notification for the caller's role as it is committed."""
    _require_recipient(user)

    async def gen():
        async with await psycopg.AsyncConnection.connect(
            settings.database_url, autocommit=True, row_factory=dict_row
        ) as conn:
            await conn.execute(f"LISTEN {CHANNEL}")
            cur = await conn.execute(
                "SELECT COALESCE(max(notification_id), 0) AS last FROM notifications WHERE recipient_role = %s",
                (user["role"],),
            )
            last_id = (await cur.fetchone())["last"]
            # Tell the client the stream is live so it can catch up on anything
            # it missed while disconnected (it re-reads the list).
            yield "retry: 3000\n\n" + _sse("ready", {"role": user["role"]})
            while not await request.is_disconnected():
                # The signal only wakes us up. What to send is read from the
                # table (everything for this role newer than the last one sent),
                # so several notifications from one transaction, or a signal
                # missed for any reason, are still delivered, once each.
                async for _ in conn.notifies(timeout=KEEPALIVE_SECONDS, stop_after=1):
                    pass
                cur = await conn.execute(
                    SELECT_SQL + "WHERE n.recipient_role = %s AND n.notification_id > %s ORDER BY n.notification_id",
                    (user["user_id"], user["role"], last_id),
                )
                rows = await cur.fetchall()
                for row in rows:
                    last_id = row["notification_id"]
                    yield _sse("notification", row)
                if not rows:
                    yield ": keep-alive\n\n"

    return StreamingResponse(
        gen(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
