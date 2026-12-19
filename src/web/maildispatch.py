"""Runs password-reset email jobs off the request path, with bounded resources.

A slow mail server must not make the answer to a reset request depend on whether the address
exists, so sending happens on worker threads. Two bounds keep a burst of requests (or a stalled
mail server) from using up the process:

* at most ``workers`` emails are being sent at once, and
* at most ``max_pending`` emails may be waiting or in progress. A request over that is dropped:
  the answer to the caller is unchanged (it never reveals whether an address has an account), the
  drop is logged once per event with a count only, and the code in the dropped email is never
  used, so nothing is lost but that one message.

Worker threads are not daemons: when the process exits normally, emails already accepted are
delivered first (each is bounded by ``BTLA_SMTP_TIMEOUT_SECONDS``). A crash or ``kill -9`` can
still lose emails that were queued.
"""

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

logger = logging.getLogger("btla.web")

DEFAULT_WORKERS = 4
DEFAULT_MAX_PENDING = 100


class MailDispatcher:
    """Callable taking a no-argument job; the job runs on a worker thread, or is dropped if full."""

    def __init__(self, workers: int = DEFAULT_WORKERS, max_pending: int = DEFAULT_MAX_PENDING) -> None:
        if workers < 1 or max_pending < workers:
            raise ValueError("need workers >= 1 and max_pending >= workers")
        self._max_pending = max_pending
        self._slots = threading.BoundedSemaphore(max_pending)
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="btla-mail")

    def __call__(self, job: Callable[[], None]) -> None:
        if not self._slots.acquire(blocking=False):
            logger.error("Password reset email dropped: %d emails are already waiting to be sent",
                         self._max_pending)
            return

        def run() -> None:
            try:
                job()
            except Exception as exc:  # noqa: BLE001  (a job logs its own failures; never kill a worker)
                logger.error("Password reset email job failed: %s", type(exc).__name__)
            finally:
                self._slots.release()

        try:
            self._pool.submit(run)
        except RuntimeError:  # the pool was shut down: the process is exiting
            self._slots.release()
            logger.error("Password reset email dropped: the server is shutting down")
