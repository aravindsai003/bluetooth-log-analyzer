"""Storage protection: per-user quota, global budget and free-disk reserve (database only).

Every test uses a real SQLite file. The "disk" is a number the test controls, except in the
SQLITE_FULL test, where SQLite itself is made to run out of room.
"""

import dataclasses
import sqlite3
import threading

import pytest
from fastapi.testclient import TestClient

from src.config import ConfigError, Settings
from src.service import analyze_upload
from src.storage import sqlite_repository as repo_module
from src.storage.base import StorageError, StorageFullError
from src.storage.sqlite_accounting import recount
from src.storage.sqlite_repository import SqliteAnalysisRepository
from src.store import create_store
from src.web.app import create_app

LOG = b"[    1.000000] Bluetooth: hci0: command 0x0c03 tx timeout\n" * 5
MIB = 1024 * 1024


def make_record(log=LOG):
    return analyze_upload(log, "boot.log", Settings())


def stored_total(path, owner=None):
    conn = sqlite3.connect(path)
    try:
        if owner is None:
            return conn.execute("SELECT COALESCE(SUM(stored_bytes), 0) FROM analyses").fetchone()[0]
        return conn.execute(
            "SELECT COALESCE(SUM(stored_bytes), 0) FROM analyses WHERE owner_id = ?", (owner,)
        ).fetchone()[0]
    finally:
        conn.close()


def ids_in(path):
    conn = sqlite3.connect(path)
    try:
        return sorted(r[0] for r in conn.execute("SELECT analysis_id FROM analyses"))
    finally:
        conn.close()


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "a.db")


@pytest.fixture
def user(db):
    """``user("alice")`` is the ID of a real account in the database ``db`` (owners are foreign keys)."""
    from src.auth.service import AuthService
    from src.storage.sqlite_users import SqliteUserRepository

    service = AuthService(SqliteUserRepository(SqliteAnalysisRepository(db)), hash_cost=(1024, 8, 1))
    made = {}

    def get(name):
        if name not in made:
            made[name] = service.create_user(f"{name}@example.com", "correct horse battery").user_id
        return made[name]

    return get


@pytest.fixture
def one(db):
    """What one analysis of LOG counts (all records of LOG count the same)."""
    probe = SqliteAnalysisRepository(db + ".probe")
    probe.save(make_record())
    return stored_total(db + ".probe")


# --- per-user quota -------------------------------------------------------------------------

def test_a_save_exactly_at_the_quota_is_accepted_and_one_byte_over_is_refused(db, one, user):
    ok = SqliteAnalysisRepository(db, user_quota_bytes=2 * one)
    ok.save(make_record(), owner_id=user("alice"))
    ok.save(make_record(), owner_id=user("alice"))  # total == quota: allowed

    assert stored_total(db, user("alice")) == 2 * one
    with pytest.raises(StorageFullError) as info:
        ok.save(make_record(), owner_id=user("alice"))
    assert info.value.scope == "user"



def test_one_byte_under_two_analyses_room_admits_only_one(db, one, user):
    repo = SqliteAnalysisRepository(db, user_quota_bytes=2 * one - 1)
    repo.save(make_record(), owner_id=user("alice"))

    with pytest.raises(StorageFullError):
        repo.save(make_record(), owner_id=user("alice"))


def test_a_refused_save_changes_nothing(db, one, user):
    repo = SqliteAnalysisRepository(db, user_quota_bytes=2 * one)
    repo.save(make_record(), owner_id=user("alice"))
    repo.save(make_record(), owner_id=user("alice"))
    before_ids, before_total = ids_in(db), stored_total(db)

    with pytest.raises(StorageFullError):
        repo.save(make_record(), owner_id=user("alice"))

    assert ids_in(db) == before_ids and stored_total(db) == before_total
    for analysis_id in before_ids:
        assert repo.get(analysis_id, user("alice")) is not None


def test_replacing_an_analysis_does_not_count_it_twice(db, one, user):
    repo = SqliteAnalysisRepository(db, user_quota_bytes=one)
    record = make_record()
    repo.save(record, owner_id=user("alice"))
    repo.save(record, owner_id=user("alice"))  # same ID: the old copy is replaced, not added to

    assert ids_in(db) == [record.analysis_id] and stored_total(db) == one


def test_a_replacement_that_does_not_fit_keeps_the_old_copy(db, one, user):
    repo = SqliteAnalysisRepository(db, user_quota_bytes=one + 10)
    record = make_record()
    repo.save(record, owner_id=user("alice"))
    bigger = analyze_upload(LOG * 40, "boot.log", Settings(), analysis_id=record.analysis_id)

    with pytest.raises(StorageFullError):
        repo.save(bigger, owner_id=user("alice"))

    assert stored_total(db, user("alice")) == one
    assert repo.get(record.analysis_id, user("alice")).result == record.result


def test_one_users_full_quota_does_not_block_another_user(db, one, user):
    repo = SqliteAnalysisRepository(db, user_quota_bytes=one)
    repo.save(make_record(), owner_id=user("alice"))
    with pytest.raises(StorageFullError):
        repo.save(make_record(), owner_id=user("alice"))

    repo.save(make_record(), owner_id=user("bob"))

    assert stored_total(db, user("bob")) == one


def test_deleting_an_analysis_frees_its_room(db, one, user):
    repo = SqliteAnalysisRepository(db, user_quota_bytes=one)
    first = make_record()
    repo.save(first, owner_id=user("alice"))
    with pytest.raises(StorageFullError):
        repo.save(make_record(), owner_id=user("alice"))

    assert repo.delete(first.analysis_id, user("alice"))
    repo.save(make_record(), owner_id=user("alice"))

    assert stored_total(db, user("alice")) == one


def test_expired_analyses_stop_counting(db, one, user):
    now = [1_000_000.0]
    repo = SqliteAnalysisRepository(db, ttl_seconds=100, user_quota_bytes=one, clock=lambda: now[0])
    repo.save(make_record(), owner_id=user("alice"))
    now[0] += 50
    with pytest.raises(StorageFullError):
        repo.save(make_record(), owner_id=user("alice"))

    now[0] += 60  # the first one is now past its retention
    repo.save(make_record(), owner_id=user("alice"))

    assert len(ids_in(db)) == 1


def test_a_single_analysis_larger_than_the_whole_quota_is_refused(db, one, user):
    repo = SqliteAnalysisRepository(db, user_quota_bytes=one - 1)

    with pytest.raises(StorageFullError):
        repo.save(make_record(), owner_id=user("alice"))

    assert ids_in(db) == []


def test_no_limits_means_no_refusals(db, one, user):
    repo = SqliteAnalysisRepository(db)
    for _ in range(5):
        repo.save(make_record(), owner_id=user("alice"))

    assert len(ids_in(db)) == 5


def test_rows_written_by_an_older_program_count_zero_until_recount(db, one, user):
    repo = SqliteAnalysisRepository(db, user_quota_bytes=one)
    first = make_record()
    repo.save(first, owner_id=user("alice"))
    conn = sqlite3.connect(db)
    conn.execute("UPDATE analyses SET stored_bytes = 0")
    conn.commit()
    repo.save(make_record(), owner_id=user("alice"))  # the stale zero let this one in
    conn.execute("DELETE FROM analyses WHERE analysis_id != ?", (first.analysis_id,))
    conn.commit()

    recount(conn)
    conn.commit()
    conn.close()

    assert stored_total(db, user("alice")) == one
    with pytest.raises(StorageFullError):
        repo.save(make_record(), owner_id=user("alice"))


# --- global budget --------------------------------------------------------------------------

def test_the_global_budget_covers_every_user_and_unowned_analyses(db, one, user):
    repo = SqliteAnalysisRepository(db, storage_budget_bytes=3 * one)
    repo.save(make_record(), owner_id=user("alice"))
    repo.save(make_record(), owner_id=user("bob"))
    repo.save(make_record())  # no owner (accounts off): still counts

    with pytest.raises(StorageFullError) as info:
        repo.save(make_record(), owner_id=user("carol"))

    assert info.value.scope == "server"
    assert stored_total(db) == 3 * one


def test_the_global_budget_boundary_is_exact(db, one, user):
    exact = SqliteAnalysisRepository(db, storage_budget_bytes=2 * one)
    exact.save(make_record(), owner_id=user("alice"))
    exact.save(make_record(), owner_id=user("bob"))  # total == budget: allowed
    assert stored_total(db) == 2 * one

    short = SqliteAnalysisRepository(db, storage_budget_bytes=3 * one - 1)
    with pytest.raises(StorageFullError):  # 2*one stored + one = 3*one > 3*one - 1
        short.save(make_record(), owner_id=user("carol"))


def test_the_user_quota_is_reported_before_the_global_budget(db, one, user):
    repo = SqliteAnalysisRepository(db, user_quota_bytes=one, storage_budget_bytes=one)
    repo.save(make_record(), owner_id=user("alice"))

    with pytest.raises(StorageFullError) as info:
        repo.save(make_record(), owner_id=user("alice"))

    assert info.value.scope == "user"


# --- free-disk reserve ----------------------------------------------------------------------

def test_the_free_disk_reserve_boundary(db, one, user):
    reserve = 500 * MIB
    free = [reserve + one - 1]
    repo = SqliteAnalysisRepository(
        db, min_free_disk_bytes=reserve, free_disk_bytes=lambda: free[0])

    with pytest.raises(StorageFullError) as info:
        repo.save(make_record(), owner_id=user("alice"))
    assert info.value.scope == "disk" and ids_in(db) == []

    free[0] = reserve + one  # leaves exactly the reserve: allowed
    repo.save(make_record(), owner_id=user("alice"))

    assert len(ids_in(db)) == 1


def test_an_unreadable_disk_is_an_error_not_a_blind_write(db, user):
    def broken():
        raise OSError("no such device")

    repo = SqliteAnalysisRepository(db, min_free_disk_bytes=1, free_disk_bytes=broken)

    with pytest.raises(StorageError) as info:
        repo.save(make_record(), owner_id=user("alice"))

    assert not isinstance(info.value, StorageFullError) and ids_in(db) == []


def test_the_real_free_space_check_runs_by_default(db, user):
    # Nobody has an exabyte free: the default check (shutil.disk_usage of the folder) refuses.
    repo = SqliteAnalysisRepository(db, min_free_disk_bytes=1 << 60)

    with pytest.raises(StorageFullError):
        repo.save(make_record(), owner_id=user("alice"))


def test_sqlite_running_out_of_room_is_a_storage_full_error_and_keeps_old_data(db, monkeypatch, user):
    repo = SqliteAnalysisRepository(db)
    keep = make_record()
    repo.save(keep, owner_id=user("alice"))
    conn = sqlite3.connect(db)
    pages = conn.execute("PRAGMA page_count").fetchone()[0]
    conn.close()
    real_connect = sqlite3.connect

    def limited(*args, **kwargs):
        connection = real_connect(*args, **kwargs)
        connection.execute(f"PRAGMA max_page_count = {pages}")  # the database cannot grow
        return connection

    monkeypatch.setattr(repo_module.sqlite3, "connect", limited)
    big = make_record(LOG * 4000)

    with pytest.raises(StorageFullError) as info:
        repo.save(big, owner_id=user("alice"))

    monkeypatch.undo()
    assert info.value.scope == "disk"
    assert ids_in(db) == [keep.analysis_id]
    assert repo.get(keep.analysis_id, user("alice")).result == keep.result


# --- concurrency ----------------------------------------------------------------------------

def test_concurrent_uploads_cannot_pass_the_quota_together(db, one, user):
    allowed = 4
    repos = [SqliteAnalysisRepository(db, user_quota_bytes=allowed * one) for _ in range(3)]
    records = [make_record() for _ in range(16)]
    alice = user("alice")  # created before the threads start
    barrier = threading.Barrier(len(records))
    outcomes = []

    def worker(index):
        barrier.wait()
        try:
            repos[index % 3].save(records[index], owner_id=alice)
            outcomes.append("saved")
        except StorageFullError:
            outcomes.append("full")

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(len(records))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert outcomes.count("saved") == allowed and outcomes.count("full") == len(records) - allowed
    assert stored_total(db, alice) == allowed * one


def test_concurrent_uploads_cannot_pass_the_global_budget_together(db, one, user):
    repo = SqliteAnalysisRepository(db, storage_budget_bytes=3 * one)
    records = [make_record() for _ in range(10)]
    owners = [user(f"user{i}") for i in range(len(records))]  # created before the threads start
    barrier = threading.Barrier(len(records))
    outcomes = []

    def worker(index):
        barrier.wait()
        try:
            repo.save(records[index], owner_id=owners[index])
            outcomes.append("saved")
        except StorageFullError:
            outcomes.append("full")

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(len(records))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert outcomes.count("saved") == 3 and stored_total(db) == 3 * one


# --- settings -------------------------------------------------------------------------------

def test_the_default_limits():
    settings = Settings.from_env({})

    assert settings.user_quota_bytes == 50 * MIB
    assert settings.storage_budget_bytes == 2048 * MIB
    assert settings.min_free_disk_bytes == 500 * MIB


def test_limits_can_be_set_with_units_and_switched_off_with_zero():
    settings = Settings.from_env({
        "BTLA_USER_QUOTA_BYTES": "10MiB", "BTLA_STORAGE_BUDGET_BYTES": "0",
        "BTLA_MIN_FREE_DISK_BYTES": "1048576",
    })

    assert (settings.user_quota_bytes, settings.storage_budget_bytes,
            settings.min_free_disk_bytes) == (10 * MIB, 0, MIB)


@pytest.mark.parametrize("value", ["50MB", "lots", "-1", "1.5GiB"])
def test_a_bad_limit_is_a_clear_configuration_error(value):
    with pytest.raises(ConfigError) as info:
        Settings.from_env({"BTLA_USER_QUOTA_BYTES": value})

    assert "BTLA_USER_QUOTA_BYTES" in str(info.value)


def test_the_database_store_gets_the_limits_and_zero_switches_one_off(tmp_path):
    settings = dataclasses.replace(
        Settings(), db_path=str(tmp_path / "s.db"), user_quota_bytes=5, storage_budget_bytes=0)

    store = create_store(settings)

    assert store._user_quota == 5 and store._budget is None
    assert store._min_free == 500 * MIB


# --- the API --------------------------------------------------------------------------------

def upload(client, headers=None):
    return client.post("/api/analyze", files={"file": ("boot.log", LOG)}, headers=headers or {})


def build_auth_app(tmp_path, **overrides):
    """Like tests.test_auth_api.build, but the store is made from the settings, as the server does."""
    from src.auth.service import AuthService
    from src.storage.sqlite_users import SqliteUserRepository

    settings = dataclasses.replace(
        Settings(), auth_mode="required", db_path=str(tmp_path / "a.db"), **overrides)
    store = create_store(settings)
    service = AuthService(
        SqliteUserRepository(store), hash_cost=(1024, 8, 1),
        session_ttl_seconds=settings.session_ttl_seconds)
    app = create_app(settings, store=store, auth_service=service)
    return app, service, TestClient(app, base_url="http://localhost")


def test_the_api_answers_507_storage_full_and_keeps_earlier_results(tmp_path, one):
    from tests.test_auth_api import GOOD, auth, login

    app, service, client = build_auth_app(tmp_path, user_quota_bytes=2 * one, min_free_disk_bytes=0)
    service.create_user("alice@example.com", GOOD)
    service.create_user("bob@example.com", GOOD)
    alice = auth(login(client, "alice@example.com"))
    bob = auth(login(client, "bob@example.com"))
    created = [upload(client, alice), upload(client, alice)]
    assert [r.status_code for r in created] == [201, 201]

    full = upload(client, alice)

    assert full.status_code == 507
    body = full.json()["error"]
    assert body["code"] == "storage_full" and body["details"] == {"scope": "user"}
    assert "allowance" in body["message"] and "bytes" not in body["message"]
    for response in created:  # nothing stored before was lost
        analysis_id = response.json()["analysis_id"]
        assert client.get(f"/api/results/{analysis_id}", headers=alice).status_code == 200
    assert upload(client, bob).status_code == 201  # another user is unaffected
    gone = created[0].json()["analysis_id"]
    assert client.delete(f"/api/results/{gone}", headers=alice).status_code == 204
    assert upload(client, alice).status_code == 201  # room again


def test_the_api_reports_the_server_and_disk_limits_without_sizes(tmp_path, one):
    settings = dataclasses.replace(
        Settings(), db_path=str(tmp_path / "s.db"), storage_budget_bytes=one, min_free_disk_bytes=0)
    client = TestClient(create_app(settings), base_url="http://localhost")
    assert upload(client).status_code == 201

    server_full = upload(client)

    assert server_full.status_code == 507
    assert server_full.json()["error"]["details"] == {"scope": "server"}

    settings = dataclasses.replace(
        Settings(), db_path=str(tmp_path / "d.db"), min_free_disk_bytes=1 << 60)
    disk_full = upload(TestClient(create_app(settings), base_url="http://localhost"))

    assert disk_full.status_code == 507
    assert disk_full.json()["error"]["details"] == {"scope": "disk"}


def test_a_refused_upload_is_not_counted_as_usage(tmp_path, one):
    from tests.test_auth_api import GOOD, auth, login

    app, service, client = build_auth_app(tmp_path, user_quota_bytes=one, min_free_disk_bytes=0)
    service.create_user("alice@example.com", GOOD)
    alice = auth(login(client, "alice@example.com"))
    upload(client, alice)

    def usage_rows():
        conn = sqlite3.connect(str(tmp_path / "a.db"))
        try:
            return conn.execute("SELECT COUNT(*) FROM usage_events").fetchone()[0]
        finally:
            conn.close()

    before = usage_rows()
    assert upload(client, alice).status_code == 507

    assert usage_rows() == before
