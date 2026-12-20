"""A program that is not the server must never delete analyses.

Opening ``SqliteAnalysisRepository`` purges expired analyses using the retention it is given.
``python -m src.auth`` used to open it with the class default (30 days) for every command, even
``list``, so running it beside a server configured for 90 days deleted analyses the server still
served. These tests pin the fix at three levels: the repository option, the real command, and a
guard that any new entry point must decide deliberately.
"""

import ast
import io
import sqlite3
import sys
import time
from pathlib import Path

import pytest

from src.auth import __main__ as auth_cli
from src.config import Settings
from src.service import analyze_upload
from src.storage.sqlite_repository import SqliteAnalysisRepository
from src.store import create_store

DAY = 86400
SRC = Path(__file__).resolve().parent.parent / "src"
PASSWORD = "violet-harbor-kettle-4719"
LOG = b"[    1.000000] Bluetooth: hci0: command 0x0c03 tx timeout\n"


def seed(path, age_days, server_ttl_days=90):
    """The server (retention 90 days) saved one analysis ``age_days`` ago."""
    now = time.time()
    server = SqliteAnalysisRepository(
        path, max_items=1000, ttl_seconds=server_ttl_days * DAY, clock=lambda: now - age_days * DAY
    )
    server.save(analyze_upload(LOG, "x.log", settings=Settings(), analysis_id="a" * 32, redact=True))


def analysis_rows(path):
    conn = sqlite3.connect(path)
    try:
        return conn.execute("SELECT analysis_id, owner_id FROM analyses").fetchall()
    finally:
        conn.close()


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    """Run as an operator would from a plain shell: none of the service's settings are present."""
    for name in list(__import__("os").environ):
        if name.startswith("BTLA_"):
            monkeypatch.delenv(name, raising=False)


# --- the repository option -----------------------------------------------------------------

def test_opening_with_a_shorter_retention_purges_by_default_which_is_the_servers_job(tmp_path):
    path = tmp_path / "a.db"
    seed(path, age_days=60)

    SqliteAnalysisRepository(path, ttl_seconds=30 * DAY)  # a server with a 30-day retention

    assert analysis_rows(path) == []


def test_opening_without_purging_deletes_nothing_whatever_the_retention(tmp_path):
    path = tmp_path / "a.db"
    seed(path, age_days=60)

    SqliteAnalysisRepository(path, ttl_seconds=1, purge_on_open=False)  # even a one-second retention

    assert len(analysis_rows(path)) == 1


def test_opening_without_purging_still_creates_and_upgrades_the_schema(tmp_path):
    from src.storage.sqlite_migrations import LATEST_VERSION

    path = tmp_path / "fresh.db"

    SqliteAnalysisRepository(path, purge_on_open=False)

    conn = sqlite3.connect(path)
    assert conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == LATEST_VERSION
    conn.close()


def test_the_servers_own_store_still_purges_with_its_configured_retention(tmp_path):
    path = tmp_path / "a.db"
    seed(path, age_days=60)

    create_store(Settings(db_path=str(path), store_ttl_seconds=30 * DAY, store_max_items=1000))

    assert analysis_rows(path) == []


# --- the real command ----------------------------------------------------------------------

@pytest.mark.parametrize("retention_in_the_environment", [None, "3600", "86400"])
def test_no_auth_command_deletes_an_analysis_the_server_still_serves(
    tmp_path, monkeypatch, capsys, retention_in_the_environment
):
    path = tmp_path / "a.db"
    seed(path, age_days=60)  # the server keeps it for 90 days; the commands' default is 30
    if retention_in_the_environment:
        monkeypatch.setenv("BTLA_STORE_TTL_SECONDS", retention_in_the_environment)
    steps = [
        ["create-admin", "admin@example.test"],
        ["create-user", "user@example.test"],
        ["list"],
        ["set-password", "user@example.test"],
        ["adopt-old-analyses", "user@example.test"],
        ["list"],
    ]

    for step in steps:
        monkeypatch.setattr(sys, "stdin", io.StringIO(PASSWORD + "\n"))
        assert auth_cli.main(["--db", str(path), "--password-stdin", *step]) == 0, step
        assert len(analysis_rows(path)) == 1, f"{step} deleted the analysis"

    owner = analysis_rows(path)[0][1]
    assert owner is not None  # adoption does not depend on the analysis's age
    capsys.readouterr()


def test_a_failing_command_deletes_nothing_either(tmp_path, monkeypatch, capsys):
    path = tmp_path / "a.db"
    seed(path, age_days=60)
    monkeypatch.setattr(sys, "stdin", io.StringIO("short\n"))

    assert auth_cli.main(["--db", str(path), "--password-stdin", "create-admin", "a@example.test"]) != 0

    assert len(analysis_rows(path)) == 1
    capsys.readouterr()


# --- a guard for entry points that do not exist yet ----------------------------------------

def test_only_the_servers_store_factory_opens_the_database_with_purging():
    """Any program that opens the database must either be the server's factory or opt out."""
    violations = []
    for file in sorted(SRC.rglob("*.py")):
        relative = file.relative_to(SRC.parent).as_posix()
        for node in ast.walk(ast.parse(file.read_text(), filename=relative)):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "id", getattr(node.func, "attr", None))
            if name != "SqliteAnalysisRepository":
                continue
            keywords = {k.arg: k.value for k in node.keywords}
            opted_out = (
                isinstance(keywords.get("purge_on_open"), ast.Constant)
                and keywords["purge_on_open"].value is False
            )
            if not (relative == "src/store.py" or opted_out):
                violations.append(f"{relative}:{node.lineno}")

    assert not violations, (
        "these open the database with purging on; only the server's factory (src/store.py) may. "
        "A maintenance program must pass purge_on_open=False: " + ", ".join(violations)
    )
