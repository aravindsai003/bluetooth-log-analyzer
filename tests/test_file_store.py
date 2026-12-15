"""Tests for src/file_store.py (results kept on disk)."""

import json
import os
import stat
import threading

import pytest

from src.config import ConfigError, Settings
from src.file_store import FileResultStore, StoreError
from src.service import AnalysisRecord
from src.store import InMemoryResultStore, create_store


class FakeClock:
    """A clock the test can move forward by hand (seconds since the epoch)."""

    def __init__(self, now=1_800_000_000.0):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def _record(n, report=None):
    analysis_id = f"{n:032x}"
    return AnalysisRecord(
        analysis_id=analysis_id,
        created_at="2026-12-13T05:30:00Z",
        result={"analysis_id": analysis_id, "message": "héllo — ü <MAC>"},
        report_markdown=report if report is not None else f"# report {n}\n",
        report_filename=f"bluetooth-report-{analysis_id[:8]}.md",
    )


@pytest.fixture()
def clock():
    return FakeClock()


@pytest.fixture()
def store(tmp_path, clock):
    return FileResultStore(tmp_path / "results", max_items=5, ttl_seconds=60, clock=clock)


def _files(store):
    return sorted(p.name for p in store.directory.iterdir())


# --- the basics --------------------------------------------------------------

def test_save_and_get_round_trip(store):
    record = _record(1)

    store.save(record)

    assert store.get(record.analysis_id) == record


def test_unicode_survives(store):
    record = _record(1, report="# résumé — 日本語\n")
    store.save(record)

    assert store.get(record.analysis_id).report_markdown == record.report_markdown
    assert store.get(record.analysis_id).result["message"] == record.result["message"]


def test_unknown_id_is_none(store):
    assert store.get("0" * 32) is None


def test_saving_again_replaces(store):
    store.save(_record(1, report="first"))
    store.save(_record(1, report="second"))

    assert store.get(f"{1:032x}").report_markdown == "second"
    assert len(store) == 1


def test_records_survive_a_restart(tmp_path, clock):
    folder = tmp_path / "results"
    first = FileResultStore(folder, ttl_seconds=60, clock=clock)
    first.save(_record(7))

    second = FileResultStore(folder, ttl_seconds=60, clock=clock)

    assert second.get(f"{7:032x}") == _record(7)


def test_the_folder_is_created_when_missing(tmp_path):
    folder = tmp_path / "a" / "b" / "results"

    FileResultStore(folder)

    assert folder.is_dir()


# --- expiry and limits -------------------------------------------------------

def test_records_expire(store, clock):
    store.save(_record(1))

    clock.advance(59)
    assert store.get(f"{1:032x}") is not None
    clock.advance(1)

    assert store.get(f"{1:032x}") is None
    assert _files(store) == []  # the expired file is removed, not just hidden


def test_expiry_is_counted_from_saving_not_reading(store, clock):
    store.save(_record(1))
    clock.advance(50)
    store.get(f"{1:032x}")
    clock.advance(10)

    assert store.get(f"{1:032x}") is None


def test_oldest_are_dropped_past_the_limit(store, clock):
    for n in range(1, 8):  # limit is 5
        store.save(_record(n))
        clock.advance(1)

    assert len(store) == 5
    assert store.get(f"{1:032x}") is None
    assert store.get(f"{2:032x}") is None
    for n in range(3, 8):
        assert store.get(f"{n:032x}") is not None


def test_saving_prunes_expired_records(store, clock):
    store.save(_record(1))
    clock.advance(120)
    store.save(_record(2))

    assert _files(store) == [f"{2:032x}.json"]


def test_len_ignores_expired(store, clock):
    store.save(_record(1))
    store.save(_record(2))
    clock.advance(61)

    assert len(store) == 0


# --- bad input and damaged files ---------------------------------------------

@pytest.mark.parametrize(
    "bad_id",
    ["", "../" * 3 + "x", "..", "a" * 31, "A" * 32, "g" * 32, "0" * 33, "0" * 32 + "\n",
     "0" * 31 + "/", "../../etc/passwd"],
)
def test_invalid_ids_are_rejected_without_touching_the_disk(store, tmp_path, bad_id):
    outside = tmp_path / "outside.json"
    outside.write_text("{}")

    assert store.get(bad_id) is None
    with pytest.raises(ValueError):
        store.save(AnalysisRecord(bad_id, "t", {}, "r", "f.md"))

    assert outside.read_text() == "{}"
    assert _files(store) == []


def test_a_corrupt_file_is_not_found_and_removed(store):
    path = store.directory / f"{9:032x}.json"
    path.write_text("{not json", encoding="utf-8")

    assert store.get(f"{9:032x}") is None
    assert not path.exists()


def test_a_file_holding_another_id_is_not_trusted(store):
    store.save(_record(1))
    (store.directory / f"{1:032x}.json").rename(store.directory / f"{2:032x}.json")

    assert store.get(f"{2:032x}") is None


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d.update(format=99),
        lambda d: d.update(result="not a dict"),
        lambda d: d.pop("report_markdown"),
        lambda d: d.update(created_at=5),
        lambda d: d.update(report_filename=None),
    ],
)
def test_a_malformed_record_is_not_found(store, mutate):
    store.save(_record(1))
    path = store.directory / f"{1:032x}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    mutate(data)
    path.write_text(json.dumps(data), encoding="utf-8")

    assert store.get(f"{1:032x}") is None


def test_other_files_in_the_folder_are_left_alone(store, clock):
    notes = store.directory / "notes.txt"
    notes.write_text("keep me")
    odd = store.directory / ("f" * 32 + ".json.bak")
    odd.write_text("keep me too")
    store.save(_record(1))
    clock.advance(1000)
    store.save(_record(2))

    assert notes.read_text() == "keep me"
    assert odd.read_text() == "keep me too"


def test_old_leftover_temp_files_are_cleaned(store, clock):
    leftover = store.directory / f".{1:032x}.deadbeef.tmp"
    leftover.write_text("half written")
    os.utime(leftover, (clock.now, clock.now))
    clock.advance(120)

    store.save(_record(2))

    assert not leftover.exists()


def test_a_failed_write_leaves_no_partial_file(store, monkeypatch):
    def broken_replace(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr("src.file_store.os.replace", broken_replace)

    with pytest.raises(OSError):
        store.save(_record(1))

    assert _files(store) == []


# --- permissions -------------------------------------------------------------

@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_files_and_a_new_folder_are_private_to_the_owner(tmp_path, clock):
    store = FileResultStore(tmp_path / "new", clock=clock)
    store.save(_record(1))

    file_mode = stat.S_IMODE((store.directory / f"{1:032x}.json").stat().st_mode)
    dir_mode = stat.S_IMODE(store.directory.stat().st_mode)

    assert file_mode == 0o600
    assert dir_mode & 0o077 == 0


# --- setup errors ------------------------------------------------------------

def test_a_file_where_the_folder_should_be_is_an_error(tmp_path):
    blocker = tmp_path / "results"
    blocker.write_text("i am a file")

    with pytest.raises(StoreError):
        FileResultStore(blocker)


@pytest.mark.parametrize("kwargs", [{"max_items": 0}, {"ttl_seconds": 0}, {"ttl_seconds": -1}])
def test_invalid_limits_are_rejected(tmp_path, kwargs):
    with pytest.raises(ValueError):
        FileResultStore(tmp_path / "r", **kwargs)


# --- concurrency -------------------------------------------------------------

def test_concurrent_saves_and_reads_are_safe(tmp_path):
    store = FileResultStore(tmp_path / "r", max_items=1000, ttl_seconds=3600)
    errors = []

    def worker(offset):
        try:
            for n in range(offset, offset + 25):
                store.save(_record(n + 1))
                assert store.get(f"{n + 1:032x}") is not None
        except Exception as exc:  # pragma: no cover - only runs when something is wrong
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i * 25,)) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(store) == 200


# --- choosing a store from settings ------------------------------------------

def test_create_store_defaults_to_memory():
    assert isinstance(create_store(Settings()), InMemoryResultStore)


def test_create_store_uses_files_when_a_folder_is_set(tmp_path):
    store = create_store(Settings(store_dir=str(tmp_path / "r"), store_max_items=7, store_ttl_seconds=99))

    assert isinstance(store, FileResultStore)
    assert store.directory == tmp_path / "r"


def test_create_store_reports_an_unusable_folder_as_a_config_error(tmp_path):
    blocker = tmp_path / "results"
    blocker.write_text("file")

    with pytest.raises(ConfigError, match="BTLA_STORE_DIR"):
        create_store(Settings(store_dir=str(blocker)))


def test_an_id_cannot_reach_a_real_file_outside_the_folder(store, tmp_path):
    """The check that matters: the target exists, so only ID validation stops the read."""
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps({"format": 1, "analysis_id": "../outside"}), encoding="utf-8")

    assert store.get("../outside") is None
    with pytest.raises(ValueError):
        store.save(AnalysisRecord("../outside", "t", {}, "r", "f.md"))

    assert outside.exists()  # not read, not "cleaned up" as corrupt, not overwritten
    assert json.loads(outside.read_text(encoding="utf-8"))["analysis_id"] == "../outside"


# --- list and delete (history) ------------------------------------------------

def _listed_ids(page):
    return [item.analysis_id for item in page.items]


def test_list_is_newest_first_with_a_total(store, clock):
    for n in range(1, 5):
        store.save(_record(n))
        clock.advance(1)

    page = store.list(limit=10, offset=0)

    assert _listed_ids(page) == [f"{n:032x}" for n in (4, 3, 2, 1)]
    assert page.total == 4


def test_list_paginates(tmp_path, clock):
    store = FileResultStore(tmp_path / "r", max_items=20, ttl_seconds=600, clock=clock)
    for n in range(1, 6):
        store.save(_record(n))
        clock.advance(1)

    assert _listed_ids(store.list(limit=2, offset=0)) == [f"{n:032x}" for n in (5, 4)]
    assert _listed_ids(store.list(limit=2, offset=2)) == [f"{n:032x}" for n in (3, 2)]
    assert _listed_ids(store.list(limit=2, offset=4)) == [f"{1:032x}"]
    beyond = store.list(limit=2, offset=40)
    assert beyond.items == [] and beyond.total == 5


def test_list_reports_expiry_from_the_save_time(store, clock):
    store.save(_record(1))

    (item,) = store.list(limit=10, offset=0).items

    assert item.expires_at == "2027-01-15T08:01:00Z"  # saved at 1_800_000_000, ttl 60 s
    assert item.generated_at == "2026-12-13T05:30:00Z"


def test_list_hides_expired_and_drops_corrupt_files(store, clock):
    store.save(_record(1))
    clock.advance(61)
    store.save(_record(2))
    (store.directory / f"{3:032x}.json").write_text("{broken", encoding="utf-8")

    page = store.list(limit=10, offset=0)

    assert _listed_ids(page) == [f"{2:032x}"] and page.total == 1
    assert not (store.directory / f"{3:032x}.json").exists()


@pytest.mark.parametrize("limit,offset", [(0, 0), (-1, 0), (5, -1)])
def test_list_refuses_bad_paging(store, limit, offset):
    with pytest.raises(ValueError):
        store.list(limit=limit, offset=offset)


def test_delete_removes_the_file(store):
    store.save(_record(1))
    store.save(_record(2))

    assert store.delete(f"{1:032x}") is True

    assert store.get(f"{1:032x}") is None
    assert _files(store) == [f"{2:032x}.json"]
    assert store.delete(f"{1:032x}") is False
    assert store.delete(f"{404:032x}") is False


def test_an_expired_record_cannot_be_deleted(store, clock):
    store.save(_record(1))
    clock.advance(60)

    assert store.delete(f"{1:032x}") is False
    assert _files(store) == []  # but it is gone either way


@pytest.mark.parametrize("bad_id", ["", "..", "../outside", "A" * 32, "0" * 31])
def test_delete_cannot_reach_outside_the_folder(store, tmp_path, bad_id):
    outside = tmp_path / "outside.json"
    outside.write_text("{}")

    assert store.delete(bad_id) is False

    assert outside.exists()
