from fastapi import APIRouter, Depends, HTTPException

from app.auth import get_current_user
from app.db import get_conn
from app.services.planner import get_requirements

router = APIRouter(prefix="/procedures", tags=["procedures"])


@router.get("")
def list_procedures(user: dict = Depends(get_current_user)):
    """Active procedures (the ones that can be scheduled)."""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT procedure_id, procedure_name, duration_min FROM procedures WHERE is_active ORDER BY procedure_name"
        ).fetchall()
    return rows


@router.get("/{procedure_id}/requirements")
def procedure_requirements(procedure_id: int, user: dict = Depends(get_current_user)):
    """The predefined instrument and linen requirements used to build batches."""
    with get_conn() as conn:
        if conn.execute("SELECT 1 FROM procedures WHERE procedure_id = %s", (procedure_id,)).fetchone() is None:
            raise HTTPException(status_code=404, detail="Procedure not found")
        return get_requirements(conn, procedure_id)
