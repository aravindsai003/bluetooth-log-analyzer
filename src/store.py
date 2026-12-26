"""Where finished analyses are kept so they can be fetched by ID.

The API depends only on the small :class:`ResultStore` interface
(``src.storage.base.AnalysisRepository``: save, get, list, delete). Three
implementations exist, chosen by :func:`create_store`:

* :class:`src.storage.sqlite_repository.SqliteAnalysisRepository`, a database
  that survives restarts and keeps history (``BTLA_DB_PATH``);
* :class:`src.file_store.FileResultStore`, one JSON file per analysis
  (``BTLA_STORE_DIR``);
* the in-memory store here, the default of the library and of plain ``uvicorn``.

What is stored: the masked result and the masked Markdown report. The raw
uploaded log is never stored.
"""

import threading
import time
from collections import OrderedDict
from typing import Callable, Optional, Tuple

from src.config import ConfigError, Settings
from src.file_store import FileResultStore, StoreError
from src.service import AnalysisRecord
from src.storage.base import (
    AnalysisRepository,
    ResultPage,
    StorageError,
    listed_from_record,
)
from src.storage.sqlite_repository import SqliteAnalysisRepository

# The operations the API needs from any store; defined in src/storage/base.py.
ResultStore = AnalysisRepository


class InMemoryResultStore:
    """A bounded, thread-safe store that lives in process memory.

    * At most ``max_items`` records are kept; saving more drops the oldest.
    * A record disappears ``ttl_seconds`` after it was saved.
    * Everything is lost when the process restarts.

    Args:
        max_items: Maximum number of records (at least 1).
        ttl_seconds: Lifetime of a record in seconds (greater than 0).
        clock: Function returning a steadily increasing time in seconds, used
            for expiry; replaceable in tests.
        wall_clock: Function returning the Unix time in seconds, used only to
            tell clients when a record expires (``expires_at``).
    """

    def __init__(
        self,
        max_items: int = 100,
        ttl_seconds: float = 3600,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        if max_items < 1:
            raise ValueError("max_items must be at least 1")
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be greater than 0")
        self._max_items = max_items
        self._ttl = ttl_seconds
        self._clock = clock
        self._wall_clock = wall_clock
        self._items: "OrderedDict[str, Tuple[float, AnalysisRecord]]" = OrderedDict()
        self._lock = threading.Lock()

    def _purge_expired(self) -> None:
        """Drop expired records. Must be called with the lock held."""
        now = self._clock()
        # The dict is ordered by save time, so expired records come first.
        while self._items:
            oldest_id, (saved_at, _) = next(iter(self._items.items()))
            if now - saved_at < self._ttl:
                break
            del self._items[oldest_id]

    def save(self, record: AnalysisRecord) -> None:
        with self._lock:
            self._purge_expired()
            self._items.pop(record.analysis_id, None)  # re-saving moves it to the end
            self._items[record.analysis_id] = (self._clock(), record)
            while len(self._items) > self._max_items:
                self._items.popitem(last=False)

    def get(self, analysis_id: str) -> Optional[AnalysisRecord]:
        with self._lock:
            self._purge_expired()
            entry = self._items.get(analysis_id)
            return entry[1] if entry else None

    def list(self, limit: int, offset: int) -> ResultPage:
        """Return one page of summaries (newest first) and the total count.

        Raises:
            ValueError: If ``limit`` is below 1 or ``offset`` below 0.
        """
        if limit < 1 or offset < 0:
            raise ValueError("limit must be at least 1 and offset at least 0")
        with self._lock:
            self._purge_expired()
            now = self._clock()
            wall_now = self._wall_clock()
            newest_first = tuple(reversed(self._items.values()))
            items = [
                # the Unix time at which the record was saved, from its age
                listed_from_record(record, wall_now - (now - saved_at), self._ttl)
                for saved_at, record in newest_first[offset:offset + limit]
            ]
            return ResultPage(items=items, total=len(newest_first))

    def delete(self, analysis_id: str) -> bool:
        """Remove a record. False if it was unknown, expired or already deleted."""
        with self._lock:
            self._purge_expired()
            return self._items.pop(analysis_id, None) is not None

    def __len__(self) -> int:
        with self._lock:
            self._purge_expired()
            return len(self._items)


def create_store(settings: Settings) -> ResultStore:
    """Build the store the settings ask for.

    ``db_path`` (``BTLA_DB_PATH``) selects the SQLite database. Otherwise
    ``store_dir`` (``BTLA_STORE_DIR``) selects files. Otherwise results live in
    memory only and are lost on restart.

    Raises:
        ConfigError: If the database file or the results folder cannot be used.
    """
    if settings.db_path is not None:
        try:
            return SqliteAnalysisRepository(
                settings.db_path,
                max_items=settings.store_max_items,
                ttl_seconds=settings.store_ttl_seconds,
                # 0 switches a limit off.
                user_quota_bytes=settings.user_quota_bytes or None,
                storage_budget_bytes=settings.storage_budget_bytes or None,
                min_free_disk_bytes=settings.min_free_disk_bytes or None,
            )
        except StorageError as exc:
            raise ConfigError(f"BTLA_DB_PATH: {exc}") from exc
    if settings.store_dir is not None:
        try:
            return FileResultStore(
                settings.store_dir,
                max_items=settings.store_max_items,
                ttl_seconds=settings.store_ttl_seconds,
            )
        except StoreError as exc:
            raise ConfigError(f"BTLA_STORE_DIR: {exc}") from exc
    return InMemoryResultStore(
        max_items=settings.store_max_items,
        ttl_seconds=settings.store_ttl_seconds,
    )
