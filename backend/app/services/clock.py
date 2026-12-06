"""Shared simulation clock for project demonstrations (Demo Mode only).

Every time-based decision in the backend asks `now(conn)` (through
`scheduling.db_now`) instead of reading the wall clock. Outside Demo Mode that
is simply PostgreSQL's now(). In Demo Mode it is a simulated time kept in the
single `simulation_clock` row:

    simulated now = anchor_sim + (real now - anchor_real) * speed

so at 100x a 30-minute cycle passes in 18 real seconds. The row lives in the
database, so every laptop, dashboard and API worker sees the same time; the
browser only interpolates between server readings for a smooth display.

What does not change: process and procedure durations, scheduled operation
times, and the real created_at/occurred_at timestamps of notifications and
audit entries. Workflow events (cycle started/completed) are stamped with the
simulated time so expected ends and countdowns stay consistent. A finished
cycle still needs a staff confirmation: nothing completes on its own.
"""
import time
from datetime import datetime, timedelta, timezone

from app.config import settings
from app.services import audit

SPEEDS = (1, 100)
CLOCK_SPEED_CHANGED = "CLOCK_SPEED_CHANGED"
CLOCK_RESET = "CLOCK_RESET"

_SIM_SQL = "anchor_sim + (now() - anchor_real) * speed"


class ClockError(Exception):
    def __init__(self, message: str, status_code: int = 409):
        super().__init__(message)
        self.status_code = status_code


# Last reading (monotonic seconds, simulated time, speed), so code without a
# database connection (notification wording, the reminder loop) can follow
# the shared clock approximately.
_last: tuple[float, datetime, int] | None = None


def demo_enabled() -> bool:
    return bool(settings.demo_mode)


def _remember(sim: datetime, speed: int) -> None:
    global _last
    _last = (time.monotonic(), sim, speed)


def approx_now() -> datetime:
    """Simulated time extrapolated from the last database reading; for display
    wording only. Real time outside Demo Mode."""
    if not demo_enabled() or _last is None:
        return datetime.now(timezone.utc)
    mono, sim, speed = _last
    return sim + timedelta(seconds=(time.monotonic() - mono) * speed)


def sweep_interval(base_seconds: float) -> float:
    speed = _last[2] if demo_enabled() and _last else 1
    return max(1.0, base_seconds / speed)


def now(conn) -> datetime:
    """The time the workflow runs on: simulated in Demo Mode, real otherwise."""
    if not demo_enabled():
        return conn.execute("SELECT now() AS now").fetchone()["now"]
    row = conn.execute(f"SELECT {_SIM_SQL} AS now, speed FROM simulation_clock WHERE clock_id = 1").fetchone()
    if row is None:  # table not migrated/seeded yet: fall back to real time
        return conn.execute("SELECT now() AS now").fetchone()["now"]
    _remember(row["now"], row["speed"])
    return row["now"]


def state(conn) -> dict:
    """Everything a client needs to show (and interpolate) the shared clock."""
    if demo_enabled():
        row = conn.execute(
            f"""
            SELECT now() AS real_now, {_SIM_SQL} AS sim_now, speed, updated_at, updated_by
            FROM simulation_clock WHERE clock_id = 1
            """
        ).fetchone()
    else:
        row = None
    if row is None:
        real = conn.execute("SELECT now() AS now").fetchone()["now"]
        row = {"real_now": real, "sim_now": real, "speed": 1, "updated_at": None, "updated_by": None}
    if demo_enabled():
        _remember(row["sim_now"], row["speed"])
    ahead = (row["sim_now"] - row["real_now"]).total_seconds()
    return {
        "demo_mode": demo_enabled(),
        "speed": row["speed"],
        "speeds": list(SPEEDS),
        "real_now": row["real_now"],
        "sim_now": row["sim_now"],
        "ahead_seconds": round(ahead, 3),
        "updated_at": row["updated_at"],
        "updated_by": row["updated_by"],
    }


def _require_demo():
    if not demo_enabled():
        raise ClockError("Time acceleration is only available in Demo Mode.", 403)


def _lock(conn) -> dict:
    # Recreate the row if it was ever removed (e.g. a wholesale TRUNCATE).
    conn.execute("INSERT INTO simulation_clock (clock_id) VALUES (1) ON CONFLICT DO NOTHING")
    return conn.execute(
        f"SELECT speed, {_SIM_SQL} AS sim_now FROM simulation_clock WHERE clock_id = 1 FOR UPDATE"
    ).fetchone()


def set_speed(conn, speed: int, actor: dict) -> dict:
    """Change the shared speed. Re-anchors at the current simulated time, so
    time never jumps: it only starts moving faster or slower from here."""
    _require_demo()
    if speed not in SPEEDS:
        raise ClockError(f"Speed must be one of {', '.join(f'{s}x' for s in SPEEDS)}", 422)
    before = _lock(conn)
    if before["speed"] != speed:
        conn.execute(
            f"""
            UPDATE simulation_clock
            SET anchor_sim = {_SIM_SQL}, anchor_real = now(), speed = %s,
                updated_by = %s, updated_at = now()
            WHERE clock_id = 1
            """,
            (speed, actor["username"]),
        )
        audit.record(
            conn, CLOCK_SPEED_CHANGED, "clock", None,
            f"Demo time speed changed from {before['speed']}x to {speed}x by {actor['username']}",
            actor=actor, changes={"speed": {"from": before["speed"], "to": speed},
                                  "simulated_time": before["sim_now"]},
        )
    return state(conn)


def reset(conn, actor: dict) -> dict:
    """Back to real time at 1x (end of a demonstration)."""
    _require_demo()
    before = _lock(conn)
    conn.execute(
        """
        UPDATE simulation_clock
        SET anchor_sim = now(), anchor_real = now(), speed = 1, updated_by = %s, updated_at = now()
        WHERE clock_id = 1
        """,
        (actor["username"],),
    )
    audit.record(
        conn, CLOCK_RESET, "clock", None,
        f"Demo time reset to real time at 1x by {actor['username']}",
        actor=actor, changes={"speed": {"from": before["speed"], "to": 1},
                              "simulated_time": before["sim_now"]},
    )
    return state(conn)
