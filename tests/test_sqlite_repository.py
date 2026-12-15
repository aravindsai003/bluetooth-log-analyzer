"""Tests for the SQLite repository and its migrations (src/storage/)."""

import json
import os
import sqlite3
import stat
import threading
from pathlib import Path

import pytest

from src.config import Settings
from src.service import AnalysisRecord, analyze_upload
from src.storage.base import StorageError, format_utc
from src.storage.sqlite_migrations import LATEST_VERSION, MIGRATIONS, apply_migrations
from src.storage.sqlite_repository import SqliteAnalysisRepository

SAMPLES = Path(__file__).resolve().parent.parent / "sample_logs"
MAC = "AA:BB:CC:DD:EE:FF"


class FakeClock:
    """A clock the test moves by hand (Unix seconds)."""

    def __init__(self, now=1_800_000_000.0):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def _id(n):
    return f"{n:032x}"


def real_record(n=1, sample="dmesg_sample.log", settings=None, redact=True, data=None):
    """A record produced by the real engine (not hand-written)."""
    raw = data if data is not None else (SAMPLES / sample).read_bytes()
    return analyze_upload(
        raw, sample, settings=settings or Settings(), analysis_id=_id(n), redact=redact
    )


@pytest.fixture()
def clock():
    return FakeClock()


@pytest.fixture()
def db_path(tmp_path):
    return tmp_path / "data" / "analyses.db"


@pytest.fixture()
def repo(db_path, clock):
    return SqliteAnalysisRepository(db_path, max_items=5, ttl_seconds=60, clock=clock)


def rows(path, sql, args=()):
    """Read straight from the database file, bypassing the repository."""
    conn = sqlite3.connect(path)
    try:
        return conn.execute(sql, args).fetchall()
    finally:
        conn.close()


# --- round trip and restart ---------------------------------------------------

def test_a_real_record_round_trips_exactly(repo):
    record = real_record(1)

    repo.save(record)

    assert repo.get(record.analysis_id) == record


def test_the_result_keeps_its_key_order_and_the_report_is_kept(repo):
    record = real_record(1)
    repo.save(record)

    fetched = repo.get(record.analysis_id)

    assert list(fetched.result) == list(record.result)
    assert fetched.report_markdown == record.report_markdown
    assert fetched.report_filename == record.report_filename
    assert fetched.created_at == record.created_at


def test_unicode_survives(repo):
    record = real_record(1)
    result = dict(record.result, source="résumé 日本語 \U0001f50c.log")
    record = AnalysisRecord(record.analysis_id, record.created_at, result,
                            "# rapport — ü\n", record.report_filename)

    repo.save(record)

    assert repo.get(record.analysis_id) == record


def test_unknown_id_is_none(repo):
    assert repo.get(_id(99)) is None


def test_records_and_reports_survive_a_restart(db_path, clock):
    first = SqliteAnalysisRepository(db_path, ttl_seconds=60, clock=clock)
    record = real_record(7)
    first.save(record)
    del first

    second = SqliteAnalysisRepository(db_path, ttl_seconds=60, clock=clock)

    assert second.get(record.analysis_id) == record
    page = second.list(limit=10, offset=0)
    assert [item.analysis_id for item in page.items] == [record.analysis_id]


def test_saving_again_replaces_the_record_and_its_findings(repo):
    original = real_record(1)
    repo.save(original)
    fewer = dict(original.result, findings=original.result["findings"][:1], finding_count=1)
    replacement = AnalysisRecord(original.analysis_id, original.created_at, fewer, "# new\n", "r.md")

    repo.save(replacement)

    assert repo.get(original.analysis_id) == replacement
    assert len(repo) == 1
    assert rows(repo.path, "SELECT COUNT(*) FROM findings WHERE analysis_id = ?", (original.analysis_id,)) == [(1,)]


# --- findings and metadata are consistent with the result --------------------

def test_findings_rows_match_the_result(repo):
    record = real_record(1)
    repo.save(record)

    stored = rows(
        repo.path,
        "SELECT position, rule, title, category, severity, occurrences, advice, first_seen, last_seen "
        "FROM findings WHERE analysis_id = ? ORDER BY position",
        (record.analysis_id,),
    )

    expected = [
        (i, f["rule"], f["title"], f["category"], f["severity"], f["count"], f["advice"],
         f["first_seen"]["timestamp"], f["last_seen"]["timestamp"])
        for i, f in enumerate(record.result["findings"])
    ]
    assert expected, "the sample must produce findings for this test to mean anything"
    assert any(row[7] is not None for row in expected), "the timestamps must be real values"
    assert stored == expected


def test_metadata_columns_match_the_result(repo):
    record = real_record(1)
    result = record.result
    repo.save(record)

    (row,) = rows(
        repo.path,
        "SELECT created_at, schema_version, source_name, redacted, size_bytes, total_entries, "
        "error_count, warning_count, info_count, finding_count, first_timestamp, last_timestamp, "
        "report_filename FROM analyses WHERE analysis_id = ?",
        (record.analysis_id,),
    )

    assert row == (
        result["generated_at"], result["schema_version"], result["source"], 1,
        result["upload"]["size_bytes"], result["total_entries"],
        result["severity_counts"]["ERROR"], result["severity_counts"]["WARNING"],
        result["severity_counts"]["INFO"], result["finding_count"] , result["time_span"]["first"],
        result["time_span"]["last"], record.report_filename,
    )
    assert result["finding_count"] == len(result["findings"])


def test_the_stored_json_is_exactly_the_api_result(repo):
    record = real_record(1)
    repo.save(record)

    (raw,) = rows(repo.path, "SELECT result_json FROM analyses WHERE analysis_id = ?", (record.analysis_id,))

    assert json.loads(raw[0]) == record.result


# --- list: shape, ordering, pagination ----------------------------------------

def test_list_item_has_the_documented_fields(repo, clock):
    record = real_record(1)
    repo.save(record)

    (item,) = repo.list(limit=10, offset=0).items

    assert item.analysis_id == record.analysis_id
    assert item.source == record.result["source"]
    assert item.generated_at == record.result["generated_at"]
    assert item.expires_at == format_utc(clock.now + 60)
    assert item.redacted is True
    assert item.total_entries == record.result["total_entries"]
    assert item.severity_counts == record.result["severity_counts"]
    assert item.finding_count == record.result["finding_count"]
    assert item.report_filename == record.report_filename


def test_list_is_newest_first_even_when_the_clock_stands_still(repo):
    for n in range(1, 5):
        repo.save(real_record(n))  # the fake clock never moves

    page = repo.list(limit=10, offset=0)

    assert [i.analysis_id for i in page.items] == [_id(4), _id(3), _id(2), _id(1)]
    assert page.total == 4


def test_list_is_newest_first_even_if_the_clock_goes_backwards(repo, clock):
    repo.save(real_record(1))
    clock.advance(-5)
    repo.save(real_record(2))

    assert [i.analysis_id for i in repo.list(10, 0).items] == [_id(2), _id(1)]


def test_pagination(repo):
    for n in range(1, 6):
        repo.save(real_record(n))
    newest_first = [_id(n) for n in range(5, 0, -1)]

    first = repo.list(limit=2, offset=0)
    second = repo.list(limit=2, offset=2)
    last = repo.list(limit=2, offset=4)
    beyond = repo.list(limit=2, offset=50)

    assert [i.analysis_id for i in first.items] == newest_first[0:2]
    assert [i.analysis_id for i in second.items] == newest_first[2:4]
    assert [i.analysis_id for i in last.items] == newest_first[4:5]
    assert beyond.items == [] and beyond.total == 5
    assert first.total == second.total == last.total == 5


def test_empty_list(repo):
    page = repo.list(limit=50, offset=0)

    assert page.items == [] and page.total == 0


@pytest.mark.parametrize("limit,offset", [(0, 0), (-1, 0), (10, -1)])
def test_list_refuses_bad_paging(repo, limit, offset):
    with pytest.raises(ValueError):
        repo.list(limit=limit, offset=offset)


# --- delete and cascade -------------------------------------------------------

def test_delete_removes_the_analysis_its_findings_and_its_report(repo):
    keep, drop = real_record(1), real_record(2)
    repo.save(keep)
    repo.save(drop)
    assert rows(repo.path, "SELECT COUNT(*) FROM findings WHERE analysis_id = ?", (drop.analysis_id,))[0][0] > 0

    assert repo.delete(drop.analysis_id) is True

    assert repo.get(drop.analysis_id) is None  # result and report are gone
    assert rows(repo.path, "SELECT COUNT(*) FROM analyses WHERE analysis_id = ?", (drop.analysis_id,)) == [(0,)]
    assert rows(repo.path, "SELECT COUNT(*) FROM findings WHERE analysis_id = ?", (drop.analysis_id,)) == [(0,)]
    assert repo.get(keep.analysis_id) == keep
    assert rows(repo.path, "SELECT COUNT(*) FROM findings WHERE analysis_id = ?", (keep.analysis_id,))[0][0] > 0
    assert [i.analysis_id for i in repo.list(10, 0).items] == [keep.analysis_id]


def test_deleting_twice_or_deleting_the_unknown_is_false(repo):
    repo.save(real_record(1))

    assert repo.delete(_id(1)) is True
    assert repo.delete(_id(1)) is False
    assert repo.delete(_id(404)) is False


def test_an_expired_analysis_cannot_be_deleted(repo, clock):
    repo.save(real_record(1))
    clock.advance(60)

    assert repo.delete(_id(1)) is False


def test_foreign_keys_are_on_for_repository_connections(repo):
    """Findings only disappear with their analysis if the repository's connections enforce FKs."""
    record = real_record(1)
    repo.save(record)
    repo.delete(record.analysis_id)

    assert rows(repo.path, "SELECT COUNT(*) FROM findings") == [(0,)]


# --- retention and limits ----------------------------------------------------

def test_records_expire_after_the_ttl(repo, clock):
    repo.save(real_record(1))

    clock.advance(59)
    assert repo.get(_id(1)) is not None
    clock.advance(1)  # exactly ttl seconds after saving: expired
    assert repo.get(_id(1)) is None
    assert repo.list(10, 0).total == 0
    assert len(repo) == 0


def test_expiry_counts_from_saving_not_reading(repo, clock):
    repo.save(real_record(1))
    clock.advance(50)
    repo.get(_id(1))
    clock.advance(10)

    assert repo.get(_id(1)) is None


def test_saving_physically_removes_expired_rows(repo, clock):
    repo.save(real_record(1))
    clock.advance(120)

    repo.save(real_record(2))

    assert rows(repo.path, "SELECT analysis_id FROM analyses") == [(_id(2),)]
    assert rows(repo.path, "SELECT COUNT(*) FROM findings WHERE analysis_id = ?", (_id(1),)) == [(0,)]


def test_opening_the_database_removes_expired_rows(db_path, clock):
    first = SqliteAnalysisRepository(db_path, ttl_seconds=60, clock=clock)
    first.save(real_record(1))
    clock.advance(500)

    SqliteAnalysisRepository(db_path, ttl_seconds=60, clock=clock)

    assert rows(db_path, "SELECT COUNT(*) FROM analyses") == [(0,)]


def test_the_oldest_are_evicted_past_the_limit_and_the_newest_always_survives(repo):
    for n in range(1, 9):  # limit is 5; the clock never moves
        repo.save(real_record(n))

    assert [i.analysis_id for i in repo.list(10, 0).items] == [_id(n) for n in range(8, 3, -1)]
    assert rows(repo.path, "SELECT COUNT(*) FROM analyses") == [(5,)]
    # evicted analyses take their findings with them
    assert rows(repo.path, "SELECT COUNT(DISTINCT analysis_id) FROM findings") == [(5,)]


@pytest.mark.parametrize("kwargs", [{"max_items": 0}, {"ttl_seconds": 0}, {"ttl_seconds": -1}])
def test_invalid_limits_are_rejected(db_path, kwargs):
    with pytest.raises(ValueError):
        SqliteAnalysisRepository(db_path, **kwargs)


# --- atomic saves ------------------------------------------------------------

def _unstorable(record):
    """A record whose finding cannot be inserted (integer too large for SQLite)."""
    finding = dict(record.result["findings"][0], count=2 ** 80)
    result = dict(record.result, findings=[finding] + record.result["findings"][1:])
    return AnalysisRecord(record.analysis_id, record.created_at, result, record.report_markdown,
                          record.report_filename)


def test_a_failed_save_stores_nothing(repo):
    good = real_record(1)
    repo.save(good)

    with pytest.raises(StorageError):
        repo.save(_unstorable(real_record(2)))

    assert repo.get(_id(2)) is None
    assert rows(repo.path, "SELECT COUNT(*) FROM analyses") == [(1,)]
    assert rows(repo.path, "SELECT COUNT(*) FROM findings WHERE analysis_id = ?", (_id(2),)) == [(0,)]
    assert repo.get(good.analysis_id) == good


def test_a_failed_re_save_keeps_the_previous_version(repo):
    good = real_record(1)
    repo.save(good)

    with pytest.raises(StorageError):
        repo.save(_unstorable(good))

    assert repo.get(good.analysis_id) == good


def test_a_failed_save_does_not_evict_anything(repo):
    for n in range(1, 6):  # the store is full (limit 5)
        repo.save(real_record(n))

    with pytest.raises(StorageError):
        repo.save(_unstorable(real_record(6)))

    assert len(repo) == 5 and repo.get(_id(1)) is not None


# --- bad IDs -----------------------------------------------------------------

@pytest.mark.parametrize(
    "bad_id",
    ["", "..", "../../etc/passwd", "a" * 31, "A" * 32, "g" * 32, "0" * 33, "0" * 32 + "\n",
     "0'; DROP TABLE analyses;--"],
)
def test_invalid_ids_are_refused_and_harmless(repo, bad_id):
    repo.save(real_record(1))

    assert repo.get(bad_id) is None
    assert repo.delete(bad_id) is False
    with pytest.raises(ValueError):
        repo.save(AnalysisRecord(bad_id, "t", {}, "r", "f.md"))

    assert len(repo) == 1  # the table is intact


# --- damaged data -------------------------------------------------------------

@pytest.mark.parametrize("bad_json", ["{not json", "[]", "\"text\"", "null"])
def test_an_unreadable_row_is_not_found_and_removed(repo, bad_json):
    repo.save(real_record(1))
    conn = sqlite3.connect(repo.path)
    conn.execute("UPDATE analyses SET result_json = ?", (bad_json,))
    conn.commit()
    conn.close()

    assert repo.get(_id(1)) is None
    assert rows(repo.path, "SELECT COUNT(*) FROM analyses") == [(0,)]
    assert rows(repo.path, "SELECT COUNT(*) FROM findings") == [(0,)]


def test_a_file_that_is_not_a_database_is_refused_with_a_clear_error(db_path):
    db_path.parent.mkdir(parents=True)
    db_path.write_bytes(b"this is definitely not a sqlite database " * 20)

    with pytest.raises(StorageError, match="not a database"):
        SqliteAnalysisRepository(db_path)

    assert db_path.read_bytes().startswith(b"this is definitely")  # left untouched


def test_a_database_damaged_while_running_raises_storage_error(repo):
    repo.save(real_record(1))
    data = repo.path.read_bytes()
    repo.path.write_bytes(b"x" * 100 + data[100:])

    with pytest.raises(StorageError):
        repo.get(_id(1))
    with pytest.raises(StorageError):
        repo.save(real_record(2))
    with pytest.raises(StorageError):
        repo.list(10, 0)


def test_a_valid_database_of_something_else_is_refused_and_untouched(db_path):
    db_path.parent.mkdir(parents=True)
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE contacts (name TEXT)")
    conn.execute("INSERT INTO contacts VALUES ('keep me')")
    conn.commit()
    conn.close()

    with pytest.raises(StorageError, match="something else"):
        SqliteAnalysisRepository(db_path)

    assert rows(db_path, "SELECT name FROM contacts") == [("keep me",)]
    assert rows(db_path, "SELECT name FROM sqlite_master WHERE type='table'") == [("contacts",)]


def test_an_empty_file_is_a_fine_new_database(db_path):
    db_path.parent.mkdir(parents=True)
    db_path.touch()

    repo = SqliteAnalysisRepository(db_path)
    repo.save(real_record(1))

    assert repo.get(_id(1)) is not None


# --- migrations --------------------------------------------------------------

def test_a_new_database_gets_every_migration_once(repo):
    assert rows(repo.path, "SELECT version FROM schema_migrations ORDER BY version") == [
        (m.version,) for m in MIGRATIONS
    ]
    tables = {r[0] for r in rows(repo.path, "SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"analyses", "findings", "schema_migrations"} <= tables


def test_reopening_does_not_reapply_migrations(db_path, clock):
    SqliteAnalysisRepository(db_path, clock=clock)
    before = rows(db_path, "SELECT version, applied_at FROM schema_migrations")
    clock.advance(1000)

    SqliteAnalysisRepository(db_path, clock=clock)

    assert rows(db_path, "SELECT version, applied_at FROM schema_migrations") == before


def test_apply_migrations_reports_what_it_applied(tmp_path):
    conn = sqlite3.connect(tmp_path / "m.db", isolation_level=None)

    assert apply_migrations(conn, "2026-12-15T00:00:00Z") == [m.version for m in MIGRATIONS]
    assert apply_migrations(conn, "2026-12-15T00:00:01Z") == []
    conn.close()


def test_a_database_from_a_newer_program_is_refused(db_path):
    SqliteAnalysisRepository(db_path)
    conn = sqlite3.connect(db_path)
    conn.execute("INSERT INTO schema_migrations VALUES (?, 'later')", (LATEST_VERSION + 1,))
    conn.commit()
    conn.close()

    with pytest.raises(StorageError, match="schema version"):
        SqliteAnalysisRepository(db_path)


def test_a_failing_migration_leaves_no_half_applied_schema(tmp_path, monkeypatch):
    from src.storage import sqlite_migrations as mig

    broken = mig.Migration(1, "broken", ("CREATE TABLE half (a INTEGER)", "THIS IS NOT SQL"))
    monkeypatch.setattr(mig, "MIGRATIONS", (broken,))
    conn = sqlite3.connect(tmp_path / "m.db", isolation_level=None)

    with pytest.raises(sqlite3.Error):
        mig.apply_migrations(conn, "2026-12-15T00:00:00Z")

    assert conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall() == []
    conn.close()


# --- files and permissions ---------------------------------------------------

@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_a_new_folder_is_0700_and_the_database_0600(tmp_path):
    folder = tmp_path / "fresh"
    SqliteAnalysisRepository(folder / "analyses.db")

    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert stat.S_IMODE((folder / "analyses.db").stat().st_mode) == 0o600


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_an_existing_folder_is_left_alone_but_the_file_is_tightened(tmp_path):
    folder = tmp_path / "shared"
    folder.mkdir()
    os.chmod(folder, 0o755)
    db = folder / "analyses.db"
    db.touch()
    os.chmod(db, 0o644)

    SqliteAnalysisRepository(db)

    assert stat.S_IMODE(folder.stat().st_mode) == 0o755  # not ours to change
    assert stat.S_IMODE(db.stat().st_mode) == 0o600


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_the_wal_and_shm_files_are_private_too(db_path):
    repo = SqliteAnalysisRepository(db_path)
    keeper = sqlite3.connect(db_path)  # an open connection keeps the -wal/-shm files alive
    keeper.execute("SELECT COUNT(*) FROM analyses").fetchall()
    try:
        repo.save(real_record(1))
        side_files = [p for p in db_path.parent.iterdir() if p.name != db_path.name]
        assert side_files, "expected -wal/-shm files while a connection is open"
        for path in side_files:
            assert stat.S_IMODE(path.stat().st_mode) & 0o077 == 0, path.name
    finally:
        keeper.close()


def test_a_tilde_path_is_expanded(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))

    repo = SqliteAnalysisRepository("~/.local/share/bluetooth-log-analyzer/analyses.db")

    assert repo.path == tmp_path / ".local/share/bluetooth-log-analyzer/analyses.db"
    assert repo.path.is_file()


def test_an_in_memory_database_is_refused():
    with pytest.raises(StorageError, match="in-memory"):
        SqliteAnalysisRepository(":memory:")


def test_a_directory_is_not_a_database(tmp_path):
    with pytest.raises(StorageError):
        SqliteAnalysisRepository(tmp_path)


def test_a_file_where_the_folder_should_be_is_an_error(tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("file")

    with pytest.raises(StorageError):
        SqliteAnalysisRepository(blocker / "analyses.db")


# --- the raw upload is never stored; redaction is preserved -------------------

def _database_bytes(path):
    parts = [Path(str(path) + suffix) for suffix in ("", "-wal", "-shm")]
    return b"".join(p.read_bytes() for p in parts if p.exists())


def test_the_original_log_is_not_stored(db_path):
    lines = [f"[{i:>5}.000000] Bluetooth: hci0: link {MAC} ok" for i in range(1, 6)]
    lines.append("[    9.000000] Bluetooth: hci0: UNIQUE-MARKER-NEVER-KEPT")
    raw = ("\n".join(lines) + "\n").encode()
    settings = Settings(max_result_entries=2)  # only 2 parsed lines may go into the result
    repo = SqliteAnalysisRepository(db_path)

    record = real_record(1, data=raw, settings=settings)
    repo.save(record)
    stored = _database_bytes(db_path)

    assert record.result["entries_truncated"] is True
    assert b"UNIQUE-MARKER-NEVER-KEPT" not in stored   # beyond the cap: not kept anywhere
    assert b"[    1.000000]" not in stored             # the raw line format is not kept
    assert MAC.encode() not in stored                  # redaction preserved on disk
    assert b"<MAC>" in stored


def test_redact_false_is_stored_as_the_api_returns_it(db_path):
    repo = SqliteAnalysisRepository(db_path)
    raw = f"[    1.000000] Bluetooth: hci0: link {MAC} ok\n".encode()

    record = real_record(1, data=raw, redact=False)
    repo.save(record)

    assert MAC.encode() in _database_bytes(db_path)
    assert repo.get(record.analysis_id).result["redacted"] is False
    assert repo.list(10, 0).items[0].redacted is False


# --- concurrency -------------------------------------------------------------

def test_concurrent_saves_from_threads_and_two_instances(db_path):
    first = SqliteAnalysisRepository(db_path, max_items=1000)
    second = SqliteAnalysisRepository(db_path, max_items=1000)
    base = real_record(1)
    errors = []

    def worker(index):
        store = first if index % 2 else second
        try:
            for n in range(10):
                number = index * 10 + n + 1
                record = AnalysisRecord(_id(number), base.created_at, dict(base.result, analysis_id=_id(number)),
                                        base.report_markdown, base.report_filename)
                store.save(record)
                assert store.get(_id(number)) is not None
        except Exception as exc:  # pragma: no cover - only when something is wrong
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(first) == 80
    assert first.list(limit=200, offset=0).total == 80
    assert rows(db_path, "SELECT COUNT(*) FROM findings") == [(80 * len(base.result["findings"]),)]
