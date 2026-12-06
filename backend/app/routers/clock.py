"""Shared Demo Mode clock: read by every dashboard, changed by any signed-in
user while the API runs in Demo Mode (DEMO_MODE=true). Never available in a
normal (operational) deployment."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.auth import get_current_user
from app.db import get_conn
from app.services import clock

router = APIRouter(prefix="/clock", tags=["clock"])


class SpeedIn(BaseModel):
    speed: int


def _run(fn, *args):
    with get_conn() as conn:
        try:
            with conn.transaction():
                return fn(conn, *args)
        except clock.ClockError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc))


@router.get("")
def get_clock(user: dict = Depends(get_current_user)):
    with get_conn() as conn:
        return clock.state(conn)


@router.put("/speed")
def set_speed(body: SpeedIn, user: dict = Depends(get_current_user)):
    return _run(clock.set_speed, body.speed, user)


@router.post("/reset")
def reset_clock(user: dict = Depends(get_current_user)):
    return _run(clock.reset, user)
