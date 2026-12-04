"""AI assistant: natural-language question -> read-only SQL -> answer."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.auth import require_role
from app.services import assistant

router = APIRouter(prefix="/assistant", tags=["assistant"])

ANY_ROLE = require_role("ENT_SCHEDULER", "STERILISATION_STAFF", "ADMIN")


class Question(BaseModel):
    question: str


@router.post("/query")
def query(body: Question, user: dict = Depends(ANY_ROLE)):
    try:
        return assistant.answer(body.question)
    except assistant.AssistantError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
