"""The mail dispatcher: bounded concurrency, bounded backlog, no lost slots, finished at exit."""

import logging
import threading

import pytest

from src.web.maildispatch import MailDispatcher


def wait_for(predicate, seconds=5):
    import time
    deadline = time.time() + seconds
    while not predicate() and time.time() < deadline:
        time.sleep(0.005)
    return predicate()


def test_jobs_run_off_the_calling_thread():
    done = threading.Event()
    names = []
    dispatch = MailDispatcher(workers=2, max_pending=4)

    dispatch(lambda: (names.append(threading.current_thread().name), done.set()))

    assert done.wait(5) and names[0].startswith("btla-mail") and names[0] != threading.current_thread().name


def test_no_more_than_the_worker_count_run_at_once_and_a_burst_beyond_the_backlog_is_dropped(caplog):
    release = threading.Event()
    running, peak, finished, idents = [0], [0], [], set()
    lock = threading.Lock()

    def job(n):
        def run():
            with lock:
                running[0] += 1
                idents.add(threading.get_ident())
                peak[0] = max(peak[0], running[0])
            release.wait(5)
            with lock:
                running[0] -= 1
                finished.append(n)
        return run

    dispatch = MailDispatcher(workers=2, max_pending=5)
    with caplog.at_level(logging.ERROR, logger="btla.web"):
        for n in range(50):  # a burst of 50 reset requests while the mail server stalls
            dispatch(job(n))
        assert wait_for(lambda: running[0] == 2)
        release.set()
        assert wait_for(lambda: len(finished) == 5)

    assert peak[0] == 2 and len(idents) <= 2  # never more than the workers, however big the burst
    assert sorted(finished) == [0, 1, 2, 3, 4]  # the first five were kept, the other 45 dropped
    assert sum("dropped" in r.getMessage() for r in caplog.records) == 45
    assert all("@" not in r.getMessage() for r in caplog.records)  # counts only


def test_slots_come_back_after_success_and_after_a_job_that_raises(caplog):
    dispatch = MailDispatcher(workers=1, max_pending=1)
    results = []

    for i in range(5):  # a leaked slot would drop everything after the first
        done = threading.Event()
        if i % 2:
            dispatch(lambda: (_ for _ in ()).throw(RuntimeError("secret detail")))
            assert wait_for(lambda: dispatch._slots.acquire(blocking=False) and (dispatch._slots.release() or True))
        else:
            dispatch(lambda: (results.append(1), done.set()))
            assert done.wait(5)
            assert wait_for(lambda: dispatch._slots.acquire(blocking=False) and (dispatch._slots.release() or True))

    assert len(results) == 3


def test_a_failing_job_is_logged_by_class_name_only_and_the_worker_survives(caplog):
    dispatch = MailDispatcher(workers=1, max_pending=2)
    after = threading.Event()

    with caplog.at_level(logging.ERROR, logger="btla.web"):
        dispatch(lambda: (_ for _ in ()).throw(ValueError("alice@example.com SECRET-CODE")))
        dispatch(after.set)
        assert after.wait(5)

    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "ValueError" in text and "SECRET-CODE" not in text and "alice@example.com" not in text


def test_after_shutdown_a_job_is_dropped_and_the_slot_is_given_back(caplog):
    dispatch = MailDispatcher(workers=1, max_pending=1)
    dispatch._pool.shutdown(wait=True)

    with caplog.at_level(logging.ERROR, logger="btla.web"):
        dispatch(lambda: None)
        dispatch(lambda: None)  # still reaches the pool (not "full"): the slot was returned

    assert sum("shutting down" in r.getMessage() for r in caplog.records) == 2


def test_the_workers_are_not_daemons_so_accepted_emails_finish_at_exit():
    seen = []
    done = threading.Event()
    dispatch = MailDispatcher(workers=1, max_pending=1)

    dispatch(lambda: (seen.append(threading.current_thread().daemon), done.set()))

    assert done.wait(5) and seen == [False]


def test_bad_sizes_are_refused():
    with pytest.raises(ValueError):
        MailDispatcher(workers=0)
    with pytest.raises(ValueError):
        MailDispatcher(workers=4, max_pending=3)
