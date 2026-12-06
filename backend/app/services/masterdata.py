"""Admin master data: users, sterilisation processes, equipment, autoclaves,
procedures and their equipment requirements.

Records are added, edited, deactivated and reactivated; never deleted, so
operational history keeps pointing at real rows. Every change is validated
against the live operational data and written to the audit trail in the same
transaction.
"""
import re

from app.auth import hash_password
from app.services import audit
from app.services.recovery import WorkflowError
from app.services.scheduling import db_now

ROLES = ("ENT_SCHEDULER", "STERILISATION_STAFF", "ADMIN")
CATEGORIES = ("INSTRUMENT", "LINEN")
USERNAME_RE = re.compile(r"^[A-Za-z0-9._-]{3,50}$")
ACTIVE_BATCH = "('PLANNED', 'RUNNING')"


def _bad(msg: str, code: int = 422):
    raise WorkflowError(msg, code)


def _text(value, field: str, max_len: int) -> str:
    value = (value or "").strip()
    if not value:
        _bad(f"{field} is required")
    if len(value) > max_len:
        _bad(f"{field} must be at most {max_len} characters")
    return value


def _int(value, field: str, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or int(value) != value:
        _bad(f"{field} must be a whole number")
    value = int(value)
    if not lo <= value <= hi:
        _bad(f"{field} must be between {lo} and {hi}")
    return value


def _num(value, field: str, lo: float, hi: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        _bad(f"{field} must be a number")
    if not lo <= value <= hi:
        _bad(f"{field} must be between {lo} and {hi}")
    return round(float(value), 1)


def _unique(conn, table: str, column: str, key: str, value: str, value_id: int | None, label: str):
    row = conn.execute(
        f"SELECT {key} FROM {table} WHERE lower({column}) = lower(%s)"
        + (f" AND {key} <> %s" if value_id is not None else ""),
        (value, value_id) if value_id is not None else (value,),
    ).fetchone()
    if row:
        _bad(f"{label} '{value}' already exists", 409)


def _get(conn, sql: str, entity_id: int, label: str) -> dict:
    row = conn.execute(sql, (entity_id,)).fetchone()
    if row is None:
        _bad(f"{label} {entity_id} not found", 404)
    return row


def _log(conn, actor, event, entity_type, entity_id, summary, changes=None, **refs):
    audit.record(conn, event, entity_type, entity_id, summary, actor=actor, changes=changes, **refs)


# ---------------------------------------------------------------------------
# Lists
# ---------------------------------------------------------------------------

def list_users(conn):
    return conn.execute(
        "SELECT user_id, username, name, role, is_active FROM users ORDER BY is_active DESC, role, username"
    ).fetchall()


def list_processes(conn):
    return conn.execute(
        """
        SELECT sp.process_id, sp.process_name, sp.temperature_c, sp.duration_min, sp.is_active,
               (SELECT count(*) FROM autoclaves a WHERE a.process_id = sp.process_id AND a.is_active)::int AS autoclave_count,
               (SELECT count(*) FROM equipments e WHERE e.process_id = sp.process_id AND e.is_active)::int AS equipment_count
        FROM sterilisation_processes sp ORDER BY sp.is_active DESC, sp.process_name
        """
    ).fetchall()


def list_equipment(conn):
    return conn.execute(
        """
        SELECT e.equipment_id, e.equipment_name, e.category, e.process_id, sp.process_name,
               e.total_quantity, e.is_active,
               COALESCE((SELECT SUM(bc.quantity) FROM batch_contents bc
                         JOIN sterilisation_batches b ON b.batch_id = bc.batch_id
                         WHERE bc.equipment_id = e.equipment_id AND b.status IN ('PLANNED', 'RUNNING')), 0)::int
                   AS in_active_batches
        FROM equipments e JOIN sterilisation_processes sp ON sp.process_id = e.process_id
        ORDER BY e.is_active DESC, e.equipment_name
        """
    ).fetchall()


def list_autoclaves(conn):
    return conn.execute(
        """
        SELECT a.autoclave_id, a.autoclave_name, a.process_id, sp.process_name, a.capacity,
               a.status, a.is_active,
               (SELECT count(*) FROM sterilisation_batches b
                WHERE b.autoclave_id = a.autoclave_id AND b.status IN ('PLANNED', 'RUNNING'))::int AS active_batches
        FROM autoclaves a JOIN sterilisation_processes sp ON sp.process_id = a.process_id
        ORDER BY a.is_active DESC, a.autoclave_name
        """
    ).fetchall()


def list_procedures(conn):
    procs = conn.execute(
        "SELECT procedure_id, procedure_name, duration_min, is_active FROM procedures "
        "ORDER BY is_active DESC, procedure_name"
    ).fetchall()
    reqs = conn.execute(
        """
        SELECT pr.procedure_id, pr.equipment_id, e.equipment_name, e.category, e.is_active,
               pr.quantity, sp.process_name
        FROM procedure_requirements pr
        JOIN equipments e ON e.equipment_id = pr.equipment_id
        JOIN sterilisation_processes sp ON sp.process_id = e.process_id
        ORDER BY sp.process_name, e.equipment_name
        """
    ).fetchall()
    by = {}
    for r in reqs:
        by.setdefault(r["procedure_id"], []).append(r)
    for p in procs:
        p["requirements"] = by.get(p["procedure_id"], [])
    return procs


# ---------------------------------------------------------------------------
# Users
# ---------------------------------------------------------------------------

def _active_admins(conn, excluding: int) -> int:
    return conn.execute(
        "SELECT count(*) FROM users WHERE role = 'ADMIN' AND is_active AND user_id <> %s", (excluding,)
    ).fetchone()["count"]


def create_user(conn, data: dict, actor: dict) -> dict:
    username = _text(data.get("username"), "Username", 50)
    if not USERNAME_RE.match(username):
        _bad("Username must be 3-50 letters, digits, dots, dashes or underscores")
    name = _text(data.get("name"), "Name", 100)
    role = data.get("role")
    if role not in ROLES:
        _bad(f"Role must be one of {', '.join(ROLES)}")
    password = data.get("password") or ""
    if len(password) < 8:
        _bad("Password must be at least 8 characters")
    _unique(conn, "users", "username", "user_id", username, None, "Username")
    row = conn.execute(
        "INSERT INTO users (username, name, password_hash, role) VALUES (%s, %s, %s, %s) "
        "RETURNING user_id, username, name, role, is_active",
        (username, name, hash_password(password), role),
    ).fetchone()
    _log(conn, actor, audit.MASTER_DATA_CREATED, "user", row["user_id"],
         f"User {username} ({name}) created with role {role}",
         {"username": username, "name": name, "role": role})
    return row


def update_user(conn, user_id: int, data: dict, actor: dict) -> dict:
    before = _get(conn, "SELECT user_id, username, name, role, is_active FROM users WHERE user_id = %s FOR UPDATE",
                  user_id, "User")
    after = {}
    if "username" in data and data["username"] is not None:
        after["username"] = _text(data["username"], "Username", 50)
        if not USERNAME_RE.match(after["username"]):
            _bad("Username must be 3-50 letters, digits, dots, dashes or underscores")
        _unique(conn, "users", "username", "user_id", after["username"], user_id, "Username")
    if "name" in data and data["name"] is not None:
        after["name"] = _text(data["name"], "Name", 100)
    if "role" in data and data["role"] is not None:
        if data["role"] not in ROLES:
            _bad(f"Role must be one of {', '.join(ROLES)}")
        after["role"] = data["role"]
        if after["role"] != before["role"]:
            if user_id == actor["user_id"]:
                _bad("You can't change your own role", 409)
            if before["role"] == "ADMIN" and before["is_active"] and _active_admins(conn, user_id) == 0:
                _bad("This is the last active admin; their role can't be changed", 409)
    changes = audit.diff(before, after, ("username", "name", "role"))
    password = data.get("password")
    if password:
        if len(password) < 8:
            _bad("Password must be at least 8 characters")
        conn.execute("UPDATE users SET password_hash = %s WHERE user_id = %s", (hash_password(password), user_id))
        changes["password"] = "reset"
    if not changes:
        _bad("Nothing to change", 422)
    for f in ("username", "name", "role"):
        if f in after:
            conn.execute(f"UPDATE users SET {f} = %s WHERE user_id = %s", (after[f], user_id))
    _log(conn, actor, audit.MASTER_DATA_UPDATED, "user", user_id,
         f"User {before['username']} updated: " + ", ".join(changes), changes)
    return conn.execute("SELECT user_id, username, name, role, is_active FROM users WHERE user_id = %s",
                        (user_id,)).fetchone()


def set_user_active(conn, user_id: int, active: bool, actor: dict) -> dict:
    u = _get(conn, "SELECT user_id, username, role, is_active FROM users WHERE user_id = %s FOR UPDATE",
             user_id, "User")
    if u["is_active"] == active:
        _bad(f"User {u['username']} is already {'active' if active else 'deactivated'}", 409)
    if not active:
        if user_id == actor["user_id"]:
            _bad("You can't deactivate your own account", 409)
        if u["role"] == "ADMIN" and _active_admins(conn, user_id) == 0:
            _bad("This is the last active admin and can't be deactivated", 409)
    conn.execute("UPDATE users SET is_active = %s WHERE user_id = %s", (active, user_id))
    _log(conn, actor, audit.MASTER_DATA_REACTIVATED if active else audit.MASTER_DATA_DEACTIVATED,
         "user", user_id, f"User {u['username']} {'reactivated' if active else 'deactivated'}",
         {"is_active": {"from": not active, "to": active}})
    return {**u, "is_active": active}


# ---------------------------------------------------------------------------
# Sterilisation processes
# ---------------------------------------------------------------------------

def _process_fields(data: dict, partial: bool) -> dict:
    out = {}
    if not partial or data.get("process_name") is not None:
        out["process_name"] = _text(data.get("process_name"), "Process name", 50)
    if not partial or data.get("temperature_c") is not None:
        out["temperature_c"] = _num(data.get("temperature_c"), "Temperature (°C)", 1, 300)
    if not partial or data.get("duration_min") is not None:
        out["duration_min"] = _int(data.get("duration_min"), "Cycle duration (min)", 1, 600)
    return out


def create_process(conn, data: dict, actor: dict) -> dict:
    f = _process_fields(data, False)
    _unique(conn, "sterilisation_processes", "process_name", "process_id", f["process_name"], None, "Process")
    row = conn.execute(
        "INSERT INTO sterilisation_processes (process_name, temperature_c, duration_min) VALUES (%s, %s, %s) "
        "RETURNING process_id, process_name, temperature_c, duration_min, is_active",
        (f["process_name"], f["temperature_c"], f["duration_min"]),
    ).fetchone()
    _log(conn, actor, audit.MASTER_DATA_CREATED, "process", row["process_id"],
         f"Process {f['process_name']} created ({f['temperature_c']}°C, {f['duration_min']} min)", f)
    return row


def update_process(conn, process_id: int, data: dict, actor: dict) -> dict:
    before = _get(conn, "SELECT * FROM sterilisation_processes WHERE process_id = %s FOR UPDATE",
                  process_id, "Process")
    before["temperature_c"] = float(before["temperature_c"])
    f = _process_fields(data, True)
    if "process_name" in f:
        _unique(conn, "sterilisation_processes", "process_name", "process_id", f["process_name"], process_id, "Process")
    changes = audit.diff(before, f, ("process_name", "temperature_c", "duration_min"))
    if not changes:
        _bad("Nothing to change")
    if "duration_min" in changes:
        busy = conn.execute(
            f"""SELECT count(*) FROM sterilisation_batches b JOIN autoclaves a ON a.autoclave_id = b.autoclave_id
                WHERE a.process_id = %s AND b.status IN {ACTIVE_BATCH}""",
            (process_id,),
        ).fetchone()["count"]
        if busy:
            _bad(f"{busy} planned or running cycle(s) use this process; the duration can't change until they finish", 409)
    for k in changes:
        conn.execute(f"UPDATE sterilisation_processes SET {k} = %s WHERE process_id = %s", (f[k], process_id))
    _log(conn, actor, audit.MASTER_DATA_UPDATED, "process", process_id,
         f"Process {before['process_name']} updated: " + ", ".join(changes), changes)
    return conn.execute("SELECT * FROM sterilisation_processes WHERE process_id = %s", (process_id,)).fetchone()


def set_process_active(conn, process_id: int, active: bool, actor: dict) -> dict:
    p = _get(conn, "SELECT * FROM sterilisation_processes WHERE process_id = %s FOR UPDATE", process_id, "Process")
    if p["is_active"] == active:
        _bad(f"{p['process_name']} is already {'active' if active else 'deactivated'}", 409)
    if not active:
        used = conn.execute(
            """SELECT (SELECT count(*) FROM autoclaves WHERE process_id = %s AND is_active)::int AS ac,
                      (SELECT count(*) FROM equipments WHERE process_id = %s AND is_active)::int AS eq""",
            (process_id, process_id),
        ).fetchone()
        if used["ac"] or used["eq"]:
            _bad(f"{p['process_name']} is still used by {used['ac']} active autoclave(s) and "
                 f"{used['eq']} active equipment item(s); deactivate or change those first", 409)
    conn.execute("UPDATE sterilisation_processes SET is_active = %s WHERE process_id = %s", (active, process_id))
    _log(conn, actor, audit.MASTER_DATA_REACTIVATED if active else audit.MASTER_DATA_DEACTIVATED,
         "process", process_id, f"Process {p['process_name']} {'reactivated' if active else 'deactivated'}",
         {"is_active": {"from": not active, "to": active}})
    return {**p, "is_active": active}


def _active_process(conn, process_id) -> dict:
    if process_id is None:
        _bad("Sterilisation process is required")
    p = conn.execute("SELECT process_id, process_name, is_active FROM sterilisation_processes WHERE process_id = %s",
                     (process_id,)).fetchone()
    if p is None:
        _bad(f"Process {process_id} not found")
    if not p["is_active"]:
        _bad(f"Process {p['process_name']} is deactivated")
    return p


# ---------------------------------------------------------------------------
# Equipment
# ---------------------------------------------------------------------------

def _peak_commitment(conn, equipment_id: int) -> int:
    """Most sets of this equipment committed at any one moment (busy window =
    batch start -> operation end) by batches that still hold equipment."""
    row = conn.execute(
        """
        WITH w AS (
            SELECT bc.quantity, b.start_time AS s,
                   so.scheduled_start + make_interval(mins => p.duration_min) AS e
            FROM batch_contents bc
            JOIN sterilisation_batches b ON b.batch_id = bc.batch_id
            JOIN scheduled_operations so ON so.operation_id = b.operation_id
            JOIN procedures p ON p.procedure_id = so.procedure_id
            WHERE bc.equipment_id = %s AND b.status IN ('PLANNED', 'RUNNING', 'COMPLETED')
              AND so.status NOT IN ('COMPLETED', 'CANCELLED')
              AND so.scheduled_start + make_interval(mins => p.duration_min) > %s
        )
        SELECT COALESCE(MAX((SELECT SUM(w2.quantity) FROM w w2 WHERE w2.s <= w1.s AND w2.e > w1.s)), 0)::int AS peak
        FROM w w1
        """,
        (equipment_id, db_now(conn)),
    ).fetchone()
    return row["peak"]


def _equipment_fields(conn, data: dict, partial: bool) -> dict:
    out = {}
    if not partial or data.get("equipment_name") is not None:
        out["equipment_name"] = _text(data.get("equipment_name"), "Equipment name", 100)
    if not partial or data.get("category") is not None:
        if data.get("category") not in CATEGORIES:
            _bad("Category must be INSTRUMENT or LINEN")
        out["category"] = data["category"]
    if not partial or data.get("process_id") is not None:
        out["process_id"] = _active_process(conn, data.get("process_id"))["process_id"]
    if not partial or data.get("total_quantity") is not None:
        out["total_quantity"] = _int(data.get("total_quantity"), "Quantity", 0, 10000)
    return out


def create_equipment(conn, data: dict, actor: dict) -> dict:
    f = _equipment_fields(conn, data, False)
    _unique(conn, "equipments", "equipment_name", "equipment_id", f["equipment_name"], None, "Equipment")
    row = conn.execute(
        "INSERT INTO equipments (equipment_name, category, process_id, total_quantity) VALUES (%s, %s, %s, %s) "
        "RETURNING equipment_id",
        (f["equipment_name"], f["category"], f["process_id"], f["total_quantity"]),
    ).fetchone()
    _log(conn, actor, audit.MASTER_DATA_CREATED, "equipment", row["equipment_id"],
         f"Equipment {f['equipment_name']} created ({f['total_quantity']} in stock)", f)
    return row


def update_equipment(conn, equipment_id: int, data: dict, actor: dict) -> dict:
    before = _get(conn, "SELECT * FROM equipments WHERE equipment_id = %s FOR UPDATE", equipment_id, "Equipment")
    f = _equipment_fields(conn, data, True)
    if "equipment_name" in f:
        _unique(conn, "equipments", "equipment_name", "equipment_id", f["equipment_name"], equipment_id, "Equipment")
    changes = audit.diff(before, f, ("equipment_name", "category", "process_id", "total_quantity"))
    if not changes:
        _bad("Nothing to change")
    if "total_quantity" in changes:
        peak = _peak_commitment(conn, equipment_id)
        if f["total_quantity"] < peak:
            _bad(f"{peak} sets are committed to planned operations at the same time; "
                 f"the quantity can't go below {peak}", 409)
        need = conn.execute(
            """SELECT p.procedure_name, pr.quantity FROM procedure_requirements pr
               JOIN procedures p ON p.procedure_id = pr.procedure_id
               WHERE pr.equipment_id = %s AND p.is_active AND pr.quantity > %s
               ORDER BY pr.quantity DESC LIMIT 1""",
            (equipment_id, f["total_quantity"]),
        ).fetchone()
        if need:
            _bad(f"{need['procedure_name']} needs {need['quantity']} of this equipment; "
                 f"the quantity can't go below {need['quantity']}", 409)
    if "process_id" in changes:
        used = conn.execute(
            f"""SELECT (SELECT count(*) FROM procedure_requirements WHERE equipment_id = %s)::int AS reqs,
                       (SELECT count(*) FROM batch_contents bc JOIN sterilisation_batches b ON b.batch_id = bc.batch_id
                        WHERE bc.equipment_id = %s AND b.status IN {ACTIVE_BATCH})::int AS batches""",
            (equipment_id, equipment_id),
        ).fetchone()
        if used["reqs"] or used["batches"]:
            _bad("This equipment is used in procedure requirements or planned cycles; "
                 "its sterilisation process can't change", 409)
    for k in changes:
        conn.execute(f"UPDATE equipments SET {k} = %s WHERE equipment_id = %s", (f[k], equipment_id))
    _log(conn, actor, audit.MASTER_DATA_UPDATED, "equipment", equipment_id,
         f"Equipment {before['equipment_name']} updated: "
         + ", ".join(f"{k} {v['from']} -> {v['to']}" for k, v in changes.items()), changes)
    return conn.execute("SELECT * FROM equipments WHERE equipment_id = %s", (equipment_id,)).fetchone()


def set_equipment_active(conn, equipment_id: int, active: bool, actor: dict) -> dict:
    e = _get(conn, "SELECT * FROM equipments WHERE equipment_id = %s FOR UPDATE", equipment_id, "Equipment")
    if e["is_active"] == active:
        _bad(f"{e['equipment_name']} is already {'active' if active else 'deactivated'}", 409)
    if active:
        _active_process(conn, e["process_id"])
    else:
        busy = conn.execute(
            f"""SELECT count(*) FROM batch_contents bc JOIN sterilisation_batches b ON b.batch_id = bc.batch_id
                WHERE bc.equipment_id = %s AND b.status IN {ACTIVE_BATCH}""",
            (equipment_id,),
        ).fetchone()["count"]
        if busy:
            _bad(f"{e['equipment_name']} is in {busy} planned or running cycle(s); it can't be deactivated yet", 409)
        procs = conn.execute(
            """SELECT p.procedure_name FROM procedure_requirements pr JOIN procedures p ON p.procedure_id = pr.procedure_id
               WHERE pr.equipment_id = %s AND p.is_active ORDER BY 1""",
            (equipment_id,),
        ).fetchall()
        if procs:
            _bad(f"{e['equipment_name']} is required by {', '.join(p['procedure_name'] for p in procs)}; "
                 "remove it from those procedures first", 409)
    conn.execute("UPDATE equipments SET is_active = %s WHERE equipment_id = %s", (active, equipment_id))
    _log(conn, actor, audit.MASTER_DATA_REACTIVATED if active else audit.MASTER_DATA_DEACTIVATED,
         "equipment", equipment_id, f"Equipment {e['equipment_name']} {'reactivated' if active else 'deactivated'}",
         {"is_active": {"from": not active, "to": active}})
    return {**e, "is_active": active}


# ---------------------------------------------------------------------------
# Autoclaves
# ---------------------------------------------------------------------------

def _autoclave_fields(conn, data: dict, partial: bool) -> dict:
    out = {}
    if not partial or data.get("autoclave_name") is not None:
        out["autoclave_name"] = _text(data.get("autoclave_name"), "Autoclave name", 50)
    if not partial or data.get("process_id") is not None:
        out["process_id"] = _active_process(conn, data.get("process_id"))["process_id"]
    if not partial or data.get("capacity") is not None:
        out["capacity"] = _int(data.get("capacity"), "Capacity", 1, 1000)
    return out


def create_autoclave(conn, data: dict, actor: dict) -> dict:
    f = _autoclave_fields(conn, data, False)
    _unique(conn, "autoclaves", "autoclave_name", "autoclave_id", f["autoclave_name"], None, "Autoclave")
    row = conn.execute(
        "INSERT INTO autoclaves (autoclave_name, process_id, capacity, status) VALUES (%s, %s, %s, 'AVAILABLE') "
        "RETURNING autoclave_id",
        (f["autoclave_name"], f["process_id"], f["capacity"]),
    ).fetchone()
    _log(conn, actor, audit.MASTER_DATA_CREATED, "autoclave", row["autoclave_id"],
         f"Autoclave {f['autoclave_name']} added (capacity {f['capacity']})", f,
         autoclave_id=row["autoclave_id"])
    return row


def update_autoclave(conn, autoclave_id: int, data: dict, actor: dict) -> dict:
    before = _get(conn, "SELECT * FROM autoclaves WHERE autoclave_id = %s FOR UPDATE", autoclave_id, "Autoclave")
    f = _autoclave_fields(conn, data, True)
    if "autoclave_name" in f:
        _unique(conn, "autoclaves", "autoclave_name", "autoclave_id", f["autoclave_name"], autoclave_id, "Autoclave")
    changes = audit.diff(before, f, ("autoclave_name", "process_id", "capacity"))
    if not changes:
        _bad("Nothing to change")
    if "capacity" in changes:
        load = conn.execute(
            f"""SELECT COALESCE(MAX(t.load), 0)::int AS load FROM (
                    SELECT SUM(bc.quantity) AS load FROM sterilisation_batches b
                    JOIN batch_contents bc ON bc.batch_id = b.batch_id
                    WHERE b.autoclave_id = %s AND b.status IN {ACTIVE_BATCH} GROUP BY b.batch_id) t""",
            (autoclave_id,),
        ).fetchone()["load"]
        if f["capacity"] < load:
            _bad(f"A planned cycle on this autoclave holds {load} items; capacity can't go below {load}", 409)
    if "process_id" in changes:
        busy = conn.execute(
            f"SELECT count(*) FROM sterilisation_batches WHERE autoclave_id = %s AND status IN {ACTIVE_BATCH}",
            (autoclave_id,),
        ).fetchone()["count"]
        if busy:
            _bad(f"{busy} planned or running cycle(s) are on this autoclave; its process can't change", 409)
    for k in changes:
        conn.execute(f"UPDATE autoclaves SET {k} = %s WHERE autoclave_id = %s", (f[k], autoclave_id))
    _log(conn, actor, audit.MASTER_DATA_UPDATED, "autoclave", autoclave_id,
         f"Autoclave {before['autoclave_name']} updated: "
         + ", ".join(f"{k} {v['from']} -> {v['to']}" for k, v in changes.items()), changes,
         autoclave_id=autoclave_id)
    return conn.execute("SELECT * FROM autoclaves WHERE autoclave_id = %s", (autoclave_id,)).fetchone()


def set_autoclave_active(conn, autoclave_id: int, active: bool, actor: dict) -> dict:
    a = _get(conn, "SELECT * FROM autoclaves WHERE autoclave_id = %s FOR UPDATE", autoclave_id, "Autoclave")
    if a["is_active"] == active:
        _bad(f"{a['autoclave_name']} is already {'active' if active else 'deactivated'}", 409)
    if active:
        _active_process(conn, a["process_id"])
    else:
        busy = conn.execute(
            f"SELECT count(*) FROM sterilisation_batches WHERE autoclave_id = %s AND status IN {ACTIVE_BATCH}",
            (autoclave_id,),
        ).fetchone()["count"]
        if busy:
            _bad(f"{a['autoclave_name']} has {busy} planned or running cycle(s). Staff must reassign them "
                 "(or report the machine failed so they are replanned) before it can be deactivated", 409)
    conn.execute("UPDATE autoclaves SET is_active = %s WHERE autoclave_id = %s", (active, autoclave_id))
    _log(conn, actor, audit.MASTER_DATA_REACTIVATED if active else audit.MASTER_DATA_DEACTIVATED,
         "autoclave", autoclave_id, f"Autoclave {a['autoclave_name']} {'reactivated' if active else 'deactivated'}",
         {"is_active": {"from": not active, "to": active}}, autoclave_id=autoclave_id)
    return {**a, "is_active": active}


# ---------------------------------------------------------------------------
# Procedures and requirements
# ---------------------------------------------------------------------------

def _validate_requirements(conn, items) -> list[dict]:
    if not isinstance(items, list) or not items:
        _bad("A procedure needs at least one equipment requirement")
    seen, clean = set(), []
    for it in items:
        eq_id = it.get("equipment_id") if isinstance(it, dict) else None
        if not isinstance(eq_id, int):
            _bad("Each requirement needs an equipment item")
        if eq_id in seen:
            _bad("Each equipment item can appear only once")
        seen.add(eq_id)
        qty = _int(it.get("quantity"), "Required quantity", 1, 1000)
        e = conn.execute(
            """SELECT e.equipment_id, e.equipment_name, e.total_quantity, e.is_active, e.process_id, sp.process_name
               FROM equipments e JOIN sterilisation_processes sp ON sp.process_id = e.process_id
               WHERE e.equipment_id = %s""",
            (eq_id,),
        ).fetchone()
        if e is None:
            _bad(f"Equipment {eq_id} not found")
        if not e["is_active"]:
            _bad(f"{e['equipment_name']} is deactivated")
        if qty > e["total_quantity"]:
            _bad(f"{qty} x {e['equipment_name']} requested, but only {e['total_quantity']} exist")
        clean.append({**e, "quantity": qty})
    # Each process group becomes one batch, so it must fit an active autoclave.
    by_process: dict[int, list] = {}
    for c in clean:
        by_process.setdefault(c["process_id"], []).append(c)
    for process_id, group in by_process.items():
        load = sum(c["quantity"] for c in group)
        cap = conn.execute(
            "SELECT MAX(capacity) AS cap FROM autoclaves WHERE process_id = %s AND is_active", (process_id,)
        ).fetchone()["cap"]
        if cap is None:
            _bad(f"No active autoclave runs {group[0]['process_name']}, which this equipment needs")
        if load > cap:
            _bad(f"The {group[0]['process_name']} load of {load} items exceeds the largest compatible "
                 f"autoclave capacity ({cap})")
    return clean


def _save_requirements(conn, procedure_id: int, clean: list[dict]) -> None:
    conn.execute("DELETE FROM procedure_requirements WHERE procedure_id = %s", (procedure_id,))
    for c in clean:
        conn.execute("INSERT INTO procedure_requirements (procedure_id, equipment_id, quantity) VALUES (%s, %s, %s)",
                     (procedure_id, c["equipment_id"], c["quantity"]))


def _req_map(conn, procedure_id: int) -> dict:
    return {r["equipment_name"]: r["quantity"] for r in conn.execute(
        """SELECT e.equipment_name, pr.quantity FROM procedure_requirements pr
           JOIN equipments e ON e.equipment_id = pr.equipment_id WHERE pr.procedure_id = %s""",
        (procedure_id,),
    ).fetchall()}


def create_procedure(conn, data: dict, actor: dict) -> dict:
    name = _text(data.get("procedure_name"), "Procedure name", 100)
    duration = _int(data.get("duration_min"), "Duration (min)", 1, 1440)
    _unique(conn, "procedures", "procedure_name", "procedure_id", name, None, "Procedure")
    clean = _validate_requirements(conn, data.get("requirements"))
    row = conn.execute(
        "INSERT INTO procedures (procedure_name, duration_min) VALUES (%s, %s) RETURNING procedure_id",
        (name, duration),
    ).fetchone()
    _save_requirements(conn, row["procedure_id"], clean)
    _log(conn, actor, audit.MASTER_DATA_CREATED, "procedure", row["procedure_id"],
         f"Procedure {name} created ({duration} min, {len(clean)} equipment item(s))",
         {"procedure_name": name, "duration_min": duration,
          "requirements": {c["equipment_name"]: c["quantity"] for c in clean}})
    return row


def update_procedure(conn, procedure_id: int, data: dict, actor: dict) -> dict:
    before = _get(conn, "SELECT * FROM procedures WHERE procedure_id = %s FOR UPDATE", procedure_id, "Procedure")
    f = {}
    if data.get("procedure_name") is not None:
        f["procedure_name"] = _text(data["procedure_name"], "Procedure name", 100)
        _unique(conn, "procedures", "procedure_name", "procedure_id", f["procedure_name"], procedure_id, "Procedure")
    if data.get("duration_min") is not None:
        f["duration_min"] = _int(data["duration_min"], "Duration (min)", 1, 1440)
    changes = audit.diff(before, f, ("procedure_name", "duration_min"))
    if "duration_min" in changes:
        open_ops = conn.execute(
            """SELECT count(*) FROM scheduled_operations WHERE procedure_id = %s
               AND status NOT IN ('COMPLETED', 'CANCELLED')""",
            (procedure_id,),
        ).fetchone()["count"]
        if open_ops:
            _bad(f"{open_ops} open operation(s) use this procedure; its duration (which sets how long "
                 "equipment is held) can't change until they are completed or cancelled", 409)
    if data.get("requirements") is not None:
        clean = _validate_requirements(conn, data["requirements"])
        old = _req_map(conn, procedure_id)
        new = {c["equipment_name"]: c["quantity"] for c in clean}
        if old != new:
            changes["requirements"] = {"from": old, "to": new}
            _save_requirements(conn, procedure_id, clean)
    if not changes:
        _bad("Nothing to change")
    for k in ("procedure_name", "duration_min"):
        if k in changes:
            conn.execute(f"UPDATE procedures SET {k} = %s WHERE procedure_id = %s", (f[k], procedure_id))
    _log(conn, actor, audit.MASTER_DATA_UPDATED, "procedure", procedure_id,
         f"Procedure {before['procedure_name']} updated: " + ", ".join(changes)
         + (" (applies to operations scheduled from now on)" if "requirements" in changes else ""), changes)
    return conn.execute("SELECT * FROM procedures WHERE procedure_id = %s", (procedure_id,)).fetchone()


def set_procedure_active(conn, procedure_id: int, active: bool, actor: dict) -> dict:
    p = _get(conn, "SELECT * FROM procedures WHERE procedure_id = %s FOR UPDATE", procedure_id, "Procedure")
    if p["is_active"] == active:
        _bad(f"{p['procedure_name']} is already {'active' if active else 'deactivated'}", 409)
    if active:
        reqs = conn.execute(
            """SELECT pr.equipment_id, pr.quantity FROM procedure_requirements pr WHERE pr.procedure_id = %s""",
            (procedure_id,),
        ).fetchall()
        _validate_requirements(conn, [dict(r) for r in reqs])
    conn.execute("UPDATE procedures SET is_active = %s WHERE procedure_id = %s", (active, procedure_id))
    _log(conn, actor, audit.MASTER_DATA_REACTIVATED if active else audit.MASTER_DATA_DEACTIVATED,
         "procedure", procedure_id,
         f"Procedure {p['procedure_name']} {'reactivated' if active else 'deactivated'}"
         + ("" if active else " (no new operations can be scheduled; existing ones are unaffected)"),
         {"is_active": {"from": not active, "to": active}})
    return {**p, "is_active": active}
