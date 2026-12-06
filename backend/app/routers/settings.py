"""Per-user alert preferences (pop-ups, sounds, desktop notifications).

Stored in PostgreSQL, so they follow the user across logouts, refreshes and
devices. Users without a saved row get the defaults.
"""
from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.auth import get_current_user
from app.db import get_conn

router = APIRouter(prefix="/me", tags=["settings"])

DEFAULTS = {"popups_enabled": True, "sounds_enabled": True, "desktop_enabled": False}


class SettingsIn(BaseModel):
    popups_enabled: bool | None = None
    sounds_enabled: bool | None = None
    desktop_enabled: bool | None = None


def _read(conn, user_id: int) -> dict:
    row = conn.execute(
        "SELECT popups_enabled, sounds_enabled, desktop_enabled, updated_at FROM user_settings WHERE user_id = %s",
        (user_id,),
    ).fetchone()
    return row or {**DEFAULTS, "updated_at": None}


@router.get("/settings")
def get_settings(user: dict = Depends(get_current_user)):
    with get_conn() as conn:
        return _read(conn, user["user_id"])


@router.put("/settings")
def save_settings(body: SettingsIn, user: dict = Depends(get_current_user)):
    with get_conn() as conn:
        current = _read(conn, user["user_id"])
        new = {k: (getattr(body, k) if getattr(body, k) is not None else current[k]) for k in DEFAULTS}
        return conn.execute(
            """
            INSERT INTO user_settings (user_id, popups_enabled, sounds_enabled, desktop_enabled)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (user_id) DO UPDATE SET
                popups_enabled = EXCLUDED.popups_enabled,
                sounds_enabled = EXCLUDED.sounds_enabled,
                desktop_enabled = EXCLUDED.desktop_enabled,
                updated_at = now()
            RETURNING popups_enabled, sounds_enabled, desktop_enabled, updated_at
            """,
            (user["user_id"], new["popups_enabled"], new["sounds_enabled"], new["desktop_enabled"]),
        ).fetchone()
