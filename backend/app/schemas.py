from datetime import datetime

from pydantic import BaseModel, field_validator


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    role: str
    username: str


class OperationCreate(BaseModel):
    procedure_id: int
    scheduled_start: datetime

    @field_validator("scheduled_start")
    @classmethod
    def must_have_timezone(cls, value: datetime) -> datetime:
        # "In the future" is checked by the router against the workflow clock
        # (simulated in Demo Mode), not this process's wall clock.
        if value.tzinfo is None:
            value = value.astimezone()
        return value

    @field_validator("procedure_id")
    @classmethod
    def must_be_positive(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("procedure_id must be positive")
        return value


class OperationOut(BaseModel):
    operation_id: int
    procedure_id: int
    procedure_name: str
    user_id: int
    scheduled_start: datetime
    status: str
    # Plan summary (filled by list/detail reads).
    scheduled_by: str | None = None
    ready_deadline: datetime | None = None
    expected_ready: datetime | None = None
    batch_count: int = 0
    completed_batches: int = 0
    pending_approval: int = 0
    unresolved_batches: int = 0


class BatchContent(BaseModel):
    equipment_id: int
    equipment_name: str
    category: str
    quantity: int


class BatchOut(BaseModel):
    batch_id: int
    autoclave_id: int
    autoclave_name: str
    start_time: datetime
    expected_end: datetime
    status: str
    display_status: str | None = None
    process_name: str | None = None
    replaces_batch_id: int | None = None
    replaced_by_batch_id: int | None = None
    approved_at: datetime | None = None
    approved_by_name: str | None = None
    actual_start: datetime | None = None
    started_by_name: str | None = None
    completed_at: datetime | None = None
    completed_by_name: str | None = None
    load: int = 0
    capacity: int | None = None
    contents: list[BatchContent] = []


class OperationPlanResult(BaseModel):
    operation: OperationOut
    planning_status: str
    message: str | None = None
    batches: list[BatchOut] = []
    requirements: list[dict] = []


class BatchAssignment(BaseModel):
    autoclave_id: int
    # Omit to take the earliest free slot on that autoclave.
    start_time: datetime | None = None
