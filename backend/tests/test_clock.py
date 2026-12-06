"""Demo Mode shared simulation clock (time acceleration)."""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.main import app
from app.services import clock, recovery
from app.services.scheduling import db_now
from test_simulation import approve, instrument_batch, login, schedule

STAFF = {"user_id": None, "username": "staff", "name": "Staff", "role": "STERILISATION_STAFF"}


@pytest.fixture
def demo(monkeypatch):
    monkeypatch.setattr(settings, "demo_mode", True)


def set_clock(conn, sim: datetime, speed: int = 1):
    with conn.transaction():
        conn.execute("INSERT INTO simulation_clock (clock_id) VALUES (1) ON CONFLICT DO NOTHING")
        conn.execute(
            "UPDATE simulation_clock SET anchor_sim = %s, anchor_real = now(), speed = %s WHERE clock_id = 1",
            (sim, speed),
        )
    conn.commit()


def test_outside_demo_mode_time_is_real_and_speed_is_locked(conn):
    set_clock(conn, datetime.now(timezone.utc) + timedelta(days=3), speed=100)
    real = conn.execute("SELECT now() AS n").fetchone()["n"]
    assert db_now(conn) == real  # the stored demo clock is ignored
    with pytest.raises(clock.ClockError) as err:
        clock.set_speed(conn, 100, STAFF)
    assert err.value.status_code == 403


def test_simulated_time_runs_100x_without_jumping(conn, demo):
    set_clock(conn, datetime.now(timezone.utc), speed=1)
    with conn.transaction():
        before = clock.now(conn)
        state = clock.set_speed(conn, 100, STAFF)
    conn.commit()
    assert state["speed"] == 100
    # Re-anchored at the current simulated time: no jump when speeding up.
    assert abs((state["sim_now"] - before).total_seconds()) < 5
    t0 = clock.now(conn)
    conn.commit()
    import time
    time.sleep(0.5)
    elapsed = (clock.now(conn) - t0).total_seconds()
    assert 40 <= elapsed <= 70  # ~0.5 real s * 100

    with conn.transaction():
        clock.set_speed(conn, 1, STAFF)
        back = clock.reset(conn, STAFF)
    assert back["speed"] == 1 and abs(back["ahead_seconds"]) < 1
    events = [r["event_type"] for r in conn.execute("SELECT event_type FROM audit_log ORDER BY audit_id")]
    assert events == ["CLOCK_SPEED_CHANGED", "CLOCK_SPEED_CHANGED", "CLOCK_RESET"]


def test_rejects_unknown_speed(conn, demo):
    with pytest.raises(clock.ClockError):
        clock.set_speed(conn, 7, STAFF)


def test_accelerated_cycle_keeps_real_duration_and_still_needs_staff(conn, ids, demo):
    """A 30-minute cycle at 100x is due after ~18 real seconds of simulated
    time; it is never completed automatically and its stored duration and
    expected end stay 30 real minutes after its start."""
    sim = datetime.now(timezone.utc).replace(microsecond=0)
    set_clock(conn, sim, speed=1)
    op = schedule(conn, ids, "tonsillectomy", sim + timedelta(hours=3), now=sim)
    approve(conn, op, now=sim)
    b = instrument_batch(conn, ids, op)
    with conn.transaction():
        started = recovery.start_cycle(conn, b["batch_id"], actor={**STAFF, "user_id": ids["staff"]})
    conn.commit()
    assert started["expected_end"] - started["actual_start"] == timedelta(minutes=30)

    # Jump the shared clock to just past the end (as 18 s at 100x would).
    set_clock(conn, started["expected_end"] + timedelta(seconds=1), speed=100)
    row = conn.execute("SELECT status FROM sterilisation_batches WHERE batch_id = %s", (b["batch_id"],)).fetchone()
    assert row["status"] == "RUNNING"  # no automatic completion
    duration = conn.execute("SELECT duration_min FROM sterilisation_processes WHERE process_id = %s",
                            (ids["steam"],)).fetchone()["duration_min"]
    assert duration == 30
    with conn.transaction():
        done = recovery.complete_cycle(conn, b["batch_id"], actor={**STAFF, "user_id": ids["staff"]})
    assert done["status"] == "COMPLETED"


def test_clock_api_is_shared_and_demo_only(ids, conn, monkeypatch):
    set_clock(conn, datetime.now(timezone.utc), speed=1)
    client = TestClient(app)
    staff, sched = login(client, "staff"), login(client, "sched")
    assert client.get("/clock", headers=sched).json()["demo_mode"] is False
    assert client.put("/clock/speed", json={"speed": 100}, headers=staff).status_code == 403

    monkeypatch.setattr(settings, "demo_mode", True)
    r = client.put("/clock/speed", json={"speed": 100}, headers=staff)
    assert r.status_code == 200 and r.json()["speed"] == 100
    seen = client.get("/clock", headers=sched).json()  # another user sees the same speed
    assert seen["speed"] == 100 and seen["updated_by"] == "staff"
    assert client.put("/clock/speed", json={"speed": 1}, headers=sched).json()["speed"] == 1
