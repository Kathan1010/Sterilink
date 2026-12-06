"""Shared slot-finding and booking primitives used by the EDF planner and the
failure-recovery replanner.

The database stays the final authority: every booking is an INSERT inside a
savepoint, so the EXCLUDE constraint (no overlapping active cycles on one
autoclave), the capacity trigger, the process-match trigger and the
equipment-availability trigger all run exactly as they do for any other
write. Python only proposes candidate slots and records why a candidate was
rejected.
"""
import heapq
import re
from datetime import datetime, timedelta

import psycopg

from app.services import clock

READY_BUFFER_MIN = 30
SLOTS_PER_AUTOCLAVE = 8
OPERATIONAL_STATUSES = ("AVAILABLE", "RUNNING")
ACTIVE_BATCH_STATUSES = ("PLANNED", "RUNNING")


def db_now(conn: psycopg.Connection) -> datetime:
    """The workflow's "now": real time, or the shared simulated time in Demo
    Mode (see services/clock.py)."""
    return clock.now(conn)


def deadline_for(scheduled_start: datetime) -> datetime:
    """Latest moment a batch may finish and still leave the ready buffer."""
    return scheduled_start - timedelta(minutes=READY_BUFFER_MIN)


def busy_intervals(conn, autoclave_id: int, after: datetime) -> list[tuple[datetime, datetime]]:
    rows = conn.execute(
        """
        SELECT start_time, expected_end FROM sterilisation_batches
        WHERE autoclave_id = %s AND status IN ('PLANNED', 'RUNNING') AND expected_end > %s
        ORDER BY start_time
        """,
        (autoclave_id, after),
    ).fetchall()
    return [(r["start_time"], r["expected_end"]) for r in rows]


def slot_is_free(intervals, start: datetime, end: datetime) -> bool:
    return all(e <= start or s >= end for s, e in intervals)


def free_slots(intervals, earliest: datetime, duration: timedelta, limit: int = SLOTS_PER_AUTOCLAVE) -> list[datetime]:
    """Earliest start time in each free gap at or after `earliest`."""
    candidates = sorted({earliest, *(e for _, e in intervals if e > earliest)})
    out = []
    for start in candidates:
        if slot_is_free(intervals, start, start + duration):
            out.append(start)
            if len(out) >= limit:
                break
    return out


def classify_db_error(exc: psycopg.errors.Error) -> tuple[str, str]:
    """Map a database rejection to (code, human-readable reason)."""
    message = (exc.diag.message_primary or str(exc)).strip()
    if isinstance(exc, psycopg.errors.ExclusionViolation):
        return "SCHEDULE_CONFLICT", "Overlaps another active cycle on this autoclave"
    if "exceeds autoclave capacity" in message:
        m = re.search(r"\((\d+) > (\d+)\)", message)
        if m:
            return "CAPACITY_EXCEEDED", f"Load of {m.group(1)} items exceeds capacity {m.group(2)}"
        return "CAPACITY_EXCEEDED", message
    if "unavailable" in message and "Equipment" in message:
        return "EQUIPMENT_UNAVAILABLE", message
    if "different sterilisation process" in message:
        return "PROCESS_MISMATCH", message
    return "REJECTED", message


def try_book(conn, operation_id: int, autoclave_id: int, start_time: datetime, items,
             replaces_batch_id: int | None = None):
    """Insert one batch with its contents inside a savepoint.

    Returns (batch_row, None) on success, or (None, (code, reason)) when the
    database rejects it; in that case nothing from the attempt is left behind.
    """
    try:
        with conn.transaction():
            conn.execute(
                "SELECT autoclave_id FROM autoclaves WHERE autoclave_id = %s FOR UPDATE",
                (autoclave_id,),
            )
            batch = conn.execute(
                """
                INSERT INTO sterilisation_batches (operation_id, autoclave_id, start_time, replaces_batch_id)
                VALUES (%s, %s, %s, %s)
                RETURNING batch_id, autoclave_id, start_time, expected_end, status
                """,
                (operation_id, autoclave_id, start_time, replaces_batch_id),
            ).fetchone()
            for item in items:
                conn.execute(
                    "INSERT INTO batch_contents (batch_id, equipment_id, quantity) VALUES (%s, %s, %s)",
                    (batch["batch_id"], item["equipment_id"], item["quantity"]),
                )
        return batch, None
    except psycopg.errors.Error as exc:
        code, reason = classify_db_error(exc)
        m = re.search(r"Equipment (\d+) unavailable: (\d+) already committed \+ (\d+) requested > (\d+) total", reason)
        if code == "EQUIPMENT_UNAVAILABLE" and m:
            eq_id, committed, requested, total = map(int, m.groups())
            name = next((i.get("equipment_name") for i in items if i["equipment_id"] == eq_id), None) or f"Equipment #{eq_id}"
            reason = (f"{name} double-booked: {committed} of {total} already committed "
                      f"in that window, {requested} more requested")
        return None, (code, reason)


def book_earliest(conn, operation_id: int, autoclaves: list[dict], earliest: datetime,
                  duration: timedelta, items, replaces_batch_id: int | None = None,
                  preferred_start: datetime | None = None):
    """Book the feasible slot with the earliest completion across `autoclaves`.

    If `preferred_start` is given and an autoclave is free at exactly that
    time, that like-for-like slot is tried first (minimal disruption: the
    completion time does not change). Candidates are tried in order; a
    database rejection moves on to the next slot, and a capacity rejection
    rules the whole autoclave out.

    Returns (booked_row_or_None, attempts) where attempts has one entry per
    autoclave describing the outcome.
    """
    heap = []
    slots_by_ac: dict[int, list[datetime]] = {}
    attempts: dict[int, dict] = {}

    for ac in autoclaves:
        ac_id = ac["autoclave_id"]
        intervals = busy_intervals(conn, ac_id, earliest)
        slots = free_slots(intervals, earliest, duration)
        if (
            preferred_start is not None
            and preferred_start >= earliest
            and slot_is_free(intervals, preferred_start, preferred_start + duration)
        ):
            slots = [preferred_start] + [s for s in slots if s != preferred_start]
        slots_by_ac[ac_id] = slots
        attempts[ac_id] = {
            "autoclave_id": ac_id,
            "autoclave_name": ac["autoclave_name"],
            "capacity": ac["capacity"],
            "result": "NO_FREE_SLOT",
            "reason": "No free slot in the schedule",
            "rejected_slots": [],
        }
        if slots:
            heapq.heappush(heap, _slot_key(slots[0], duration, preferred_start) + (ac_id, 0))

    while heap:
        *_, ac_id, idx = heapq.heappop(heap)
        start = slots_by_ac[ac_id][idx]
        batch, error = try_book(conn, operation_id, ac_id, start, items, replaces_batch_id)
        if batch is not None:
            attempts[ac_id].update(result="SELECTED", reason=None)
            ac = next(a for a in autoclaves if a["autoclave_id"] == ac_id)
            batch = {**batch, "autoclave_name": ac["autoclave_name"]}
            return batch, list(attempts.values())

        code, reason = error
        attempts[ac_id].update(result=code, reason=reason)
        attempts[ac_id]["rejected_slots"].append({"start_time": start, "result": code, "reason": reason})
        if code == "CAPACITY_EXCEEDED" or code == "PROCESS_MISMATCH":
            continue
        if idx + 1 < len(slots_by_ac[ac_id]):
            nxt = slots_by_ac[ac_id][idx + 1]
            heapq.heappush(heap, _slot_key(nxt, duration, preferred_start) + (ac_id, idx + 1))

    return None, list(attempts.values())


def _slot_key(start: datetime, duration: timedelta, preferred_start: datetime | None):
    return (0 if start == preferred_start else 1, start + duration)
