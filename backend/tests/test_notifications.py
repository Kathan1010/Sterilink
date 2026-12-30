"""Real-time notifications, per-user read status and per-user alert settings."""
import json
import threading
import time
from datetime import datetime, timedelta, timezone

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services import notifications as notes
from conftest import _hash
from test_simulation import login


@pytest.fixture
def client():
    return TestClient(app)


def add_user(conn, username, role):
    with conn.transaction():
        return conn.execute(
            "INSERT INTO users (username, name, password_hash, role) VALUES (%s, %s, %s, %s) RETURNING user_id",
            (username, username.title(), _hash("pw"), role),
        ).fetchone()["user_id"]


def test_new_notification_is_announced_only_after_commit(ids, conn, test_database):
    with psycopg.connect(test_database, autocommit=True) as listener:
        listener.execute("LISTEN sterilink_notifications")

        # Rolled back: nothing is announced.
        with pytest.raises(RuntimeError):
            with conn.transaction():
                notes.notify(conn, notes.STAFF, "MACHINE_FAILURE", "x", "y")
                raise RuntimeError("roll back")
        assert list(listener.notifies(timeout=0.5)) == []

        with conn.transaction():
            nid = notes.notify(conn, notes.STAFF, "MACHINE_FAILURE", "Autoclave-1 has stopped working", "y")
        got = [json.loads(n.payload) for n in listener.notifies(timeout=2, stop_after=1)]
        assert got == [{"notification_id": nid, "recipient_role": "STERILISATION_STAFF"}]


def test_read_status_is_per_user_and_role_scoped(ids, conn, client):
    add_user(conn, "staff2", "STERILISATION_STAFF")
    conn.commit()
    with conn.transaction():
        staff_note = notes.notify(conn, notes.STAFF, "CYCLE_DUE", "Check Autoclave-1", "Check it")
        ent_note = notes.notify(conn, notes.ENT, "OPERATION_READY", "Equipment ready", "All set")
    conn.commit()
    s1, s2, ent, admin = (login(client, u) for u in ("staff", "staff2", "sched", "admin"))

    # Each role only sees its own notifications.
    assert [n["notification_id"] for n in client.get("/notifications", headers=s1).json()] == [staff_note]
    assert [n["notification_id"] for n in client.get("/notifications", headers=ent).json()] == [ent_note]
    # Admins have the audit log, not a notification centre.
    assert client.get("/notifications", headers=admin).status_code == 403
    assert client.get("/notifications/stream", headers=admin).status_code == 403
    # A scheduler cannot read a staff notification.
    assert client.post(f"/notifications/{staff_note}/read", headers=ent).status_code == 404

    assert client.get("/notifications/unread-count", headers=s1).json()["unread"] == 1
    r = client.post(f"/notifications/{staff_note}/read", headers=s1)
    assert r.status_code == 200 and r.json()["read"] is True
    # Reading twice is harmless (no duplicates).
    assert client.post(f"/notifications/{staff_note}/read", headers=s1).status_code == 200
    assert client.get("/notifications/unread-count", headers=s1).json()["unread"] == 0
    # The other staff member still has it unread.
    assert client.get("/notifications/unread-count", headers=s2).json()["unread"] == 1
    assert client.get("/notifications?unread_only=true", headers=s2).json()[0]["read"] is False

    assert client.post("/notifications/read-all", headers=s2).json() == {"marked": 1}
    assert client.get("/notifications/unread-count", headers=s2).json()["unread"] == 0


def test_settings_are_saved_per_user(ids, conn, client):
    s1 = login(client, "staff")
    ent = login(client, "sched")
    assert client.get("/me/settings", headers=s1).json() | {"updated_at": None} == {
        "popups_enabled": True, "sounds_enabled": True, "desktop_enabled": False, "updated_at": None}

    r = client.put("/me/settings", headers=s1, json={"sounds_enabled": False})
    assert r.status_code == 200 and r.json()["sounds_enabled"] is False and r.json()["popups_enabled"] is True
    client.put("/me/settings", headers=s1, json={"desktop_enabled": True})

    # A fresh login (another device) gets the same preferences.
    again = login(client, "staff")
    saved = client.get("/me/settings", headers=again).json()
    assert saved["sounds_enabled"] is False and saved["desktop_enabled"] is True
    # Other users are unaffected.
    assert client.get("/me/settings", headers=ent).json()["sounds_enabled"] is True
    assert client.put("/me/settings", headers=s1, json={"sounds_enabled": "loud"}).status_code == 422


@pytest.fixture
def live_server():
    """The real app on a local port: the in-process TestClient buffers whole
    responses, so it cannot read an open event stream."""
    import socket

    import uvicorn

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="off"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)


def test_stream_pushes_real_workflow_notifications_to_the_right_role(ids, conn, client, live_server):
    staff = login(client, "staff")
    received, errors = [], []
    want = 3  # the plan request, then a machine failure and its revised plan

    def read_stream():
        try:
            with httpx.stream("GET", f"{live_server}/notifications/stream", headers=staff, timeout=20) as r:
                assert r.status_code == 200
                event = None
                for line in r.iter_lines():
                    if line.startswith("event: "):
                        event = line[7:]
                    elif line.startswith("data: "):
                        received.append((event, json.loads(line[6:])))
                        if sum(1 for e, _ in received if e == "notification") == want:
                            return
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(exc)

    t = threading.Thread(target=read_stream, daemon=True)
    t.start()
    deadline = time.time() + 10
    while not received and time.time() < deadline:
        time.sleep(0.05)
    assert received and received[0][0] == "ready", errors

    # A notification for the other role must not reach staff.
    with conn.transaction():
        notes.notify(conn, notes.ENT, "OPERATION_READY", "Equipment ready", "Not for staff")
    conn.commit()
    # A real workflow action: the scheduler registers an operation, which asks
    # staff to approve its plan, and staff receive it immediately.
    ent = login(client, "sched")
    start = (datetime.now(timezone.utc) + timedelta(hours=3)).isoformat()
    r = client.post("/operations", headers=ent, json={"procedure_id": ids["tonsillectomy"],
                                                     "scheduled_start": start, "patient_id": ids["patient"]})
    assert r.status_code in (200, 201), r.text
    body = r.json()
    op = (body.get("operation") or body)["operation_id"]
    deadline = time.time() + 10
    while len(received) < 2 and time.time() < deadline:
        time.sleep(0.05)
    assert received[1][0] == "notification" and received[1][1]["kind"] == "STERILISATION_REQUEST", received
    assert received[1][1]["operation_id"] == op and received[1][1]["read"] is False

    # Staff report a failure: two notifications in one transaction, both delivered.
    assert client.post(f"/operations/{op}/approve-plan", headers=staff).status_code == 200
    machine = client.get(f"/operations/{op}", headers=staff).json()["batches"][0]["autoclave_id"]
    assert client.post(f"/autoclaves/{machine}/report-failure", headers=staff).status_code == 200
    t.join(timeout=10)
    assert not errors, errors
    kinds = [d.get("kind") for e, d in received if e == "notification"]
    assert kinds == ["STERILISATION_REQUEST", "MACHINE_FAILURE", "REVISED_PLAN"], kinds
    assert all(d.get("recipient_role") != "ENT_SCHEDULER" for _, d in received)
