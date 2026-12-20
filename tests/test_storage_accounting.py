"""Tests for storage accounting: stored_bytes, migration 3, the report and recount."""

import hashlib
import json
import os
import sqlite3
from pathlib import Path

import pytest

from src.config import ConfigError, Settings, maintenance_database, parse_byte_size, DEFAULT_DB_PATH
from src.service import AnalysisRecord, analyze_upload
from src.storage import __main__ as storage_cli
from src.storage import sqlite_accounting
from src.storage import sqlite_migrations as mig
from src.storage.accounting import (
    ANALYSIS_OVERHEAD_BYTES,
    FINDING_OVERHEAD_BYTES,
    stored_bytes,
    text_bytes,
)
from src.storage.base import FindingRow, StorageError, facts_from_record
from src.storage.sqlite_accounting import (
    EXPECTED_BYTES_ARGS,
    _EXPECTED_BYTES_SQL,
    _owner_stats,
    collect_report,
    open_maintenance_connection,
)
from src.storage.sqlite_repository import SqliteAnalysisRepository

SAMPLES = Path(__file__).resolve().parent.parent / "sample_logs"
NOW = 1_800_000_000.0


def _id(n):
    return f"{n:032x}"


def hand_record(n, findings=3, pad=0, text="plain", seen=True, report=None):
    """A record built by hand, so sizes are known exactly (the engine's are tested below)."""
    items = [
        {
            "rule": f"rule_{j}", "title": f"Title {text} {j}", "category": "firmware",
            "severity": "ERROR", "count": 2, "advice": f"Advice {text}",
            "first_seen": {"timestamp": "2026-01-01T00:00:00Z", "message": "m"} if seen else None,
            "last_seen": {"timestamp": "2026-01-01T00:00:09Z", "message": "m"} if seen else None,
        }
        for j in range(findings)
    ]
    result = {
        "schema_version": "1.0", "source": f"{text}.log", "redacted": True, "total_entries": 10,
        "severity_counts": {"ERROR": 1, "WARNING": 0, "INFO": 9},
        "time_span": {"first": None, "last": None}, "upload": {"size_bytes": 100},
        "findings": items, "pad": "p" * pad,
    }
    return AnalysisRecord(
        analysis_id=_id(n), created_at="2026-12-20T00:00:00Z", result=result,
        report_markdown=report if report is not None else f"# {text}\n" + "x" * pad,
        report_filename="bluetooth-report-abcd1234.md",
    )


def engine_record(n, sample="dmesg_sample.log"):
    return analyze_upload(
        (SAMPLES / sample).read_bytes(), sample, settings=Settings(), analysis_id=_id(n), redact=True
    )


def varied_records():
    """Records chosen to break a byte count: multi-byte text, missing timestamps, no findings."""
    return [
        hand_record(1, findings=0),
        hand_record(2, findings=40, text="many"),
        hand_record(3, findings=3, text="caf\u00e9 \u65e5\u672c\u8a9e \U0001F600", report="# r\u00e9sum\u00e9 \U0001F600"),
        hand_record(4, findings=5, seen=False),
        hand_record(5, findings=2, pad=70_000),
        engine_record(6, "dmesg_sample.log"),
        engine_record(7, "journal_json_sample.log"),
    ]


def rows(path, sql, args=()):
    conn = sqlite3.connect(path)
    try:
        return conn.execute(sql, args).fetchall()
    finally:
        conn.close()


def sql_twin(path):
    """stored_bytes recomputed by the SQL twin, per analysis_id."""
    return dict(rows(
        path, "SELECT analysis_id, " + _EXPECTED_BYTES_SQL + " FROM analyses", EXPECTED_BYTES_ARGS
    ))


def python_value(record):
    facts = facts_from_record(record)
    return stored_bytes(
        json.dumps(record.result), record.report_markdown, record.report_filename, facts.source,
        facts.findings,
    )


@pytest.fixture()
def db_path(tmp_path):
    return tmp_path / "data" / "analyses.db"


@pytest.fixture()
def repo(db_path):
    return SqliteAnalysisRepository(db_path, max_items=1000, ttl_seconds=10 ** 9, clock=lambda: NOW)


def downgrade_to_v2(path):
    """Turn a current database into a faithful schema-version-2 one (same rows, no column)."""
    conn = sqlite3.connect(path)
    conn.execute("ALTER TABLE analyses DROP COLUMN stored_bytes")
    conn.execute("DELETE FROM schema_migrations WHERE version = 3")
    conn.commit()
    conn.close()


def dump_without_stored_bytes(path):
    conn = sqlite3.connect(path)
    try:
        columns = [r[1] for r in conn.execute("PRAGMA table_info(analyses)") if r[1] != "stored_bytes"]
        analyses = conn.execute(
            f"SELECT {', '.join(columns)} FROM analyses ORDER BY analysis_id"
        ).fetchall()
        findings = conn.execute("SELECT * FROM findings ORDER BY analysis_id, position").fetchall()
        users = conn.execute("SELECT * FROM users ORDER BY user_id").fetchall()
        return analyses, findings, users
    finally:
        conn.close()


def add_user(path, user_id):
    conn = sqlite3.connect(path)
    conn.execute(
        "INSERT INTO users (user_id, email, password_hash, role, created_at, password_changed_at) "
        "VALUES (?, ?, 'x', 'user', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
        (user_id, f"{user_id}@example.test"),
    )
    conn.commit()
    conn.close()


# --- the number itself ---------------------------------------------------------

def test_a_known_record_counts_exactly_what_the_documentation_says():
    # Worked by hand, independent of the implementation: 2048 allowance + "{}" (2) + report "\u00e9"
    # (2 bytes in UTF-8, not 1 character) + file name "r.md" (4) + empty source (0); no findings.
    value = stored_bytes("{}", "\u00e9", "r.md", "", [])

    assert value == ANALYSIS_OVERHEAD_BYTES + 2 + 2 + 4 + 0 == 2056


def test_each_finding_adds_its_allowance_and_its_text():
    finding = FindingRow(0, "ab", "\u00e9", "c", "ERROR", 1, "adv", None, "2026-01-01T00:00:00Z")

    one = stored_bytes("{}", "", "", "", [finding])

    # rule 2 + title 2 (\u00e9) + category 1 + severity 5 + advice 3 + first_seen None 0 + last_seen 20
    assert one == ANALYSIS_OVERHEAD_BYTES + 2 + FINDING_OVERHEAD_BYTES + (2 + 2 + 1 + 5 + 3 + 0 + 20)


def test_text_bytes_counts_bytes_not_characters():
    assert text_bytes("abc") == 3
    assert text_bytes("\u00e9") == 2
    assert text_bytes("\u65e5") == 3
    assert text_bytes("\U0001F600") == 4
    assert text_bytes("") == 0
    assert text_bytes(None) == 0


def test_the_upload_size_is_not_what_is_counted(repo):
    record = hand_record(1, findings=0, pad=10_000)
    record.result["upload"]["size_bytes"] = 5  # a tiny upload with a big stored result

    repo.save(record)

    stored = rows(repo.path, "SELECT size_bytes, stored_bytes FROM analyses")[0]
    assert stored[0] == 5
    assert stored[1] > 20_000  # result + report, not the upload


@pytest.mark.parametrize("index", range(7))
def test_save_python_and_sql_agree_for_every_kind_of_record(repo, index):
    record = varied_records()[index]

    repo.save(record)

    recorded = rows(repo.path, "SELECT stored_bytes FROM analyses")[0][0]
    assert recorded == python_value(record)
    assert sql_twin(repo.path)[record.analysis_id] == recorded
    assert recorded >= ANALYSIS_OVERHEAD_BYTES


def test_replacing_and_deleting_keep_the_column_in_step(repo):
    repo.save(hand_record(1, pad=100))
    small = rows(repo.path, "SELECT stored_bytes FROM analyses")[0][0]

    repo.save(hand_record(1, pad=5000))  # same ID, larger

    big = rows(repo.path, "SELECT stored_bytes FROM analyses")[0][0]
    assert big > small + 9000
    assert repo.delete(_id(1))
    assert rows(repo.path, "SELECT COUNT(*) FROM analyses") == [(0,)]


def test_a_value_that_cannot_be_stored_is_still_a_storage_error_and_stores_nothing(repo):
    bad = hand_record(1, report="lone surrogate \ud800")

    with pytest.raises(StorageError):
        repo.save(bad)

    assert rows(repo.path, "SELECT COUNT(*) FROM analyses") == [(0,)]


def test_stored_bytes_is_a_fair_estimate_of_the_real_pages_used(db_path):
    """The allowance is only worth documenting if it is close to what SQLite really uses."""
    repo = SqliteAnalysisRepository(db_path, max_items=10000, ttl_seconds=10 ** 9, clock=lambda: NOW)

    def pages_in_use():
        conn = sqlite3.connect(db_path)
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        size, count, free = (conn.execute(f"PRAGMA {p}").fetchone()[0]
                             for p in ("page_size", "page_count", "freelist_count"))
        conn.close()
        return (count - free) * size

    # (what is saved, how many, id range start, lowest and highest pages-used / counted ratio)
    cases = (
        ("engine records", lambda i: engine_record(i, "journal_sample.log"), 60, 1000, 0.7, 1.25),
        ("large records", lambda i: hand_record(i, findings=5, pad=300_000), 8, 2000, 0.95, 1.05),
    )
    for name, make, count, first, low, high in cases:
        before = pages_in_use()
        for i in range(first, first + count):
            repo.save(make(i))
        grown = pages_in_use() - before
        counted = rows(
            db_path, "SELECT SUM(stored_bytes) FROM analyses WHERE analysis_id >= ? AND analysis_id < ?",
            (_id(first), _id(first + count)),
        )[0][0]
        assert low <= grown / counted <= high, f"{name}: pages grew {grown}, counted {counted}"


# --- migration 3 -----------------------------------------------------------------

def make_v2_database(db_path):
    repo = SqliteAnalysisRepository(db_path, max_items=1000, ttl_seconds=10 ** 9, clock=lambda: NOW)
    add_user(db_path, "user-a")
    for i, record in enumerate(varied_records()):
        repo.save(record, owner_id="user-a" if i % 2 == 0 else None)
    expected = {r.analysis_id: python_value(r) for r in varied_records()}
    downgrade_to_v2(db_path)
    return expected


def test_the_migration_fills_in_every_existing_row_exactly_and_changes_nothing_else(db_path):
    expected = make_v2_database(db_path)
    assert "stored_bytes" not in {r[1] for r in rows(db_path, "PRAGMA table_info(analyses)")}
    before = dump_without_stored_bytes(db_path)

    SqliteAnalysisRepository(db_path, max_items=1000, ttl_seconds=10 ** 9, clock=lambda: NOW)

    assert dict(rows(db_path, "SELECT analysis_id, stored_bytes FROM analyses")) == expected
    assert dump_without_stored_bytes(db_path) == before  # no row, finding or account changed
    assert [r[0] for r in rows(db_path, "SELECT version FROM schema_migrations ORDER BY version")] == [1, 2, 3]


def test_the_frozen_migration_sql_equals_the_current_python_definition(repo):
    for record in varied_records():
        repo.save(record)
    expected = dict(rows(repo.path, "SELECT analysis_id, stored_bytes FROM analyses"))
    conn = sqlite3.connect(repo.path)
    conn.execute("UPDATE analyses SET stored_bytes = 0")
    conn.execute(mig.MIGRATIONS[2].statements[1])  # the migration's own UPDATE, as released
    conn.commit()
    conn.close()

    assert dict(rows(repo.path, "SELECT analysis_id, stored_bytes FROM analyses")) == expected


def test_migrated_history_is_still_served(db_path):
    make_v2_database(db_path)

    repo = SqliteAnalysisRepository(db_path, max_items=1000, ttl_seconds=10 ** 9, clock=lambda: NOW)

    assert repo.get(_id(6)) is not None
    assert repo.list(50, 0).total == len(varied_records())
    assert len(repo.list(50, 0, owner_id="user-a").items) == 4  # records 1, 3, 5, 7


def test_a_failing_backfill_leaves_the_database_at_version_2_with_its_data(db_path, monkeypatch):
    make_v2_database(db_path)
    before = dump_without_stored_bytes(db_path)
    broken = mig.Migration(3, "broken", (mig.MIGRATIONS[2].statements[0], "UPDATE nope SET x = 1"))
    monkeypatch.setattr(mig, "MIGRATIONS", mig.MIGRATIONS[:2] + (broken,))
    monkeypatch.setattr(mig, "LATEST_VERSION", 3)

    with pytest.raises(StorageError):
        SqliteAnalysisRepository(db_path)

    assert "stored_bytes" not in {r[1] for r in rows(db_path, "PRAGMA table_info(analyses)")}
    assert [r[0] for r in rows(db_path, "SELECT version FROM schema_migrations ORDER BY version")] == [1, 2]
    assert dump_without_stored_bytes(db_path) == before


def test_opening_an_up_to_date_database_does_not_rewrite_rows(repo, db_path):
    repo.save(hand_record(1))
    before = rows(db_path, "SELECT analysis_id, stored_bytes, saved_at_ms FROM analyses")

    SqliteAnalysisRepository(db_path, max_items=1000, ttl_seconds=10 ** 9, clock=lambda: NOW + 5)

    assert rows(db_path, "SELECT analysis_id, stored_bytes, saved_at_ms FROM analyses") == before


# --- the report --------------------------------------------------------------------

def test_the_report_describes_a_current_database(repo):
    add_user(repo.path, "user-a")
    for i in range(4):
        repo.save(hand_record(i + 1, pad=1000 * (i + 1)), owner_id="user-a")
    repo.save(hand_record(9), owner_id=None)

    report = collect_report(repo.path, ttl_seconds=10 ** 9, now=NOW)

    assert report.schema_version == report.latest_schema_version == 3
    assert report.analyses == 5
    assert report.findings == 15
    assert report.expected_bytes == report.recorded_bytes
    assert report.rows_out_of_date == 0
    assert report.owner_stats.owners == 1
    assert report.ownerless_analyses == 1
    assert report.pages_in_use_bytes + report.free_pages_bytes == report.pages_total_bytes
    assert report.file_bytes == os.stat(repo.path).st_size  # the file on disk, not SQLite's page count
    assert report.expected_bytes == sum(python_value(hand_record(i + 1, pad=1000 * (i + 1)))
                                        for i in range(4)) + python_value(hand_record(9))


def test_the_report_works_on_a_database_from_before_the_accounting_and_does_not_change_it(db_path):
    expected = make_v2_database(db_path)
    digest = hashlib.sha256(db_path.read_bytes()).hexdigest()

    report = collect_report(db_path, ttl_seconds=10 ** 9, now=NOW)

    assert report.schema_version == 2 and report.recorded_bytes is None
    assert report.rows_out_of_date is None
    assert report.expected_bytes == sum(expected.values())
    assert hashlib.sha256(db_path.read_bytes()).hexdigest() == digest
    assert "stored_bytes" not in {r[1] for r in rows(db_path, "PRAGMA table_info(analyses)")}


def test_the_report_counts_expired_rows_without_purging_them(repo):
    repo.save(hand_record(1))
    repo.save(hand_record(2))

    report = collect_report(repo.path, ttl_seconds=100, now=NOW + 1000)

    assert report.expired_not_yet_purged == 2
    assert rows(repo.path, "SELECT COUNT(*) FROM analyses") == [(2,)]


def test_the_report_refuses_a_missing_file_and_does_not_create_it(tmp_path):
    target = tmp_path / "nothing.db"

    with pytest.raises(StorageError, match="no database file"):
        collect_report(target, ttl_seconds=60)

    assert not target.exists()


def test_the_report_refuses_a_file_that_is_not_one_of_ours(tmp_path):
    other = tmp_path / "other.db"
    conn = sqlite3.connect(other)
    conn.execute("CREATE TABLE unrelated (a INTEGER)")
    conn.commit()
    conn.close()

    with pytest.raises(StorageError, match="not a database made by this program"):
        collect_report(other, ttl_seconds=60)
    junk = tmp_path / "junk.db"
    junk.write_bytes(b"this is not sqlite" * 100)
    with pytest.raises(StorageError):
        collect_report(junk, ttl_seconds=60)


def test_owner_statistics_use_nearest_rank_percentiles():
    stats = _owner_stats(list(range(1, 101)), quota=95)

    assert (stats.owners, stats.max_bytes, stats.median_bytes) == (100, 100, 50)
    assert (stats.p90_bytes, stats.p99_bytes, stats.over_quota) == (90, 99, 5)
    empty = _owner_stats([], quota=1)
    assert (empty.owners, empty.max_bytes, empty.median_bytes, empty.over_quota) == (0, 0, 0, 0)
    assert _owner_stats([7], None).over_quota is None


def test_the_report_asks_how_many_accounts_a_quota_would_hit(repo):
    for user, count, first in (("user-a", 1, 100), ("user-b", 6, 200)):
        add_user(repo.path, user)
        for i in range(count):
            repo.save(hand_record(first + i, pad=20_000), owner_id=user)

    low = collect_report(repo.path, 10 ** 9, quota=100_000, now=NOW)
    high = collect_report(repo.path, 10 ** 9, quota=10 ** 9, now=NOW)

    assert low.owner_stats.over_quota == 1  # only user-b is above 100 kB
    assert high.owner_stats.over_quota == 0


# --- recount -----------------------------------------------------------------------

def test_recount_repairs_only_the_rows_that_are_wrong_and_nothing_else(repo, capsys):
    for record in varied_records():
        repo.save(record)
    right = dict(rows(repo.path, "SELECT analysis_id, stored_bytes FROM analyses"))
    before = dump_without_stored_bytes(repo.path)
    conn = sqlite3.connect(repo.path)
    conn.execute("UPDATE analyses SET stored_bytes = 0 WHERE analysis_id = ?", (_id(1),))
    conn.execute("UPDATE analyses SET stored_bytes = stored_bytes + 1 WHERE analysis_id = ?", (_id(2),))
    conn.commit()
    conn.close()
    assert collect_report(repo.path, 10 ** 9, now=NOW).rows_out_of_date == 2

    assert storage_cli.main(["--db", str(repo.path), "recount"]) == 0

    assert "2 row(s) updated." in capsys.readouterr().out
    assert dict(rows(repo.path, "SELECT analysis_id, stored_bytes FROM analyses")) == right
    assert dump_without_stored_bytes(repo.path) == before
    assert storage_cli.main(["--db", str(repo.path), "recount"]) == 0
    assert "Nothing to update" in capsys.readouterr().out


def test_recount_refuses_a_database_that_has_not_been_upgraded_and_leaves_it_alone(db_path, capsys):
    make_v2_database(db_path)
    digest = hashlib.sha256(db_path.read_bytes()).hexdigest()

    assert storage_cli.main(["--db", str(db_path), "recount"]) == 2

    assert "schema version 2" in capsys.readouterr().err
    assert hashlib.sha256(db_path.read_bytes()).hexdigest() == digest


def test_neither_command_deletes_expired_analyses(repo, capsys):
    repo.save(hand_record(1))
    conn = sqlite3.connect(repo.path)
    conn.execute("UPDATE analyses SET saved_at_ms = 1")  # long expired
    conn.commit()
    conn.close()

    assert storage_cli.main(["--db", str(repo.path), "report"]) == 0
    assert storage_cli.main(["--db", str(repo.path), "recount"]) == 0

    assert rows(repo.path, "SELECT COUNT(*) FROM analyses") == [(1,)]
    capsys.readouterr()


# --- the command line --------------------------------------------------------------

def test_report_text_and_json(repo, capsys, monkeypatch):
    monkeypatch.delenv("BTLA_STORE_DIR", raising=False)
    add_user(repo.path, "user-a")
    repo.save(hand_record(1, pad=5000), owner_id="user-a")

    assert storage_cli.main(["--db", str(repo.path), "report", "--quota", "1KiB"]) == 0
    text = capsys.readouterr().out
    assert "logical data" in text and "pages in use" in text and "database file" in text
    assert "accounts above" in text and "every row matches" in text
    assert "@" not in text and "user-a" not in text  # no emails, no account IDs

    assert storage_cli.main(["--db", str(repo.path), "report", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["analyses"] == 1 and data["schema_version"] == 3
    assert data["owner_stats"]["owners"] == 1
    assert "user-a" not in json.dumps(data)


def test_report_with_a_bad_quota_or_a_missing_database_fails_cleanly(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("BTLA_STORE_DIR", raising=False)
    missing = tmp_path / "missing.db"

    assert storage_cli.main(["--db", str(missing), "report"]) == 2
    assert "no database file" in capsys.readouterr().err
    assert not missing.exists()
    SqliteAnalysisRepository(tmp_path / "x.db")
    assert storage_cli.main(["--db", str(tmp_path / "x.db"), "report", "--quota", "5MB"]) == 2
    assert "decimal units" in capsys.readouterr().err


def test_without_a_database_the_commands_say_so(monkeypatch, capsys):
    monkeypatch.setenv("BTLA_STORE_DIR", "/tmp/somewhere")
    monkeypatch.delenv("BTLA_DB_PATH", raising=False)

    assert storage_cli.main(["report"]) == 2

    assert "pass --db FILE" in capsys.readouterr().err


# --- parse_byte_size ---------------------------------------------------------------

@pytest.mark.parametrize("text, value", [
    ("0", 0), ("1048576", 1048576), ("1024B", 1024), ("1KiB", 1024), ("512MiB", 512 * 1024 ** 2),
    ("512 mib", 512 * 1024 ** 2), (" 2GiB ", 2 * 1024 ** 3), ("1TiB", 1024 ** 4),
])
def test_parse_byte_size_accepts_whole_numbers_with_binary_units(text, value):
    assert parse_byte_size(text) == value


@pytest.mark.parametrize("text", [
    "", " ", "abc", "-1", "1.5GiB", "512MB", "2GB", "5K", "1 PiB", "1e6", "MiB", "99999999999999999999",
])
def test_parse_byte_size_refuses_everything_else(text):
    with pytest.raises(ValueError):
        parse_byte_size(text)


# --- review fixes: snapshot, symlinks, file size, retention, paths ----------------------------

def hold_log_open(path):
    """Keep the write-ahead log from being folded into the file while a test writes.

    An open read transaction pins a snapshot, and SQLite may not checkpoint past the oldest reader,
    so growth written afterwards must stay in the log. (A second idle connection is not enough: whether
    it keeps the log depends on the SQLite version, which is what made an earlier version of these
    tests pass locally and fail in CI.)
    """
    holder = sqlite3.connect(path, isolation_level=None)
    holder.execute("BEGIN")
    holder.execute("SELECT COUNT(*) FROM analyses").fetchall()
    return holder


def test_the_report_reads_the_database_in_one_snapshot(repo, monkeypatch):
    """A save that commits in the middle of the report must not show up in half of it."""
    repo.save(hand_record(1))
    repo.save(hand_record(2))
    real_open = sqlite_accounting.open_maintenance_connection
    fired = []

    def spying_open(path, read_only):
        conn = real_open(path, read_only)

        def trace(statement):
            if statement.startswith("PRAGMA freelist_count") and not fired:
                fired.append(True)
                repo.save(hand_record(99))  # another process commits while the report is running

        conn.set_trace_callback(trace)
        return conn

    monkeypatch.setattr(sqlite_accounting, "open_maintenance_connection", spying_open)

    report = collect_report(repo.path, 10 ** 9, now=NOW)

    assert fired, "the interleaved save did not happen, so this test proved nothing"
    assert (report.analyses, report.findings) == (2, 6)  # both from the moment the report began
    assert collect_report(repo.path, 10 ** 9, now=NOW).analyses == 3  # a new report sees the save


def test_a_symlinked_database_is_reported_from_its_real_location(tmp_path):
    real_dir, link_dir = tmp_path / "real", tmp_path / "other"
    real_dir.mkdir()
    link_dir.mkdir()
    real = real_dir / "data.db"
    repo = SqliteAnalysisRepository(real, max_items=100, ttl_seconds=10 ** 9, clock=lambda: NOW)
    link = link_dir / "link.db"
    link.symlink_to(real)
    holder = hold_log_open(real)
    try:
        repo.save(hand_record(1, findings=0, pad=600_000))
        assert os.stat(str(real) + "-wal").st_size > 0, "setup failed: the log was already folded in"

        report = collect_report(link, 10 ** 9, now=NOW)

        assert report.database_path == str(real.resolve())
        assert report.wal_bytes == os.stat(str(real) + "-wal").st_size > 0
        assert not os.path.exists(str(link) + "-wal")  # SQLite names it after the real file
        assert report.file_bytes == os.stat(real).st_size
        assert report.filesystem_free_bytes is not None
    finally:
        holder.close()


def test_file_bytes_is_the_file_on_disk_and_the_log_growth_is_not_counted_twice(tmp_path):
    path = tmp_path / "w.db"
    repo = SqliteAnalysisRepository(path, max_items=100, ttl_seconds=10 ** 9, clock=lambda: NOW)
    holder = hold_log_open(path)
    try:
        repo.save(hand_record(1, findings=0, pad=600_000))
        assert os.stat(str(path) + "-wal").st_size > 0, "setup failed: the log was already folded in"

        report = collect_report(path, 10 ** 9, now=NOW)

        assert report.pages_total_bytes > report.file_bytes  # growth still only in the log
        assert report.file_bytes == os.stat(path).st_size
        assert report.wal_bytes > 0
        text = storage_cli.format_report(report, None)
        assert "of growth that is not in the file yet" in text
    finally:
        holder.close()


def test_expired_analyses_do_not_count_towards_a_per_account_quota(repo):
    for user in ("user-a", "user-b"):
        add_user(repo.path, user)
    repo.save(hand_record(1, pad=1000), owner_id="user-a")
    repo.save(hand_record(2, pad=500_000), owner_id="user-b")
    repo.save(hand_record(3, pad=500_000), owner_id=None)
    conn = sqlite3.connect(repo.path)
    conn.execute("UPDATE analyses SET saved_at_ms = 1 WHERE analysis_id IN (?, ?)", (_id(2), _id(3)))
    conn.commit()
    conn.close()

    report = collect_report(repo.path, ttl_seconds=3600, quota=100_000, now=NOW)

    assert report.analyses == 3 and report.expired_not_yet_purged == 2  # the file still holds them
    assert report.owner_stats.owners == 1  # only user-a still has a served analysis
    assert report.owner_stats.over_quota == 0  # user-b's expired row will be purged before any check
    assert report.ownerless_analyses == 0 and report.ownerless_bytes == 0


def test_a_version_2_report_counts_only_served_analyses_per_account(db_path):
    make_v2_database(db_path)  # records 1, 3, 5, 7 belong to user-a; 2, 4, 6 have no owner
    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE analyses SET saved_at_ms = 1 WHERE analysis_id = ?", (_id(1),))
    conn.commit()
    conn.close()

    report = collect_report(db_path, ttl_seconds=3600, now=NOW)

    assert report.analyses == 7 and report.expired_not_yet_purged == 1
    assert report.ownerless_analyses == 3  # records 2, 4, 6
    assert report.owner_stats.owners == 1  # user-a, with 3, 5 and 7: record 1 is expired


def test_the_all_ownerless_query_for_a_database_with_no_owner_column_agrees_with_the_normal_one(repo):
    add_user(repo.path, "user-a")
    repo.save(hand_record(1, pad=1000), owner_id="user-a")
    repo.save(hand_record(2, pad=2000), owner_id=None)
    conn = sqlite3.connect(repo.path)
    try:
        args = EXPECTED_BYTES_ARGS + (1,)  # everything saved after "time 1 ms" is served
        owner, count, size = conn.execute(sqlite_accounting._SQL_LIVE_TOTAL_NO_OWNER, args).fetchone()
        per_owner = conn.execute(sqlite_accounting._SQL_OWNERS, args).fetchall()
    finally:
        conn.close()

    assert owner is None and count == 2
    assert size == sum(row[2] for row in per_owner)


# --- maintenance settings -----------------------------------------------------------------

DAY = 86400


@pytest.mark.parametrize("env, expected", [
    ({}, (DEFAULT_DB_PATH, 30 * DAY)),
    ({"BTLA_DB_PATH": "/data/a.db"}, ("/data/a.db", 30 * DAY)),
    ({"BTLA_STORE_DIR": "/data/files"}, (None, 30 * DAY)),            # file storage: no database
    ({"BTLA_STORE_DIR": "/data/files", "BTLA_DB_PATH": "/data/a.db"}, ("/data/a.db", 30 * DAY)),
    ({"BTLA_DB_PATH": "/data/a.db", "BTLA_STORE_TTL_SECONDS": str(90 * DAY)}, ("/data/a.db", 90 * DAY)),
    ({"BTLA_MAX_UPLOAD_BYTES": "not a number"}, (DEFAULT_DB_PATH, 30 * DAY)),  # unrelated, ignored
])
def test_maintenance_settings_read_only_what_a_maintenance_command_needs(env, expected):
    assert maintenance_database(env) == expected


@pytest.mark.parametrize("value", ["abc", "0", "-5", str(400 * DAY)])
def test_an_invalid_retention_is_still_refused(value):
    with pytest.raises(ConfigError):
        maintenance_database({"BTLA_STORE_TTL_SECONDS": value})


def test_the_cli_works_with_an_explicit_database_whatever_else_is_misconfigured(repo, capsys, monkeypatch):
    monkeypatch.setenv("BTLA_MAX_UPLOAD_BYTES", "not a number")
    monkeypatch.setenv("BTLA_AUTH_MODE", "required")
    monkeypatch.delenv("BTLA_DB_PATH", raising=False)
    monkeypatch.setenv("BTLA_STORE_DIR", "/nonexistent/files")
    repo.save(hand_record(1))

    assert storage_cli.main(["--db", str(repo.path), "report"]) == 0
    assert storage_cli.main(["--db", str(repo.path), "recount"]) == 0
    capsys.readouterr()


def test_an_explicit_database_gets_the_database_retention_not_the_file_store_default(repo, capsys, monkeypatch):
    import time as time_module
    monkeypatch.setenv("BTLA_STORE_DIR", "/nonexistent/files")  # would imply a one-hour retention
    monkeypatch.delenv("BTLA_DB_PATH", raising=False)
    monkeypatch.delenv("BTLA_STORE_TTL_SECONDS", raising=False)
    repo.save(hand_record(1))
    ten_days_ago_ms = int((time_module.time() - 10 * DAY) * 1000)
    conn = sqlite3.connect(repo.path)
    conn.execute("UPDATE analyses SET saved_at_ms = ?", (ten_days_ago_ms,))
    conn.commit()
    conn.close()

    assert storage_cli.main(["--db", str(repo.path), "report", "--json"]) == 0

    assert json.loads(capsys.readouterr().out)["expired_not_yet_purged"] == 0  # 10 days < 30 days


# --- paths ----------------------------------------------------------------------------------

def test_a_file_name_cannot_drive_the_terminal(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("BTLA_STORE_DIR", raising=False)
    evil = tmp_path / "evil\x1b[2Jdir" / "a.db"
    SqliteAnalysisRepository(evil)

    assert storage_cli.main(["--db", str(evil), "report"]) == 0

    out = capsys.readouterr().out
    assert "\x1b" not in out
    assert "evil?[2Jdir" in out


def test_a_database_that_vanishes_after_the_check_is_not_created_by_recount(tmp_path, monkeypatch):
    missing = tmp_path / "gone.db"
    monkeypatch.setattr(Path, "is_file", lambda self: True)  # the check passed, then the file vanished

    with pytest.raises(StorageError):
        open_maintenance_connection(missing, read_only=False)
    with pytest.raises(StorageError):
        open_maintenance_connection(missing, read_only=True)

    assert not missing.exists()


def test_an_unknown_home_directory_is_a_clean_error_not_a_traceback(monkeypatch, capsys):
    def no_home(self):
        raise RuntimeError("Could not determine home directory.")

    monkeypatch.setattr(Path, "expanduser", no_home)

    with pytest.raises(StorageError, match="cannot work out where"):
        collect_report("~/x.db", ttl_seconds=60)
    assert storage_cli.main(["--db", "~/x.db", "report"]) == 2
    assert "cannot work out where" in capsys.readouterr().err
