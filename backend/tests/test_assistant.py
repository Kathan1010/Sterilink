"""Safety unit tests for the assistant's SQL guard (no database needed)."""
import pytest

from app.services.assistant import AssistantError, _clean_sql, _validate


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
