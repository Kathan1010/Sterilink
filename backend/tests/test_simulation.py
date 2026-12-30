"""Scenario tests for planning, cycle simulation and automatic failure recovery.

All tests run against a real PostgreSQL database with the project's schema
and triggers. Service-level tests use a fixed simulated clock (NOW) and pass
it explicitly; API tests use the real clock.
"""
from datetime import datetime, timedelta, timezone

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services import plans, recovery
from app.services.planner import get_requirements, plan_operation
from conftest import NOW, ROOT


def at(hh, mm=0):
    return NOW.replace(hour=hh, minute=mm)


def schedule(conn, ids, procedure_key, start, now=NOW):
    """Register + plan an operation exactly as POST /operations does."""
    with conn.transaction():
        op_id = conn.execute(
            "INSERT INTO scheduled_operations (procedure_id, user_id, scheduled_start) VALUES (%s,%s,%s) RETURNING operation_id",
            (ids[procedure_key], ids["scheduler"], start),
        ).fetchone()["operation_id"]
        plan_operation(conn, op_id, now=now)
        recovery.evaluate_operations(conn, [op_id], {op_id: "SCHEDULED"})
    conn.commit()  # visible to (and not blocking) API calls on other connections
    return op_id


STAFF_ACTOR = {"user_id": None, "username": "staff", "name": "Staff", "role": "STERILISATION_STAFF"}


def approve(conn, op_id, now=NOW):
    """Staff approve the operation's proposed plan (required before any start)."""
    with conn.transaction():
        actor = {**STAFF_ACTOR, "user_id": conn.execute(
            "SELECT user_id FROM users WHERE username = 'staff'").fetchone()["user_id"]}
        result = plans.approve_plan(conn, op_id, actor, now=now)
    conn.commit()
    return result


def batches_of(conn, op_id):
    return conn.execute(
        """SELECT b.*, a.autoclave_name FROM sterilisation_batches b
           JOIN autoclaves a USING (autoclave_id) WHERE operation_id = %s ORDER BY batch_id""",
        (op_id,),
    ).fetchall()


def instrument_batch(conn, ids, op_id, statuses=("PLANNED", "RUNNING")):
    return next(b for b in batches_of(conn, op_id)
                if b["autoclave_id"] in (ids["A1"], ids["A2"]) and b["status"] in statuses)


def op_status(conn, op_id):
    return conn.execute("SELECT status FROM scheduled_operations WHERE operation_id = %s", (op_id,)).fetchone()["status"]


def fail(conn, autoclave_id, now=NOW, status="FAILED"):
    with conn.transaction():
        return recovery.take_out_of_service(conn, autoclave_id, status, now=now)


def notifications(conn, role=None, kind=None):
    rows = conn.execute("SELECT * FROM notifications ORDER BY notification_id").fetchall()
    return [n for n in rows if (role is None or n["recipient_role"] == role) and (kind is None or n["kind"] == kind)]


TECHNICAL_WORDS = ("#", "batch", "rerouted", "deadline", "buffer", "autoclave")
STATUS_CODES = ("AT_RISK", "PLANNED", "READY", "AFFECTED", "FAILED")


def assert_plain_english(rows):
    """Scheduler notifications must read as everyday English: no ids or system terms."""
    assert rows
    for n in rows:
        text = f"{n['title']} {n['message']}"
        for word in TECHNICAL_WORDS:
            assert word.lower() not in text.lower(), f"{word!r} in scheduler notification: {text}"
        for code in STATUS_CODES:
            assert code not in text, f"{code!r} in scheduler notification: {text}"


def assert_no_orphans(conn):
    orphans = conn.execute(
        "SELECT batch_id FROM sterilisation_batches b WHERE NOT EXISTS (SELECT 1 FROM batch_contents c WHERE c.batch_id = b.batch_id)"
    ).fetchall()
    assert orphans == [], f"batches without contents left behind: {orphans}"


def assert_no_overlaps(conn, autoclave_id):
    rows = conn.execute(
        "SELECT start_time, expected_end FROM sterilisation_batches WHERE autoclave_id = %s AND status IN ('PLANNED','RUNNING') ORDER BY start_time",
        (autoclave_id,),
    ).fetchall()
    for a, b in zip(rows, rows[1:]):
        assert a["expected_end"] <= b["start_time"]


# ---------------------------------------------------------------------------
# 1-3. Normal planning
# ---------------------------------------------------------------------------

def login(client, username):
    r = client.post("/auth/login", data={"username": username, "password": "pw"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_1_normal_operation_scheduling_via_api(ids, conn):
    client = TestClient(app)
    start = datetime.now(timezone.utc) + timedelta(hours=3)
    r = client.post("/operations", json={"procedure_id": ids["tonsillectomy"], "scheduled_start": start.isoformat(),
                                         "patient_id": ids["patient"]},
                    headers=login(client, "sched"))
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["planning_status"] == "planned"
    assert body["operation"]["status"] == "PLANNED"
    assert len(body["batches"]) == 2

    # The sterilisation department received the request; ENT got nothing.
    req = notifications(conn, "STERILISATION_STAFF", "STERILISATION_REQUEST")
    assert len(req) == 1 and req[0]["operation_id"] == body["operation"]["operation_id"]
    assert "Tonsillectomy Set" in req[0]["message"]
    assert notifications(conn, "ENT_SCHEDULER") == []


def test_2_equipment_requirements_identified(ids, conn):
    reqs = get_requirements(conn, ids["tonsillectomy"])
    assert {(r["equipment_name"], r["quantity"], r["process_name"]) for r in reqs} == {
        ("ENT Basic Set", 1, "STEAM_134"),
        ("Tonsillectomy Set", 1, "STEAM_134"),
        ("OT Linen Pack", 1, "STEAM_LINEN"),
    }
    client = TestClient(app)
    r = client.get(f"/procedures/{ids['tonsillectomy']}/requirements", headers=login(client, "staff"))
    assert r.status_code == 200 and len(r.json()) == 3


def test_3_batches_created_and_assigned_to_compatible_autoclaves(ids, conn):
    op = schedule(conn, ids, "tonsillectomy", at(12))
    batches = batches_of(conn, op)
    by_ac = {b["autoclave_id"]: b for b in batches}
    assert set(by_ac) == {ids["A1"], ids["L1"]}  # one batch per sterilisation process
    instr, linen = by_ac[ids["A1"]], by_ac[ids["L1"]]
    # EDF baseline: finish exactly at the ready deadline (30 min before start).
    assert instr["expected_end"] == at(11, 30) and instr["start_time"] == at(11)
    assert linen["expected_end"] == at(11, 30) and linen["start_time"] == at(10, 45)
    contents = {r["equipment_id"]: r["quantity"] for r in conn.execute(
        "SELECT equipment_id, quantity FROM batch_contents WHERE batch_id = %s", (instr["batch_id"],))}
    assert contents == {ids["basic"]: 1, ids["tonsil"]: 1}
    assert op_status(conn, op) == "PLANNED"


# ---------------------------------------------------------------------------
# 4-6. Failures and rerouting
# ---------------------------------------------------------------------------

def test_4_failure_while_batch_is_planned(ids, conn):
    op = schedule(conn, ids, "tonsillectomy", at(12))
    original = instrument_batch(conn, ids, op)

    report = fail(conn, ids["A1"])

    old = conn.execute("SELECT * FROM sterilisation_batches WHERE batch_id = %s", (original["batch_id"],)).fetchone()
    assert old["status"] == "AFFECTED"
    new = conn.execute("SELECT * FROM sterilisation_batches WHERE replaces_batch_id = %s", (original["batch_id"],)).fetchone()
    assert new["autoclave_id"] == ids["A2"] and new["status"] == "PLANNED"
    # Like-for-like swap: same slot on the other machine, completion unchanged.
    assert (new["start_time"], new["expected_end"]) == (original["start_time"], original["expected_end"])
    assert report["batches"][0]["outcome"] == "REROUTED" and report["batches"][0]["on_time"]
    assert op_status(conn, op) == "PLANNED"
    assert len(notifications(conn, "STERILISATION_STAFF", "REVISED_PLAN")) == 1
    assert notifications(conn, "ENT_SCHEDULER") == []


def test_5_failure_during_running_cycle_requires_full_new_cycle(ids, conn):
    op = schedule(conn, ids, "tonsillectomy", at(12))
    original = instrument_batch(conn, ids, op)
    approve(conn, op)
    with conn.transaction():
        recovery.start_cycle(conn, original["batch_id"], now=at(8))
    assert conn.execute("SELECT status FROM autoclaves WHERE autoclave_id=%s", (ids["A1"],)).fetchone()["status"] == "RUNNING"

    report = fail(conn, ids["A1"], now=at(8, 12))  # 12 minutes into a 30-minute cycle

    old = conn.execute("SELECT status FROM sterilisation_batches WHERE batch_id = %s", (original["batch_id"],)).fetchone()
    assert old["status"] == "FAILED"  # interrupted, never treated as sterile
    new = conn.execute("SELECT * FROM sterilisation_batches WHERE replaces_batch_id = %s", (original["batch_id"],)).fetchone()
    assert new["start_time"] >= at(8, 12)  # restarts from scratch after the failure
    assert new["expected_end"] - new["start_time"] == timedelta(minutes=30)  # full cycle
    copied = conn.execute("SELECT equipment_id, quantity FROM batch_contents WHERE batch_id = %s ORDER BY 1", (new["batch_id"],)).fetchall()
    assert copied == conn.execute("SELECT equipment_id, quantity FROM batch_contents WHERE batch_id = %s ORDER BY 1", (original["batch_id"],)).fetchall()
    assert report["batches"][0]["interrupted"] is True

    # The interrupted cycle can never be completed (service check and DB trigger).
    with pytest.raises(recovery.WorkflowError, match="not sterile"):
        with conn.transaction():
            recovery.complete_cycle(conn, original["batch_id"], now=at(9))
    with pytest.raises(psycopg.errors.RaiseException, match="cannot change from FAILED to COMPLETED"):
        with conn.transaction():
            conn.execute("UPDATE sterilisation_batches SET status = 'COMPLETED', completed_at = now() "
                         "WHERE batch_id = %s", (original["batch_id"],))

    # The recovery cycle is a proposal: it can't start until staff approve the revised plan.
    with pytest.raises(recovery.WorkflowError, match="not been approved"):
        with conn.transaction():
            recovery.start_cycle(conn, new["batch_id"], now=at(8, 15))
    approve(conn, op, now=at(8, 14))

    # Only once the recovery cycle and the linen cycle complete is the operation READY.
    linen = next(b for b in batches_of(conn, op) if b["autoclave_id"] == ids["L1"])
    for batch_id in (new["batch_id"], linen["batch_id"]):
        with conn.transaction():
            started = recovery.start_cycle(conn, batch_id, now=at(8, 15))
        assert op_status(conn, op) == "PLANNED"
        # Can't be confirmed before the full cycle duration has elapsed.
        with pytest.raises(recovery.WorkflowError, match="full cycle"):
            with conn.transaction():
                recovery.complete_cycle(conn, batch_id, now=at(8, 20))
        with conn.transaction():
            recovery.complete_cycle(conn, batch_id, now=started["expected_end"])
    assert op_status(conn, op) == "READY"
    # The scheduler is told the operation is ready; it is not marked completed.
    ready = notifications(conn, "ENT_SCHEDULER", "OPERATION_READY")
    assert [n["operation_id"] for n in ready] == [op]
    assert_plain_english(ready)
    assert "All equipment for your" in ready[0]["message"]


def test_6_reroutes_only_to_compatible_autoclave(ids, conn):
    op = schedule(conn, ids, "tonsillectomy", at(12))
    report = fail(conn, ids["A1"])
    result = report["batches"][0]
    considered = {c["autoclave_name"] for c in result["candidates"]}
    assert considered == {"Autoclave-2"}  # linen autoclaves never considered for instruments
    assert result["new"]["autoclave_name"] == "Autoclave-2"
    # The trigger also cascaded the right way on the DB side.
    assert op_status(conn, op) == "PLANNED"
    assert_no_orphans(conn)


# ---------------------------------------------------------------------------
# 7-9. Infeasible cases
# ---------------------------------------------------------------------------

def test_7_no_alternative_autoclave_then_restore(ids, conn):
    op = schedule(conn, ids, "tonsillectomy", at(12))
    original = instrument_batch(conn, ids, op)
    with conn.transaction():
        recovery.set_autoclave_status(conn, ids["A2"], "MAINTENANCE", now=NOW)

    report = fail(conn, ids["A1"])
    result = report["batches"][0]
    assert result["outcome"] == "NO_ALTERNATIVE" and result["new"] is None
    assert "Autoclave-2" in result["reason"] and "MAINTENANCE" in result["reason"]
    assert conn.execute("SELECT count(*) FROM sterilisation_batches WHERE replaces_batch_id = %s",
                        (original["batch_id"],)).fetchone()["count"] == 0
    assert op_status(conn, op) == "AT_RISK"
    alerts = notifications(conn, "ENT_SCHEDULER", "DELAY_ALERT")
    assert len(alerts) == 1 and alerts[0]["operation_id"] == op
    # The operation itself was not moved.
    assert conn.execute("SELECT scheduled_start FROM scheduled_operations WHERE operation_id=%s", (op,)).fetchone()["scheduled_start"] == at(12)

    # Restoring Autoclave-2 retries the unresolved batch automatically.
    with conn.transaction():
        restored = recovery.restore_autoclave(conn, ids["A2"], now=at(8, 30))
    assert restored["batches"][0]["outcome"] == "REROUTED"
    assert op_status(conn, op) == "PLANNED"
    assert len(notifications(conn, "ENT_SCHEDULER", "DELAY_CLEARED")) == 1
    assert_plain_english(notifications(conn, "ENT_SCHEDULER"))


def test_8_capacity_exceeded_on_only_alternative(ids, conn):
    op = schedule(conn, ids, "bulky", at(12))  # linen load 4 on Linen-1 (cap 8)
    linen = next(b for b in batches_of(conn, op) if b["autoclave_id"] == ids["L1"])
    before = conn.execute("SELECT count(*) FROM sterilisation_batches").fetchone()["count"]

    report = fail(conn, ids["L1"])

    result = next(b for b in report["batches"] if b["batch_id"] == linen["batch_id"])
    assert result["outcome"] == "NO_ALTERNATIVE"
    l2 = next(c for c in result["candidates"] if c["autoclave_name"] == "Linen-2")
    assert l2["result"] == "CAPACITY_EXCEEDED" and "exceeds capacity 2" in l2["reason"]
    # The database trigger rejected it and the attempt left nothing behind.
    assert conn.execute("SELECT count(*) FROM sterilisation_batches").fetchone()["count"] == before
    assert conn.execute("SELECT count(*) FROM sterilisation_batches WHERE autoclave_id=%s", (ids["L2"],)).fetchone()["count"] == 0
    assert op_status(conn, op) == "AT_RISK"
    assert_no_orphans(conn)


def test_8b_capacity_trigger_rejects_direct_insert(ids, conn):
    op = conn.execute("INSERT INTO scheduled_operations (procedure_id, user_id, scheduled_start) VALUES (%s,%s,%s) RETURNING operation_id",
                      (ids["bulky"], ids["scheduler"], at(12))).fetchone()["operation_id"]
    b = conn.execute("INSERT INTO sterilisation_batches (operation_id, autoclave_id, start_time) VALUES (%s,%s,%s) RETURNING batch_id",
                     (op, ids["L2"], at(10))).fetchone()["batch_id"]
    with pytest.raises(psycopg.errors.RaiseException, match="exceeds autoclave capacity"):
        conn.execute("INSERT INTO batch_contents VALUES (%s,%s,4)", (b, ids["linen"]))
    conn.rollback()


def test_9_conflicting_schedule_is_respected(ids, conn):
    x = schedule(conn, ids, "tonsillectomy", at(12))   # A1 11:00-11:30
    w = schedule(conn, ids, "tonsillectomy", at(12))   # A1 busy -> A2 11:00-11:30
    assert instrument_batch(conn, ids, w)["autoclave_id"] == ids["A2"]

    report = fail(conn, ids["A1"])
    new = report["batches"][0]["new"]
    # Same slot on A2 is taken, so it is placed in a free gap instead.
    assert new["autoclave_name"] == "Autoclave-2"
    assert (new["start_time"], new["expected_end"]) == (at(8), at(8, 30))
    assert_no_overlaps(conn, ids["A2"])
    assert op_status(conn, x) == "PLANNED"

    # Starting a cycle that would overlap another planned cycle is rejected by the EXCLUDE constraint.
    # Starting X's recovery cycle at 10:45 would run into W's 11:00 cycle on A2.
    approve(conn, x)
    with pytest.raises(recovery.SimulationError, match="overlap"):
        with conn.transaction():
            recovery.start_cycle(conn, new["batch_id"], now=at(10, 45))
    assert instrument_batch(conn, ids, x)["status"] == "PLANNED"
    assert conn.execute("SELECT status FROM autoclaves WHERE autoclave_id=%s", (ids["A2"],)).fetchone()["status"] == "AVAILABLE"


def test_9b_equipment_never_double_booked_during_reroute(ids, conn):
    conn.execute("UPDATE equipments SET total_quantity = 1 WHERE equipment_id = %s", (ids["tonsil"],))
    basic_only = conn.execute("INSERT INTO procedures (procedure_name, duration_min) VALUES ('Basic only', 30) RETURNING procedure_id").fetchone()["procedure_id"]
    conn.execute("INSERT INTO procedure_requirements VALUES (%s,%s,1)", (basic_only, ids["basic"]))
    conn.commit()
    ids = {**ids, "basic_only": basic_only}

    y = schedule(conn, ids, "tonsillectomy", at(10, 30))  # A1 09:30-10:00, set busy until 11:30
    x = schedule(conn, ids, "tonsillectomy", at(13))      # A1 12:00-12:30, set busy 12:00-14:00
    schedule(conn, ids, "basic_only", at(12, 45))         # A2 11:45-12:15

    report = fail(conn, ids["A1"])
    by_op = {b["operation_id"]: b for b in report["batches"]}
    assert by_op[y]["new"]["start_time"] == at(9, 30)      # like-for-like on A2
    xr = by_op[x]
    # Earlier A2 gaps would hold the single Tonsillectomy Set while operation Y still needs it.
    a2 = next(c for c in xr["candidates"] if c["autoclave_name"] == "Autoclave-2")
    assert [(r["start_time"], r["result"]) for r in a2["rejected_slots"]] == [
        (at(8), "EQUIPMENT_UNAVAILABLE"), (at(10), "EQUIPMENT_UNAVAILABLE")]
    assert "Tonsillectomy Set double-booked" in a2["rejected_slots"][0]["reason"]
    assert xr["new"]["start_time"] == at(12, 15)
    assert xr["on_time"] is False and op_status(conn, x) == "AT_RISK"
    assert_no_orphans(conn)


@pytest.mark.parametrize("apply_migration", [False, True], ids=["fresh-schema", "upgraded-schema"])
def test_equipment_reservations_check_peak_concurrent_usage(ids, conn, apply_migration):
    if apply_migration:
        migration = ROOT / "database" / "migrations" / "006_equipment_peak_availability.sql"
        conn.execute(migration.read_text(encoding="utf-8"))

    equipment_id = ids["tonsil"]
    conn.execute("UPDATE equipments SET total_quantity = 2 WHERE equipment_id = %s", (equipment_id,))
    for surgery_start, cycle_start in [(at(9), at(8)), (at(11), at(10)), (at(12, 30), at(9))]:
        operation_id = conn.execute(
            """INSERT INTO scheduled_operations (procedure_id, user_id, scheduled_start)
               VALUES (%s, %s, %s) RETURNING operation_id""",
            (ids["tonsillectomy"], ids["scheduler"], surgery_start),
        ).fetchone()["operation_id"]
        batch_id = conn.execute(
            """INSERT INTO sterilisation_batches (operation_id, autoclave_id, start_time)
               VALUES (%s, %s, %s) RETURNING batch_id""",
            (operation_id, ids["A1"], cycle_start),
        ).fetchone()["batch_id"]
        # The first two reservations meet at 10:00. The third needs one set
        # throughout both windows, but never more than two sets are in use.
        conn.execute("INSERT INTO batch_contents VALUES (%s, %s, 1)", (batch_id, equipment_id))

    with pytest.raises(psycopg.errors.RaiseException, match=r"1 already committed \+ 2 requested > 2 total"):
        with conn.transaction():
            conn.execute(
                "UPDATE batch_contents SET quantity = 2 WHERE batch_id = %s AND equipment_id = %s",
                (batch_id, equipment_id),
            )


# ---------------------------------------------------------------------------
# 10-11. Deadline evaluation after rerouting
# ---------------------------------------------------------------------------

def test_10_operation_remains_on_time_after_reroute(ids, conn):
    op = schedule(conn, ids, "tonsillectomy", at(12))
    report = fail(conn, ids["A1"], now=at(9))
    assert report["operations"][0]["on_schedule"] is True
    assert report["operations"][0]["new_status"] == "PLANNED"
    assert report["summary"]["operations_at_risk"] == 0
    assert op_status(conn, op) == "PLANNED"
    assert notifications(conn, "ENT_SCHEDULER") == []  # no unnecessary alert


def test_11_operation_becomes_at_risk_after_reroute(ids, conn):
    x = schedule(conn, ids, "tonsillectomy", at(9, 20))  # A1 08:20-08:50, deadline 08:50
    y = schedule(conn, ids, "tonsillectomy", at(9, 20))  # A2 08:20-08:50
    xb, yb = instrument_batch(conn, ids, x), instrument_batch(conn, ids, y)
    assert (xb["autoclave_id"], yb["autoclave_id"]) == (ids["A1"], ids["A2"])
    approve(conn, x)
    approve(conn, y)
    with conn.transaction():
        recovery.start_cycle(conn, xb["batch_id"], now=at(8))  # A1 08:00-08:30
        recovery.start_cycle(conn, yb["batch_id"], now=at(8))  # A2 08:00-08:30

    report = fail(conn, ids["A1"], now=at(8, 10))

    new = report["batches"][0]["new"]
    assert new["autoclave_name"] == "Autoclave-2"
    assert new["start_time"] == at(8, 30)  # waits for A2's running cycle
    assert new["expected_end"] == at(9) and report["batches"][0]["on_time"] is False
    assert op_status(conn, x) == "AT_RISK" and op_status(conn, y) == "PLANNED"
    alerts = notifications(conn, "ENT_SCHEDULER", "DELAY_ALERT")
    assert [a["operation_id"] for a in alerts] == [x]
    assert "has not been moved" in alerts[0]["message"]
    assert_plain_english(alerts)
    # Staff still received the revised plan.
    assert len(notifications(conn, "STERILISATION_STAFF", "REVISED_PLAN")) == 1


# ---------------------------------------------------------------------------
# Atomicity and API
# ---------------------------------------------------------------------------

def test_failed_recovery_rolls_back_completely(ids, conn, monkeypatch):
    op = schedule(conn, ids, "tonsillectomy", at(12))
    batches_before = conn.execute("SELECT batch_id, status FROM sterilisation_batches ORDER BY 1").fetchall()

    def boom(*a, **k):
        raise RuntimeError("simulated crash mid-recovery")

    monkeypatch.setattr(recovery, "evaluate_operations", boom)
    with pytest.raises(RuntimeError):
        fail(conn, ids["A1"])

    # Nothing from the failed attempt survives: no status change, no new batch, no notice.
    assert conn.execute("SELECT status FROM autoclaves WHERE autoclave_id=%s", (ids["A1"],)).fetchone()["status"] == "AVAILABLE"
    assert conn.execute("SELECT batch_id, status FROM sterilisation_batches ORDER BY 1").fetchall() == batches_before
    assert op_status(conn, op) == "PLANNED"
    assert notifications(conn, kind="REVISED_PLAN") == []


def test_api_roles_and_full_story(ids, conn):
    client = TestClient(app)
    ent, staff, admin = login(client, "sched"), login(client, "staff"), login(client, "admin")
    start = datetime.now(timezone.utc) + timedelta(hours=3)
    # Only the scheduler registers operations.
    body = {"procedure_id": ids["tonsillectomy"], "scheduled_start": start.isoformat(), "patient_id": ids["patient"]}
    assert client.post("/operations", json=body, headers=staff).status_code == 403
    assert client.post("/operations", json=body, headers=admin).status_code == 403
    op = client.post("/operations", json=body, headers=ent).json()["operation"]["operation_id"]

    state = client.get("/autoclaves", headers=staff).json()
    assert len(state["autoclaves"]) == 4
    a1 = next(a for a in state["autoclaves"] if a["autoclave_name"] == "Autoclave-1")
    assert a1["upcoming_batches"][0]["operation_id"] == op and a1["upcoming_batches"][0]["contents"]
    assert a1["pending_approval"] == 1
    assert client.get("/autoclaves", headers=ent).status_code == 403

    # ENT staff and admins cannot run sterilisation actions.
    assert client.post(f"/autoclaves/{ids['A1']}/report-failure", headers=ent).status_code == 403
    assert client.post(f"/autoclaves/{ids['A1']}/report-failure", headers=admin).status_code == 403

    r = client.post(f"/autoclaves/{ids['A1']}/report-failure", headers=staff)
    assert r.status_code == 200, r.text
    assert r.json()["summary"] == {"affected_batches": 1, "rerouted": 1, "no_alternative": 0,
                                   "operations_on_schedule": 1, "operations_at_risk": 0}
    assert client.post(f"/autoclaves/{ids['A1']}/report-failure", headers=staff).status_code == 409
    assert client.get("/replans/latest", headers=staff).json()["autoclave"]["autoclave_name"] == "Autoclave-1"

    staff_notes = client.get("/notifications", headers=staff).json()
    assert {n["kind"] for n in staff_notes} == {"STERILISATION_REQUEST", "REVISED_PLAN", "MACHINE_FAILURE"}
    assert client.get("/notifications", headers=ent).json() == []  # on time -> ENT not bothered
    ack = client.post(f"/notifications/{staff_notes[0]['notification_id']}/ack", headers=staff)
    assert ack.status_code == 200
    assert client.post(f"/notifications/{staff_notes[0]['notification_id']}/ack", headers=ent).status_code == 404

    assert client.post(f"/autoclaves/{ids['A1']}/restore", headers=staff).status_code == 200
    assert client.post(f"/autoclaves/{ids['A1']}/restore", headers=staff).status_code == 409
