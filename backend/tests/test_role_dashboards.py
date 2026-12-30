"""Role-dashboard slice: plan approval, reassignment, staff cycle
confirmations, readiness, reminders, operation lifecycle, audit trail,
master data and role-based access. Real PostgreSQL schema and triggers;
nothing is mocked."""
from datetime import datetime, timedelta, timezone

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services import plans, recovery, reminders
from conftest import NOW
from test_simulation import (
    approve, at, batches_of, instrument_batch, login, notifications, op_status, schedule,
)


@pytest.fixture
def client():
    return TestClient(app)


def staff_actor(conn):
    return conn.execute("SELECT user_id, username, name, role FROM users WHERE username = 'staff'").fetchone()


def audit_types(conn):
    return [r["event_type"] for r in conn.execute("SELECT event_type FROM audit_log ORDER BY audit_id")]


def register(client, headers, procedure_id, patient_id, hours=3):
    start = datetime.now(timezone.utc) + timedelta(hours=hours)
    r = client.post("/operations", json={"procedure_id": procedure_id, "scheduled_start": start.isoformat(),
                                         "patient_id": patient_id},
                    headers=headers)
    assert r.status_code == 201, r.text
    return r.json()


def test_patient_is_required_and_new_patient_can_be_reused(ids, client):
    ent, staff, admin = (login(client, username) for username in ("sched", "staff", "admin"))
    start = datetime.now(timezone.utc) + timedelta(hours=3)
    operation = {"procedure_id": ids["tonsillectomy"], "scheduled_start": start.isoformat()}
    assert client.post("/operations", json=operation, headers=ent).status_code == 422
    assert client.post("/operations", json={**operation, "patient_id": 999}, headers=ent).status_code == 422

    new_patient = {"full_name": "  Example Patient  ", "patient_number": "  TEST-NEW  "}
    response = client.post("/operations", json={**operation, "new_patient": new_patient}, headers=ent)
    assert response.status_code == 201, response.text
    result = response.json()
    patient = result["patient"]
    assert patient["full_name"] == "Example Patient"
    assert patient["patient_number"] == "TEST-NEW"
    assert patient in client.get("/operations/patients", headers=ent).json()

    operation_id = result["operation"]["operation_id"]
    assert client.get(f"/operations/{operation_id}", headers=ent).json()["patient"] == patient
    for headers in (staff, admin):
        assert client.get("/operations/patients", headers=headers).status_code == 403
        assert client.get(f"/operations/{operation_id}", headers=headers).json()["patient"] is None

    reused = register(client, ent, ids["tonsillectomy"], patient["patient_id"], hours=6)
    assert reused["patient"] == patient
    duplicate = {**new_patient, "patient_number": "test-new"}
    assert client.post("/operations", json={**operation, "new_patient": duplicate}, headers=ent).status_code == 409
    assert len(client.get("/operations", headers=ent).json()) == 2


# ---------------------------------------------------------------------------
# Plan approval
# ---------------------------------------------------------------------------

def test_plan_must_be_approved_before_a_cycle_starts(ids, conn, client):
    ent, staff = login(client, "sched"), login(client, "staff")
    body = register(client, ent, ids["tonsillectomy"], ids["patient"])
    op = body["operation"]["operation_id"]
    assert all(b["approved_at"] is None for b in body["batches"])

    board = client.get("/operations?upcoming=true", headers=staff).json()
    row = next(o for o in board if o["operation_id"] == op)
    assert row["pending_approval"] == 2 and row["batch_count"] == 2

    batch = body["batches"][0]["batch_id"]
    r = client.post(f"/batches/{batch}/start", headers=staff)
    assert r.status_code == 409 and "not been approved" in r.json()["detail"]

    # Only staff approve plans.
    assert client.post(f"/operations/{op}/approve-plan", headers=ent).status_code == 403
    r = client.post(f"/operations/{op}/approve-plan", headers=staff)
    assert r.status_code == 200, r.text
    assert sorted(r.json()["approved_batch_ids"]) == sorted(b["batch_id"] for b in body["batches"])
    # Nothing left to approve.
    assert client.post(f"/operations/{op}/approve-plan", headers=staff).status_code == 409

    detail = client.get(f"/operations/{op}", headers=staff).json()
    assert all(b["approved_by_name"] == "Staff" for b in detail["batches"])
    assert {r["equipment_name"] for r in detail["requirements"]} == {"ENT Basic Set", "Tonsillectomy Set", "OT Linen Pack"}
    # Approval is recorded in the audit log; the scheduler is only told about
    # readiness and delays, so it gets no notification here.
    assert client.get("/notifications", headers=ent).json() == []
    assert "PLAN_APPROVED" in audit_types(conn)

    # Approving does not start anything: the batches are still PLANNED.
    assert {b["status"] for b in batches_of(conn, op)} == {"PLANNED"}


def test_database_rejects_running_an_unapproved_batch(ids, conn):
    op = schedule(conn, ids, "tonsillectomy", at(12))
    b = instrument_batch(conn, ids, op)
    with pytest.raises(psycopg.errors.CheckViolation):
        with conn.transaction():
            conn.execute("UPDATE sterilisation_batches SET status = 'RUNNING' WHERE batch_id = %s", (b["batch_id"],))


# ---------------------------------------------------------------------------
# Reassignment before approval
# ---------------------------------------------------------------------------

def test_reassignment_checks_compatibility_capacity_and_conflicts(ids, conn):
    op = schedule(conn, ids, "tonsillectomy", at(12))
    other = schedule(conn, ids, "tonsillectomy", at(12))          # takes A2 11:00-11:30
    b = instrument_batch(conn, ids, op)
    assert b["autoclave_id"] == ids["A1"]
    actor = staff_actor(conn)

    opts = {o["autoclave_name"]: o for o in plans.batch_options(conn, b["batch_id"], now=NOW)["options"]}
    assert opts["Linen-1"]["compatible"] is False and "STEAM_LINEN" in opts["Linen-1"]["reason"]
    assert opts["Autoclave-2"]["compatible"] is True and opts["Autoclave-1"]["current"] is True

    # Incompatible process.
    with pytest.raises(recovery.WorkflowError, match="needs STEAM_134"):
        with conn.transaction():
            plans.reassign_batch(conn, b["batch_id"], ids["L1"], at(10), actor, now=NOW)
    # Schedule conflict with the other operation's cycle on A2.
    with pytest.raises(recovery.WorkflowError, match="Overlaps another active cycle"):
        with conn.transaction():
            plans.reassign_batch(conn, b["batch_id"], ids["A2"], at(11, 10), actor, now=NOW)
    # In the past.
    with pytest.raises(recovery.WorkflowError, match="past"):
        with conn.transaction():
            plans.reassign_batch(conn, b["batch_id"], ids["A2"], at(7), actor, now=NOW)

    approve(conn, op)
    with conn.transaction():
        moved = plans.reassign_batch(conn, b["batch_id"], ids["A2"], at(9), actor, now=NOW)
    assert moved["autoclave_name"] == "Autoclave-2" and moved["start_time"] == at(9)
    row = conn.execute("SELECT autoclave_id, approved_at FROM sterilisation_batches WHERE batch_id = %s",
                       (b["batch_id"],)).fetchone()
    # Changing an assignment clears its approval: it must be approved again.
    assert row["autoclave_id"] == ids["A2"] and row["approved_at"] is None
    assert "BATCH_REASSIGNED" in audit_types(conn)
    assert op_status(conn, other) == "PLANNED"


def test_reassignment_rejects_over_capacity(ids, conn):
    op = schedule(conn, ids, "bulky", at(12))                      # linen load 4 on L1 (cap 8)
    linen = next(b for b in batches_of(conn, op) if b["autoclave_id"] == ids["L1"])
    with pytest.raises(recovery.WorkflowError, match="exceeds Linen-2's capacity of 2"):
        with conn.transaction():
            plans.reassign_batch(conn, linen["batch_id"], ids["L2"], at(9), staff_actor(conn), now=NOW)


# ---------------------------------------------------------------------------
# Complete workflow: scheduled -> approved -> cycles -> READY -> surgery
# ---------------------------------------------------------------------------

def test_full_workflow_to_ready_then_scheduler_runs_the_operation(ids, conn, client):
    op = schedule(conn, ids, "tonsillectomy", at(12))
    approve(conn, op)
    actor = staff_actor(conn)
    for b in batches_of(conn, op):
        with conn.transaction():
            started = recovery.start_cycle(conn, b["batch_id"], now=at(10), actor=actor)
        row = conn.execute("SELECT actual_start, started_by FROM sterilisation_batches WHERE batch_id = %s",
                           (b["batch_id"],)).fetchone()
        assert row["actual_start"] == at(10) and row["started_by"] == actor["user_id"]
        assert op_status(conn, op) == "PLANNED"
        with conn.transaction():
            recovery.complete_cycle(conn, b["batch_id"], now=started["expected_end"], actor=actor)

    # All required batches done: READY (not COMPLETED), and the scheduler is told.
    assert op_status(conn, op) == "READY"
    assert [n["operation_id"] for n in notifications(conn, "ENT_SCHEDULER", "OPERATION_READY")] == [op]
    types = audit_types(conn)
    assert types.count("CYCLE_STARTED") == 2 and types.count("CYCLE_COMPLETED") == 2
    assert "OPERATION_STATUS_CHANGED" in types

    conn.commit()
    ent, staff = login(client, "sched"), login(client, "staff")
    # Only the scheduler runs the surgery lifecycle; complete needs it in progress first.
    assert client.post(f"/operations/{op}/start", headers=staff).status_code == 403
    assert client.post(f"/operations/{op}/complete", headers=ent).status_code == 409
    r = client.post(f"/operations/{op}/start", headers=ent)
    assert r.status_code == 200 and r.json()["status"] == "IN_PROGRESS"
    r = client.post(f"/operations/{op}/complete", headers=ent)
    assert r.status_code == 200 and r.json()["status"] == "COMPLETED"


def test_operation_cannot_start_before_sterile_equipment_is_ready(ids, conn, client):
    op = schedule(conn, ids, "tonsillectomy", at(12))
    r = client.post(f"/operations/{op}/start", headers=login(client, "sched"))
    assert r.status_code == 409 and "READY" in r.json()["detail"]


def test_cancel_releases_planned_batches(ids, conn, client):
    op = schedule(conn, ids, "tonsillectomy", at(12))
    r = client.post(f"/operations/{op}/cancel", headers=login(client, "sched"))
    assert r.status_code == 200 and r.json()["status"] == "CANCELLED"
    assert {b["status"] for b in batches_of(conn, op)} == {"CANCELLED"}
    assert notifications(conn, "STERILISATION_STAFF", "REVISED_PLAN")[-1]["operation_id"] == op


# ---------------------------------------------------------------------------
# Failure -> revised plan -> staff approval
# ---------------------------------------------------------------------------

def test_failure_produces_revised_plan_that_needs_approval(ids, conn):
    op = schedule(conn, ids, "tonsillectomy", at(12))
    approve(conn, op)
    original = instrument_batch(conn, ids, op)
    with conn.transaction():
        recovery.start_cycle(conn, original["batch_id"], now=at(8))
    with conn.transaction():
        report = recovery.take_out_of_service(conn, ids["A1"], "FAILED", actor=staff_actor(conn), now=at(8, 10))

    new_id = report["batches"][0]["new"]["batch_id"]
    new = conn.execute("SELECT status, approved_at, autoclave_id FROM sterilisation_batches WHERE batch_id = %s",
                       (new_id,)).fetchone()
    assert new["status"] == "PLANNED" and new["approved_at"] is None and new["autoclave_id"] == ids["A2"]
    assert len(notifications(conn, "STERILISATION_STAFF", "MACHINE_FAILURE")) == 1
    revised = notifications(conn, "STERILISATION_STAFF", "REVISED_PLAN")[-1]
    assert "approve" in revised["message"]
    types = audit_types(conn)
    assert {"MACHINE_FAILED", "CYCLE_FAILED", "BATCH_REROUTED"} <= set(types)
    # The operation was rerouted in time, so the trigger's transient AT_RISK must
    # not show up as a status change nobody saw (e.g. "AT_RISK -> PLANNED").
    status_logs = conn.execute(
        "SELECT summary FROM audit_log WHERE event_type = 'OPERATION_STATUS_CHANGED' AND operation_id = %s",
        (op,),
    ).fetchall()
    assert not any("AT_RISK" in r["summary"] for r in status_logs)

    with pytest.raises(recovery.WorkflowError, match="not been approved"):
        with conn.transaction():
            recovery.start_cycle(conn, new_id, now=at(8, 15))
    result = approve(conn, op, now=at(8, 12))
    assert result["approved_batch_ids"] == [new_id]
    with conn.transaction():
        recovery.start_cycle(conn, new_id, now=at(8, 15))

    # Restore after maintenance.
    with conn.transaction():
        recovery.restore_autoclave(conn, ids["A1"], actor=staff_actor(conn), now=at(9))
    assert conn.execute("SELECT status FROM autoclaves WHERE autoclave_id = %s", (ids["A1"],)).fetchone()["status"] == "AVAILABLE"
    assert len(notifications(conn, "STERILISATION_STAFF", "MACHINE_RESTORED")) == 1


def test_incomplete_revised_plan_cannot_be_approved_until_assigned(ids, conn):
    op = schedule(conn, ids, "tonsillectomy", at(12))
    with conn.transaction():
        recovery.set_autoclave_status(conn, ids["A2"], "MAINTENANCE", now=NOW)
    with conn.transaction():
        report = recovery.take_out_of_service(conn, ids["A1"], "FAILED", now=NOW)
    assert report["batches"][0]["outcome"] == "NO_ALTERNATIVE"
    with pytest.raises(recovery.WorkflowError, match="incomplete"):
        approve(conn, op)
    # A2 is back: staff assign the unresolved batch themselves.
    with conn.transaction():
        conn.execute("UPDATE autoclaves SET status = 'AVAILABLE' WHERE autoclave_id = %s", (ids["A2"],))
    affected = report["batches"][0]["batch_id"]
    with conn.transaction():
        res = plans.reassign_batch(conn, affected, ids["A2"], at(10), staff_actor(conn), now=NOW)
    assert res["replaces_batch_id"] == affected
    assert approve(conn, op)["approved_batch_ids"]


def test_failure_audit_records_real_statuses_and_restore_does_not_repeat_them(ids, conn):
    op = schedule(conn, ids, "tonsillectomy", at(12))
    approve(conn, op)
    running = instrument_batch(conn, ids, op)
    with conn.transaction():
        recovery.start_cycle(conn, running["batch_id"], now=at(8))
    # A2 is down too, so the interrupted load has nowhere to go until A1 returns.
    with conn.transaction():
        recovery.set_autoclave_status(conn, ids["A2"], "MAINTENANCE", now=at(8, 5))
    with conn.transaction():
        recovery.take_out_of_service(conn, ids["A1"], "FAILED", actor=staff_actor(conn), now=at(8, 10))

    rows = conn.execute(
        "SELECT event_type, changes FROM audit_log WHERE batch_id = %s ORDER BY audit_id", (running["batch_id"],)
    ).fetchall()
    failed = [r for r in rows if r["event_type"] == "CYCLE_FAILED"]
    assert len(failed) == 1 and failed[0]["changes"]["status"] == {"from": "RUNNING", "to": "FAILED"}
    no_alt = [r for r in rows if r["event_type"] == "NO_ALTERNATIVE"]
    assert no_alt and no_alt[0]["changes"]["status"] == {"from": "RUNNING", "to": "FAILED"}

    with conn.transaction():
        report = recovery.restore_autoclave(conn, ids["A1"], actor=staff_actor(conn), now=at(8, 20))
    assert report["batches"][0]["outcome"] == "REROUTED"
    types = [r["event_type"] for r in conn.execute(
        "SELECT event_type FROM audit_log WHERE batch_id = %s", (running["batch_id"],)).fetchall()]
    # The interruption happened once; restoring the machine must not log it again.
    assert types.count("CYCLE_FAILED") == 1 and "BATCH_REROUTED" in types

    staff = [n for n in notifications(conn, "STERILISATION_STAFF") if n["kind"] in ("MACHINE_FAILURE", "MACHINE_RESTORED", "REVISED_PLAN")]
    failure = next(n for n in staff if n["kind"] == "MACHINE_FAILURE")
    assert "not sterile" in failure["message"] and "#" not in failure["title"]
    assert any("approve" in n["message"] for n in staff if n["kind"] == "REVISED_PLAN")


# ---------------------------------------------------------------------------
# Reminders
# ---------------------------------------------------------------------------

def test_upcoming_and_due_reminders_are_sent_once(ids, conn):
    op = schedule(conn, ids, "tonsillectomy", at(12))
    b = instrument_batch(conn, ids, op)            # A1 11:00-11:30
    with conn.transaction():
        assert reminders.sweep(conn, now=at(10, 50))["upcoming"] == []   # not approved yet
    approve(conn, op)
    with conn.transaction():
        assert b["batch_id"] in reminders.sweep(conn, now=at(10, 50))["upcoming"]
    with conn.transaction():
        assert reminders.sweep(conn, now=at(10, 52))["upcoming"] == []   # only once
    with conn.transaction():
        started = recovery.start_cycle(conn, b["batch_id"], now=at(11))
    with conn.transaction():
        assert reminders.sweep(conn, now=at(11, 20))["due"] == []
    with conn.transaction():
        assert reminders.sweep(conn, now=started["expected_end"])["due"] == [b["batch_id"]]
    with conn.transaction():
        assert reminders.sweep(conn, now=at(12))["due"] == []
    due = notifications(conn, "STERILISATION_STAFF", "CYCLE_DUE")
    assert len(due) == 1 and "Mark as completed" in due[0]["message"]
    # The reminder does not complete anything: only staff confirmation does.
    assert conn.execute("SELECT status FROM sterilisation_batches WHERE batch_id = %s",
                        (b["batch_id"],)).fetchone()["status"] == "RUNNING"


# ---------------------------------------------------------------------------
# Audit trail
# ---------------------------------------------------------------------------

def test_audit_log_is_append_only_and_admin_only(ids, conn, client):
    ent = login(client, "sched")
    register(client, ent, ids["tonsillectomy"], ids["patient"])
    with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
        with conn.transaction():
            conn.execute("UPDATE audit_log SET summary = 'x'")
    with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
        with conn.transaction():
            conn.execute("DELETE FROM audit_log")

    assert client.get("/audit", headers=ent).status_code == 403
    rows = client.get("/audit", headers=login(client, "admin")).json()
    assert {r["event_type"] for r in rows} >= {"OPERATION_SCHEDULED", "PLAN_GENERATED"}
    sched = next(r for r in rows if r["event_type"] == "OPERATION_SCHEDULED")
    assert sched["actor_username"] == "sched" and sched["actor_role"] == "ENT_SCHEDULER"


# ---------------------------------------------------------------------------
# Admin: overview filters and master data
# ---------------------------------------------------------------------------

def test_operations_overview_filters(ids, conn, client):
    a = schedule(conn, ids, "tonsillectomy", at(12))
    b = schedule(conn, ids, "bulky", at(15))
    admin = login(client, "admin")
    ids_of = lambda r: [o["operation_id"] for o in r.json()]  # noqa: E731
    assert ids_of(client.get("/operations?q=bulky", headers=admin)) == [b]
    assert ids_of(client.get(f"/operations?q=%23{a}", headers=admin)) == [a]
    assert ids_of(client.get("/operations", params={"date_from": at(14).isoformat()}, headers=admin)) == [b]
    assert ids_of(client.get("/operations?status=PLANNED,READY", headers=admin)) == [a, b]
    assert client.get("/operations?status=NOPE", headers=admin).status_code == 422


def test_master_data_users(ids, conn, client):
    admin = login(client, "admin")
    assert client.get("/admin/users", headers=login(client, "staff")).status_code == 403

    r = client.post("/admin/users", json={"username": "Staff", "name": "Dup", "role": "STERILISATION_STAFF",
                                          "password": "longenough"}, headers=admin)
    assert r.status_code == 409  # duplicate username (case-insensitive)
    assert client.post("/admin/users", json={"username": "nurse2", "name": "N", "role": "STERILISATION_STAFF",
                                             "password": "short"}, headers=admin).status_code == 422
    r = client.post("/admin/users", json={"username": "nurse2", "name": "Nurse Two", "role": "STERILISATION_STAFF",
                                          "password": "longenough"}, headers=admin)
    assert r.status_code == 201, r.text
    uid = r.json()["user_id"]
    tok = client.post("/auth/login", data={"username": "nurse2", "password": "longenough"}).json()["access_token"]
    headers = {"Authorization": f"Bearer {tok}"}
    assert client.get("/autoclaves", headers=headers).status_code == 200

    assert client.post(f"/admin/users/{uid}/deactivate", headers=admin).status_code == 200
    assert client.get("/autoclaves", headers=headers).status_code == 401  # token revoked
    assert client.post("/auth/login", data={"username": "nurse2", "password": "longenough"}).status_code == 403
    # The admin can't lock themselves out.
    assert client.post(f"/admin/users/{ids['admin']}/deactivate", headers=admin).status_code == 409
    assert client.patch(f"/admin/users/{ids['admin']}", json={"role": "ENT_SCHEDULER"}, headers=admin).status_code == 409
    assert "MASTER_DATA_DEACTIVATED" in audit_types(conn)


def test_master_data_equipment_and_autoclaves(ids, conn, client):
    admin = login(client, "admin")
    op = schedule(conn, ids, "bulky", at(12))      # holds 4 linen packs and 1 basic set
    # Quantity can't drop below what planned operations hold.
    r = client.patch(f"/admin/equipment/{ids['linen']}", json={"total_quantity": 3}, headers=admin)
    assert r.status_code == 409 and "can't go below 4" in r.json()["detail"]
    r = client.patch(f"/admin/equipment/{ids['linen']}", json={"total_quantity": 12}, headers=admin)
    assert r.status_code == 200 and r.json()["total_quantity"] == 12
    assert client.patch(f"/admin/equipment/{ids['linen']}", json={"total_quantity": -1}, headers=admin).status_code == 422
    # Referenced equipment is deactivated, never deleted; not while procedures need it.
    assert client.post(f"/admin/equipment/{ids['tonsil']}/deactivate", headers=admin).status_code == 409

    # An autoclave with planned cycles can't be deactivated or shrunk below its load.
    assert client.post(f"/admin/autoclaves/{ids['L1']}/deactivate", headers=admin).status_code == 409
    assert client.patch(f"/admin/autoclaves/{ids['L1']}", json={"capacity": 3}, headers=admin).status_code == 409
    assert client.post(f"/admin/autoclaves/{ids['L2']}/deactivate", headers=admin).status_code == 200
    assert client.post("/admin/autoclaves", json={"autoclave_name": "autoclave-1", "process_id": ids["steam"],
                                                  "capacity": 4}, headers=admin).status_code == 409
    r = client.post("/admin/autoclaves", json={"autoclave_name": "Autoclave-5", "process_id": ids["steam"],
                                               "capacity": 4}, headers=admin)
    assert r.status_code == 201
    names = {a["autoclave_name"]: a for a in client.get("/admin/autoclaves", headers=admin).json()}
    assert names["Linen-2"]["is_active"] is False and names["Autoclave-5"]["status"] == "AVAILABLE"
    # Deactivated autoclaves are never offered for planning.
    assert op_status(conn, op) == "PLANNED"


def test_master_data_procedures_validate_requirements(ids, conn, client):
    admin = login(client, "admin")
    base = {"procedure_name": "Big Linen", "duration_min": 60}
    r = client.post("/admin/procedures", json={**base, "requirements": [{"equipment_id": ids["linen"], "quantity": 9}]},
                    headers=admin)
    assert r.status_code == 422 and "exceeds the largest compatible autoclave capacity (8)" in r.json()["detail"]
    r = client.post("/admin/procedures", json={**base, "requirements": [{"equipment_id": ids["tonsil"], "quantity": 4}]},
                    headers=admin)
    assert r.status_code == 422 and "only 3 exist" in r.json()["detail"]
    dup = [{"equipment_id": ids["basic"], "quantity": 1}, {"equipment_id": ids["basic"], "quantity": 1}]
    assert client.post("/admin/procedures", json={**base, "requirements": dup}, headers=admin).status_code == 422
    r = client.post("/admin/procedures", json={**base, "requirements": [{"equipment_id": ids["linen"], "quantity": 2}]},
                    headers=admin)
    assert r.status_code == 201, r.text
    pid = r.json()["procedure_id"]
    r = client.patch(f"/admin/procedures/{pid}", json={"requirements": [{"equipment_id": ids["basic"], "quantity": 1}]},
                     headers=admin)
    assert r.status_code == 200
    proc = next(p for p in client.get("/admin/procedures", headers=admin).json() if p["procedure_id"] == pid)
    assert [(q["equipment_name"], q["quantity"]) for q in proc["requirements"]] == [("ENT Basic Set", 1)]

    # A deactivated procedure can't be scheduled.
    assert client.post(f"/admin/procedures/{pid}/deactivate", headers=admin).status_code == 200
    start = (datetime.now(timezone.utc) + timedelta(hours=3)).isoformat()
    r = client.post("/operations", json={"procedure_id": pid, "scheduled_start": start, "patient_id": ids["patient"]},
                    headers=login(client, "sched"))
    assert r.status_code == 422 and "deactivated" in r.json()["detail"]


def test_master_data_process_duration_locked_while_cycles_planned(ids, conn, client):
    admin = login(client, "admin")
    schedule(conn, ids, "tonsillectomy", at(12))
    r = client.patch(f"/admin/processes/{ids['steam']}", json={"duration_min": 20}, headers=admin)
    assert r.status_code == 409
    r = client.patch(f"/admin/processes/{ids['steam']}", json={"temperature_c": 135}, headers=admin)
    assert r.status_code == 200 and float(r.json()["temperature_c"]) == 135.0
    # Still used by active autoclaves and equipment.
    assert client.post(f"/admin/processes/{ids['steam']}/deactivate", headers=admin).status_code == 409


# ---------------------------------------------------------------------------
# Ask the data: admin only, read-only, no invented answers
# ---------------------------------------------------------------------------

def test_assistant_is_admin_only_and_does_not_guess(ids, conn, client, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "gemini_api_key", "")
    assert client.post("/assistant/query", json={"question": "at risk?"},
                       headers=login(client, "sched")).status_code == 403
    r = client.post("/assistant/query", json={"question": "what is the weather in Paris"},
                    headers=login(client, "admin"))
    assert r.status_code == 400 and "can't be answered" in r.json()["detail"]
