"""Tests of scripts/check_migrations_sql.py: statements that cannot run inside one transaction are refused."""

from __future__ import annotations

from pathlib import Path

import check_migrations_sql as check
import pytest
from conftest import REPO

FORBIDDEN = [
    "CREATE INDEX CONCURRENTLY idx ON t (a);",
    "DROP INDEX CONCURRENTLY idx;",
    "VACUUM t;",
    "vacuum full t;",
    "CREATE DATABASE other;",
    "DROP DATABASE other;",
    "ALTER SYSTEM SET work_mem = '8MB';",
    "CREATE TABLESPACE fast LOCATION '/tmp/x';",
    "BEGIN;",
    "COMMIT;",
    "ROLLBACK;",
    "SAVEPOINT s1;",
    "START TRANSACTION;",
    "ABORT;",
    "PREPARE TRANSACTION 'x';",
    "DROP TABLESPACE fast;",
    "CREATE SUBSCRIPTION s CONNECTION 'c' PUBLICATION p;",
    "DROP SUBSCRIPTION s;",
    "CLUSTER t;",
    "REINDEX DATABASE d;",
    "REINDEX SYSTEM d;",
]

TWO_WORD = [
    ("ALTER", "SYSTEM", "SET x = 1;"),
    ("CREATE", "DATABASE", "d;"),
    ("DROP", "DATABASE", "d;"),
    ("CREATE", "TABLESPACE", "t LOCATION 'p';"),
    ("DROP", "TABLESPACE", "t;"),
    ("CREATE", "SUBSCRIPTION", "s;"),
    ("DROP", "SUBSCRIPTION", "s;"),
    ("REINDEX", "DATABASE", "d;"),
    ("REINDEX", "SYSTEM", "d;"),
    ("START", "TRANSACTION", ";"),
    ("PREPARE", "TRANSACTION", "'x';"),
]


def scan(text: str) -> list[check.Finding]:
    return check.scan_text("0001_x.sql", text)


@pytest.mark.parametrize("statement", FORBIDDEN)
def test_each_forbidden_statement_fails_with_its_line(statement: str) -> None:
    findings = scan(f"CREATE TABLE a (id int);\n\n{statement}\n")
    assert len(findings) == 1
    assert findings[0].file == "0001_x.sql" and findings[0].line == 3


@pytest.mark.parametrize("statement", FORBIDDEN)
def test_the_same_words_in_comments_and_strings_pass(statement: str) -> None:
    quoted = statement.replace("'", "''")
    text = (
        f"-- {statement}\n"
        f"/* {statement}\n   {statement} */\n"
        f"SELECT '{quoted}';\n"
        f'SELECT "{statement.split()[0]}";\n'
        f"SELECT $tag$ {statement} $tag$;\n"
    )
    assert scan(text) == []


@pytest.mark.parametrize(("first", "second", "rest"), TWO_WORD)
@pytest.mark.parametrize("separator", ["\n", " /* c */ ", " -- c\n"])
def test_a_statement_split_across_lines_or_by_a_comment_is_found(
    first: str, second: str, rest: str, separator: str
) -> None:
    findings = scan(f"SELECT 1;\n{first}{separator}{second} {rest}\n")
    assert len(findings) == 1
    assert findings[0].line == 2
    assert findings[0].statement == f"{first} {second}"


def test_a_bare_end_fails() -> None:
    findings = scan("END;\n")
    assert [(f.line, f.statement) for f in findings] == [(1, "END")]


@pytest.mark.parametrize(
    "statement",
    [
        "END TRANSACTION;",
        "END WORK;",
        "END AND CHAIN;",
        "END AND NO CHAIN;",
        "END WORK AND NO CHAIN;",
        "end transaction and chain;",
        "END\nTRANSACTION\nAND\nNO CHAIN;",
        "END TRANSACTION",
    ],
)
def test_end_synonyms_of_commit_fail(statement: str) -> None:
    findings = scan(f"SELECT 1;\n{statement}\n")
    assert [(f.line, f.statement) for f in findings] == [(2, "END")]


def test_begin_and_end_around_statements_report_both() -> None:
    findings = scan("BEGIN;\nSELECT 1;\nEND;\n")
    assert [(f.line, f.statement) for f in findings] == [(1, "BEGIN"), (3, "END")]


def test_case_end_passes() -> None:
    assert scan("SELECT CASE WHEN a THEN 1 END FROM t;\nSELECT CASE WHEN a THEN 1\nEND FROM t;\n") == []


def test_alter_type_add_value_is_allowed() -> None:
    assert scan("ALTER TYPE mood ADD VALUE 'ok';\n") == []


def test_a_dollar_sign_inside_an_identifier_does_not_open_a_dollar_quote() -> None:
    findings = scan("SELECT a$b$ FROM t;\nCOMMIT;\nSELECT 1 AS c$b$;\n")
    assert [f.line for f in findings] == [2]


def test_a_dollar_quoted_function_body_may_use_begin_and_end() -> None:
    text = "DO $$\nBEGIN\n    PERFORM 1;\nEND\n$$;\n"
    assert scan(text) == []


def test_words_inside_identifiers_pass() -> None:
    assert scan("CREATE TABLE begin_log (commit_id int, vacuum_count int);\n") == []


def test_a_forbidden_word_after_a_comment_on_the_same_line_is_found() -> None:
    findings = scan("/* note */ COMMIT; -- done\n")
    assert [f.line for f in findings] == [1]


def test_line_numbers_count_through_multi_line_comments_and_strings() -> None:
    findings = scan("/* a\nb\nc */\nSELECT 'x\ny';\nSAVEPOINT s;\n")
    assert [f.line for f in findings] == [6]


def test_main_fails_naming_file_and_line(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "0001_bad.sql").write_text("SELECT 1;\nVACUUM;\n", encoding="utf-8")
    assert check.main([str(tmp_path)]) == 1
    assert "0001_bad.sql:2" in capsys.readouterr().err


def test_main_fails_when_there_are_no_migrations(tmp_path: Path) -> None:
    assert check.main([str(tmp_path)]) == 1


def test_the_current_migrations_pass(capsys: pytest.CaptureFixture[str]) -> None:
    assert check.main([str(REPO / "src" / "backend" / "migrations")]) == 0
    assert "migration files checked" in capsys.readouterr().out


def test_main_fails_when_the_folder_does_not_exist(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert check.main([str(tmp_path / "missing")]) == 1
    assert "No migration found" in capsys.readouterr().err
