"""SQL validation and autoclave schedule tests."""
from types import SimpleNamespace

import pytest

from app.config import settings
from app.services import assistant
from app.services.assistant import AssistantError, _clean_sql, _validate
from conftest import ROOT


def test_strips_markdown_fences_and_semicolon():
    assert _clean_sql("```sql\nSELECT 1;\n```") == "SELECT 1"


def test_keeps_only_first_statement():
    assert _clean_sql("SELECT 1; DROP TABLE users") == "SELECT 1"


def test_select_is_allowed():
    _validate("SELECT * FROM v_equipment_usage")
    _validate("WITH x AS (SELECT 1) SELECT * FROM x")


@pytest.mark.parametrize("sql", [
    "DELETE FROM scheduled_operations",
    "UPDATE users SET role = 'ADMIN'",
    "DROP TABLE autoclaves",
    "INSERT INTO procedures VALUES (1)",
    "TRUNCATE notifications",
])
def test_writes_are_rejected(sql):
    with pytest.raises(AssistantError):
        _validate(sql)


def test_select_with_forbidden_keyword_is_rejected():
    # Even disguised as a SELECT, a data-modifying keyword is blocked.
    with pytest.raises(AssistantError):
        _validate("SELECT 1; DELETE FROM users")


def test_empty_is_rejected():
    with pytest.raises(AssistantError):
        _validate("")


@pytest.mark.parametrize(("generated_sql", "expected_provider"), [
    (assistant.AUTOCLAVE_SCHEDULE_SQL, "gemini"),
    ("SELECT autoclave FROM v_autoclave_schedule", "preset"),
])
def test_autoclave_schedule_uses_real_view_columns(
    ids, conn, test_database, monkeypatch, generated_sql, expected_provider,
):
    conn.execute((ROOT / "database" / "views.sql").read_text(encoding="utf-8"))
    conn.commit()
    monkeypatch.setattr(settings, "readonly_database_url", test_database)

    def generate_sql(prompt):
        assert f"Example SQL: {assistant.AUTOCLAVE_SCHEDULE_SQL}" in prompt
        return generated_sql

    monkeypatch.setattr(assistant, "get_provider", lambda: SimpleNamespace(name="gemini", complete=generate_sql))
    result = assistant.answer("Show the autoclave schedule")
    assert result["provider"] == expected_provider
    assert result["sql"] == assistant.AUTOCLAVE_SCHEDULE_SQL
    assert result["row_count"] == 4
    assert result["columns"] == [
        "autoclave_name", "autoclave_status", "procedure_name", "start_time", "expected_end", "batch_status",
    ]
