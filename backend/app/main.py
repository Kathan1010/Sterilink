from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.mongo import ensure_indexes
from app.routers import (
    assistant, auth, events, notifications, operations, procedures, simulation,
)

app = FastAPI(title="Sterilink API")


@app.on_event("startup")
def _startup():
    # Create the event-log indexes if MongoDB is reachable (best-effort).
    ensure_indexes()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router)
app.include_router(operations.router)
app.include_router(procedures.router)
app.include_router(simulation.router)
app.include_router(notifications.router)
app.include_router(events.router)
app.include_router(assistant.router)


@app.get("/health")
def health():
    return {"status": "ok"}
