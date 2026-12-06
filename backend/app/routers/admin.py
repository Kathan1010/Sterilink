"""Admin master data: add, edit, deactivate and reactivate. Nothing is ever
hard-deleted, so operational records keep pointing at real rows."""
from fastapi import APIRouter, Body, Depends, HTTPException

from app.auth import require_role
from app.db import get_conn
from app.services import events, masterdata
from app.services.recovery import WorkflowError

router = APIRouter(prefix="/admin", tags=["admin"])

ADMIN = require_role("ADMIN")

ENTITIES = {
    # path: (list, create, update, set_active)
    "users": (masterdata.list_users, masterdata.create_user, masterdata.update_user, masterdata.set_user_active),
    "processes": (masterdata.list_processes, masterdata.create_process, masterdata.update_process,
                  masterdata.set_process_active),
    "equipment": (masterdata.list_equipment, masterdata.create_equipment, masterdata.update_equipment,
                  masterdata.set_equipment_active),
    "autoclaves": (masterdata.list_autoclaves, masterdata.create_autoclave, masterdata.update_autoclave,
                   masterdata.set_autoclave_active),
    "procedures": (masterdata.list_procedures, masterdata.create_procedure, masterdata.update_procedure,
                   masterdata.set_procedure_active),
}


def _entity(kind: str):
    if kind not in ENTITIES:
        raise HTTPException(status_code=404, detail="Unknown master data type")
    return ENTITIES[kind]


def _write(fn, *args):
    with get_conn() as conn:
        try:
            with conn.transaction():
                return fn(conn, *args)
        except WorkflowError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc))


def _mirror(kind: str, action: str, entity_id, user: dict):
    events.log_event(events.MASTER_DATA_CHANGED, actor_user_id=user["user_id"],
                     payload={"type": kind, "action": action, "id": entity_id})


@router.get("/{kind}")
def list_records(kind: str, user: dict = Depends(ADMIN)):
    lister = _entity(kind)[0]
    with get_conn() as conn:
        return lister(conn)


@router.post("/{kind}", status_code=201)
def create_record(kind: str, data: dict = Body(...), user: dict = Depends(ADMIN)):
    row = _write(_entity(kind)[1], data, user)
    _mirror(kind, "created", next(iter(row.values())), user)
    return row


@router.patch("/{kind}/{entity_id}")
def update_record(kind: str, entity_id: int, data: dict = Body(...), user: dict = Depends(ADMIN)):
    row = _write(_entity(kind)[2], entity_id, data, user)
    _mirror(kind, "updated", entity_id, user)
    return row


@router.post("/{kind}/{entity_id}/deactivate")
def deactivate_record(kind: str, entity_id: int, user: dict = Depends(ADMIN)):
    row = _write(_entity(kind)[3], entity_id, False, user)
    _mirror(kind, "deactivated", entity_id, user)
    return row


@router.post("/{kind}/{entity_id}/reactivate")
def reactivate_record(kind: str, entity_id: int, user: dict = Depends(ADMIN)):
    row = _write(_entity(kind)[3], entity_id, True, user)
    _mirror(kind, "reactivated", entity_id, user)
    return row
