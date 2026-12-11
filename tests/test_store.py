"""Tests for src/store.py."""

import threading

import pytest

from src.config import Settings
from src.service import AnalysisRecord, analyze_upload
from src.store import InMemoryResultStore, create_store


class FakeClock:
    """A clock the test can move forward by hand."""

    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def _record(n):
    analysis_id = f"{n:032x}"
    return AnalysisRecord(
        analysis_id=analysis_id,
        created_at="2026-12-11T05:30:00Z",
        result={"analysis_id": analysis_id},
        report_markdown=f"# report {n}\n",
        report_filename=f"bluetooth-report-{analysis_id[:8]}.md",
    )


def test_save_and_get():
    store = InMemoryResultStore()
    record = _record(1)

    store.save(record)

    assert store.get(record.analysis_id) is record
    assert len(store) == 1


def test_unknown_id_returns_none():
    assert InMemoryResultStore().get("f" * 32) is None


def test_saving_the_same_id_replaces_the_record():
    store = InMemoryResultStore()
    store.save(_record(1))
    replacement = AnalysisRecord("%032x" % 1, "later", {}, "# new\n", "r.md")

    store.save(replacement)

    assert store.get("%032x" % 1) is replacement
    assert len(store) == 1


def test_oldest_records_are_dropped_when_full():
    store = InMemoryResultStore(max_items=3)
    for n in range(1, 6):
        store.save(_record(n))

    assert len(store) == 3
    assert store.get(_record(1).analysis_id) is None
    assert store.get(_record(2).analysis_id) is None
    assert [store.get(_record(n).analysis_id) is not None for n in (3, 4, 5)] == [True] * 3


def test_resaving_an_old_record_makes_it_the_newest():
    store = InMemoryResultStore(max_items=2)
    store.save(_record(1))
    store.save(_record(2))
    store.save(_record(1))  # refreshes record 1
    store.save(_record(3))  # evicts the oldest, which is now record 2

    assert store.get(_record(1).analysis_id) is not None
    assert store.get(_record(2).analysis_id) is None
    assert store.get(_record(3).analysis_id) is not None


def test_records_expire_after_the_ttl():
    clock = FakeClock()
    store = InMemoryResultStore(ttl_seconds=60, clock=clock)
    store.save(_record(1))

    clock.advance(59)
    assert store.get(_record(1).analysis_id) is not None

    clock.advance(1)
    assert store.get(_record(1).analysis_id) is None
    assert len(store) == 0


def test_only_expired_records_are_removed():
    clock = FakeClock()
    store = InMemoryResultStore(ttl_seconds=60, clock=clock)
    store.save(_record(1))
    clock.advance(40)
    store.save(_record(2))
    clock.advance(30)  # record 1 is 70s old, record 2 is 30s old

    assert store.get(_record(1).analysis_id) is None
    assert store.get(_record(2).analysis_id) is not None


def test_expired_records_do_not_count_towards_the_limit():
    clock = FakeClock()
    store = InMemoryResultStore(max_items=2, ttl_seconds=10, clock=clock)
    store.save(_record(1))
    store.save(_record(2))
    clock.advance(11)
    store.save(_record(3))

    assert len(store) == 1
    assert store.get(_record(3).analysis_id) is not None


@pytest.mark.parametrize("kwargs", [{"max_items": 0}, {"max_items": -1},
                                    {"ttl_seconds": 0}, {"ttl_seconds": -5}])
def test_invalid_limits_are_rejected(kwargs):
    with pytest.raises(ValueError):
        InMemoryResultStore(**kwargs)


def test_create_store_uses_the_settings():
    store = create_store(Settings(store_max_items=2, store_ttl_seconds=30))
    for n in range(1, 4):
        store.save(_record(n))

    assert len(store) == 2


def test_stores_real_analysis_records():
    store = InMemoryResultStore()
    record = analyze_upload(b"[ 1.0] Bluetooth: hci0: command 0x0c03 tx timeout\n", "x.log")

    store.save(record)

    assert store.get(record.analysis_id).result["findings"][0]["rule"] == "hci_command_timeout"


def test_concurrent_use_is_safe():
    store = InMemoryResultStore(max_items=50)
    errors = []

    def worker(offset):
        try:
            for i in range(200):
                record = _record(offset * 1000 + i)
                store.save(record)
                found = store.get(record.analysis_id)
                assert found is None or found.analysis_id == record.analysis_id
                len(store)
        except Exception as exc:  # noqa: BLE001 - report any failure from a thread
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(store) <= 50
