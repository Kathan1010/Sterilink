"""Append-only audit trail in PostgreSQL (table audit_log).

`record` must be called inside the transaction that makes the change it
describes, so an entry exists exactly when the change committed: nothing is
lost if a later step fails, and nothing is recorded for a change that was
rolled back. The table rejects UPDATE and DELETE (trigger + role grants).

The MongoDB event log (services/events.py) is still written after commit as a
best-effort mirror; this table is the reliable history the admin reads.
"""
from fastapi.encoders import jsonable_encoder
from psycopg.types.json import Jsonb

# Event types shown in the admin event log.
OPERATION_SCHEDULED = "OPERATION_SCHEDULED"
PLAN_GENERATED = "PLAN_GENERATED"
PLANNING_FAILED = "PLANNING_FAILED"
PLAN_APPROVED = "PLAN_APPROVED"
BATCH_REASSIGNED = "BATCH_REASSIGNED"
CYCLE_STARTED = "CYCLE_STARTED"
CYCLE_COMPLETED = "CYCLE_COMPLETED"
CYCLE_FAILED = "CYCLE_FAILED"
CYCLE_DUE = "CYCLE_DUE"
MACHINE_FAILED = "MACHINE_FAILED"
MACHINE_MAINTENANCE = "MACHINE_MAINTENANCE"
MACHINE_RESTORED = "MACHINE_RESTORED"
BATCH_REROUTED = "BATCH_REROUTED"
NO_ALTERNATIVE = "NO_ALTERNATIVE"
OPERATION_STATUS_CHANGED = "OPERATION_STATUS_CHANGED"
MASTER_DATA_CREATED = "MASTER_DATA_CREATED"
MASTER_DATA_UPDATED = "MASTER_DATA_UPDATED"
MASTER_DATA_DEACTIVATED = "MASTER_DATA_DEACTIVATED"
MASTER_DATA_REACTIVATED = "MASTER_DATA_REACTIVATED"


def record(conn, event_type: str, entity_type: str, entity_id: int | None, summary: str, *,
           actor: dict | None = None, operation_id: int | None = None,
           batch_id: int | None = None, autoclave_id: int | None = None,
           changes: dict | None = None) -> None:
    """Insert one audit entry. `actor` None means the system derived the change."""
    conn.execute(
        """
        INSERT INTO audit_log (actor_user_id, actor_username, actor_role, event_type,
                               entity_type, entity_id, operation_id, batch_id,
                               autoclave_id, summary, changes)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            actor["user_id"] if actor else None,
            actor["username"] if actor else None,
            actor["role"] if actor else None,
            event_type, entity_type, entity_id, operation_id, batch_id, autoclave_id,
            summary,
            Jsonb(jsonable_encoder(changes)) if changes is not None else None,
        ),
    )


def diff(before: dict, after: dict, fields) -> dict:
    """{field: {"from": old, "to": new}} for the fields that changed."""
    out = {}
    for f in fields:
        if f in after and before.get(f) != after[f]:
            out[f] = {"from": before.get(f), "to": after[f]}
    return out


def query(conn, *, event_type: str | None = None, entity_type: str | None = None,
          actor: str | None = None, operation_id: int | None = None,
          date_from=None, date_to=None, q: str | None = None, limit: int = 200) -> list[dict]:
    where, params = ["TRUE"], []
    if event_type:
        where.append("event_type = %s"); params.append(event_type)
    if entity_type:
        where.append("entity_type = %s"); params.append(entity_type)
    if actor:
        if actor == "system":
            where.append("actor_user_id IS NULL")
        else:
            where.append("actor_username = %s"); params.append(actor)
    if operation_id is not None:
        where.append("operation_id = %s"); params.append(operation_id)
    if date_from is not None:
        where.append("occurred_at >= %s"); params.append(date_from)
    if date_to is not None:
        where.append("occurred_at < %s"); params.append(date_to)
    if q:
        where.append("summary ILIKE %s"); params.append(f"%{q}%")
    params.append(max(1, min(limit, 1000)))
    return conn.execute(
        f"""
        SELECT audit_id, occurred_at, actor_user_id, actor_username, actor_role, event_type,
               entity_type, entity_id, operation_id, batch_id, autoclave_id, summary, changes
        FROM audit_log WHERE {' AND '.join(where)}
        ORDER BY occurred_at DESC, audit_id DESC
        LIMIT %s
        """,
        params,
    ).fetchall()
