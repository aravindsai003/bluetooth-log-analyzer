"""Where finished analyses are kept so they can be fetched by ID.

The API depends only on the small :class:`ResultStore` interface. Two
implementations exist: the in-memory store here (the default) and
:class:`src.file_store.FileResultStore`, chosen with ``BTLA_STORE_DIR``.

What is stored: the masked result and the masked Markdown report. The raw
uploaded log is never stored.
"""

import threading
import time
from collections import OrderedDict
from typing import Callable, Optional, Protocol, Tuple

from src.config import ConfigError, Settings
from src.file_store import FileResultStore, StoreError
from src.service import AnalysisRecord


class ResultStore(Protocol):
    """The operations the API needs from a result store."""

    def save(self, record: AnalysisRecord) -> None:
        """Keep a record, replacing any record with the same ID."""

    def get(self, analysis_id: str) -> Optional[AnalysisRecord]:
        """Return the record, or None if it is unknown or has expired."""


class InMemoryResultStore:
    """A bounded, thread-safe store that lives in process memory.

    * At most ``max_items`` records are kept; saving more drops the oldest.
    * A record disappears ``ttl_seconds`` after it was saved.
    * Everything is lost when the process restarts.

    Args:
        max_items: Maximum number of records (at least 1).
        ttl_seconds: Lifetime of a record in seconds (greater than 0).
        clock: Function returning the current time in seconds; replaceable
            in tests.
    """

    def __init__(
        self,
        max_items: int = 100,
        ttl_seconds: float = 3600,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_items < 1:
            raise ValueError("max_items must be at least 1")
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be greater than 0")
        self._max_items = max_items
        self._ttl = ttl_seconds
        self._clock = clock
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

    def __len__(self) -> int:
        with self._lock:
            self._purge_expired()
            return len(self._items)


def create_store(settings: Settings) -> ResultStore:
    """Build the store the settings ask for.

    With ``store_dir`` set (``BTLA_STORE_DIR``) results are kept in files and
    survive a restart; otherwise they live in memory only.

    Raises:
        ConfigError: If the results folder cannot be used.
    """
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
