from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.mongo import ensure_indexes
from app.routers import (
    admin, assistant, auth, clock, events, notifications, operations, procedures, sterilisation, settings as settings_routes,
)
from app.services import reminders

app = FastAPI(title="Sterilink API")


@app.on_event("startup")
def _startup():
    # Create the event-log indexes if MongoDB is reachable (best-effort).
    ensure_indexes()
    # Upcoming-cycle and cycle-due reminders for sterilisation staff.
    reminders.start_background()


@app.on_event("shutdown")
def _shutdown():
    reminders.stop_background()


app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip().rstrip("/") for origin in settings.cors_origins.split(",") if origin.strip()],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router)
app.include_router(operations.router)
app.include_router(procedures.router)
app.include_router(sterilisation.router)
app.include_router(notifications.router)
app.include_router(events.router)
app.include_router(assistant.router)
app.include_router(admin.router)
app.include_router(settings_routes.router)
app.include_router(clock.router)


@app.get("/health")
def health():
    return {"status": "ok"}
