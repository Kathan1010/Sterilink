"""Natural-language question -> read-only SQL -> answer.

Safety has two independent layers:

1. The generated SQL is validated here: it must be a single SELECT (or WITH)
   statement with no data-modifying keywords and no multiple statements.
2. It is executed through a dedicated read-only PostgreSQL connection
   (settings.readonly_database_url, the sterilink_readonly role), which has no
   INSERT/UPDATE/DELETE privilege and cannot read password hashes. So even if
   the validation were bypassed, the database itself refuses any write.

The model is shown only the reporting views, so questions are answered from the
safe, curated surface rather than raw tables.
"""
import re

import psycopg
from psycopg.rows import dict_row

from app.config import settings
from app.services.llm import LLMError, get_provider

AUTOCLAVE_SCHEDULE_QUESTION = "Show the autoclave schedule"
AUTOCLAVE_SCHEDULE_SQL = (
    "SELECT autoclave_name, autoclave_status, procedure_name, start_time, expected_end, batch_status "
    "FROM v_autoclave_schedule ORDER BY start_time NULLS LAST, autoclave_name, batch_id LIMIT 200"
)

# Views the assistant is allowed to query, with their columns, as the prompt
# the model sees. Kept in sync with database/views.sql.
SCHEMA_DOC = """
You can query ONLY these PostgreSQL views (all times are timestamptz):

v_operations_at_risk(operation_id, procedure_name, scheduled_start,
    ready_deadline, expected_ready, unresolved_batches, minutes_late)
  -- operations currently AT_RISK of delay.

v_autoclave_schedule(autoclave_id, autoclave_name, autoclave_status,
    process_name, capacity, batch_id, operation_id, procedure_name,
    start_time, expected_end, batch_status, load)
  -- each autoclave's planned/running cycles.

v_equipment_usage(equipment_id, equipment_name, category, process_name,
    total_quantity, committed, available)
  -- equipment stock vs what is committed to active cycles. category is
     'INSTRUMENT' or 'LINEN'.

v_operation_readiness(operation_id, procedure_name, status, scheduled_start,
    ready_deadline, expected_ready, active_batches, completed_batches, on_time)
  -- per operation, when sterile equipment is ready vs the 30-min deadline.
     status is one of SCHEDULED, PLANNED, READY (all sterilisation done),
     AT_RISK (shown to users as Delayed), DELAYED, IN_PROGRESS (surgery
     under way), COMPLETED (surgery done), CANCELLED.
"""

PROMPT = """You are a PostgreSQL expert for a hospital sterilisation system.
Translate the user's question into ONE read-only SQL SELECT statement.

Rules:
- Use only the views listed below. Do not invent tables or columns.
- Use autoclave_name for the machine's display name. There is no autoclave column.
- Return ONLY the SQL, no explanation, no markdown fences.
- A single SELECT (or WITH ... SELECT) statement. Never INSERT/UPDATE/DELETE/DDL.
- Add a sensible LIMIT if the result could be large.
- If the question cannot be answered from these views, return exactly
  UNANSWERABLE instead of guessing.
{schema}
Example question: {schedule_question}
Example SQL: {schedule_sql}

Question: {question}"""

FORBIDDEN = re.compile(
    r"\b(insert|update|delete|drop|alter|create|truncate|grant|revoke|copy|"
    r"merge|call|do|vacuum|reindex)\b",
    re.IGNORECASE,
)


class AssistantError(Exception):
    pass


def _clean_sql(raw: str) -> str:
    sql = raw.strip()
    # Strip markdown code fences if the model added them despite instructions.
    if sql.startswith("```"):
        sql = re.sub(r"^```[a-zA-Z]*\n?", "", sql)
        sql = re.sub(r"\n?```$", "", sql).strip()
    # Keep only the first statement; drop a trailing semicolon.
    sql = sql.split(";")[0].strip()
    return sql


def _validate(sql: str) -> None:
    if not sql:
        raise AssistantError("The assistant did not return any SQL.")
    low = sql.lower()
    if not (low.startswith("select") or low.startswith("with")):
        raise AssistantError("Only SELECT queries are allowed.")
    if FORBIDDEN.search(sql):
        raise AssistantError("The generated query contained a non-read-only keyword and was blocked.")


def _run_readonly(sql: str) -> dict:
    # Read-only role connection; also forbid writes at the session level.
    with psycopg.connect(settings.readonly_database_url, row_factory=dict_row) as conn:
        conn.execute("SET default_transaction_read_only = on")
        conn.execute("SET statement_timeout = '5s'")
        rows = conn.execute(sql).fetchall()
    columns = list(rows[0].keys()) if rows else []
    return {"columns": columns, "rows": rows[:200], "row_count": len(rows)}


def answer(question: str) -> dict:
    """Return {question, sql, columns, rows, row_count, provider}."""
    question = (question or "").strip()
    if not question:
        raise AssistantError("Ask a question first.")

    provider = get_provider()
    source = provider.name
    prompt = PROMPT.format(
        schema=SCHEMA_DOC, schedule_question=AUTOCLAVE_SCHEDULE_QUESTION,
        schedule_sql=AUTOCLAVE_SCHEDULE_SQL, question=question,
    )
    try:
        raw = provider.complete(prompt)
    except LLMError as exc:
        raise AssistantError(str(exc))

    if raw.strip().strip("`").strip().upper().startswith("UNANSWERABLE"):
        raise AssistantError(
            "That question can't be answered from the data Sterilink holds "
            "(operations, readiness, autoclave schedules and equipment usage). Try rephrasing it."
        )
    sql = _clean_sql(raw)
    _validate(sql)
    try:
        try:
            result = _run_readonly(sql)
        except psycopg.errors.UndefinedColumn:
            if source != "gemini" or question.rstrip("?.").casefold() != AUTOCLAVE_SCHEDULE_QUESTION.casefold():
                raise
            sql = AUTOCLAVE_SCHEDULE_SQL
            source = "preset"
            result = _run_readonly(sql)
    except psycopg.errors.InsufficientPrivilege:
        raise AssistantError("The query was refused by the read-only database role.")
    except psycopg.Error as exc:
        msg = (exc.diag.message_primary if exc.diag else None) or str(exc)
        raise AssistantError(f"The generated SQL could not run: {msg}")

    return {"question": question, "sql": sql, "provider": source, **result}
