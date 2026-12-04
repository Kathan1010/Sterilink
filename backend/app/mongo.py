"""MongoDB connection for the append-only event log.

PostgreSQL stays the single source of truth for state; MongoDB holds an
append-only history of what happened (every cycle, failure and replan
decision). The two together are the project's RDBMS + NoSQL integration.
"""
from pymongo import ASCENDING, MongoClient

from app.config import settings

_client: MongoClient | None = None


def get_client() -> MongoClient:
    global _client
    if _client is None:
        # A short timeout so a missing MongoDB fails fast and is swallowed by
        # the best-effort logging layer instead of hanging a request.
        _client = MongoClient(settings.mongo_url, serverSelectionTimeoutMS=2000)
    return _client


def event_collection():
    return get_client()[settings.mongo_db]["event_log"]


def ensure_indexes() -> None:
    """Create the event-log indexes. Best-effort: never raises."""
    try:
        col = event_collection()
        col.create_index([("ts", ASCENDING)])
        col.create_index([("operation_id", ASCENDING)])
        col.create_index([("batch_id", ASCENDING)])
        col.create_index([("autoclave_id", ASCENDING)])
        col.create_index([("event_type", ASCENDING)])
    except Exception:
        pass
