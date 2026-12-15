"""A result store that keeps analyses on disk, so they survive a restart.

It follows the same small interface as :class:`src.store.InMemoryResultStore`
(``save``, ``get``, ``list`` and ``delete``), so the API does not know which one
it is using. It is
opt-in: set ``BTLA_STORE_DIR`` to a folder.

What is written: one JSON file per analysis, holding the result and the
Markdown report exactly as the API serves them (masked unless the upload asked
for ``redact=false``). The raw uploaded log is never written.

How it works:

* One file per analysis, named ``<analysis_id>.json``. IDs are validated before
  they are used in a path, so a request can never reach outside the folder.
* A file is written to a temporary name and then renamed into place, so a
  reader never sees a half-written file, even after a crash.
* A record's age is the file's modification time. That avoids reading every
  file just to decide what to delete.
* Records older than ``ttl_seconds`` are removed, and when more than
  ``max_items`` exist the oldest are removed.
* A corrupt or unreadable file is treated as "not found" and removed.
* Files are created readable by the owner only (mode 0600) in a folder that is
  private to the owner (mode 0700) when this store creates it.

Not covered: several server processes sharing one folder are tolerated (writes
are atomic and deletes ignore races) but not coordinated, so limits are
approximate in that setup.
"""

import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Callable, Optional, Union

from src.service import AnalysisRecord, is_valid_analysis_id
from src.storage.base import ResultPage, listed_from_record

_FORMAT = 1
_RECORD_NAME_RE = re.compile(r"^[0-9a-f]{32}\.json\Z")
_TEMP_NAME_RE = re.compile(r"^\.[0-9a-f]{32}\.[0-9a-f]{8}\.tmp\Z")


class StoreError(Exception):
    """Raised when the storage folder cannot be used."""


class FileResultStore:
    """A bounded, thread-safe store that keeps one JSON file per analysis.

    Args:
        directory: Folder for the files. It is created if it does not exist.
        max_items: Maximum number of records (at least 1).
        ttl_seconds: Lifetime of a record in seconds (greater than 0).
        clock: Function returning the current time in seconds since the epoch;
            replaceable in tests.

    Raises:
        ValueError: If ``max_items`` or ``ttl_seconds`` is out of range.
        StoreError: If the folder cannot be created or written to.
    """

    def __init__(
        self,
        directory: Union[str, "os.PathLike[str]"],
        max_items: int = 100,
        ttl_seconds: float = 3600,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if max_items < 1:
            raise ValueError("max_items must be at least 1")
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be greater than 0")
        self._dir = Path(directory)
        self._max_items = max_items
        self._ttl = ttl_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._prepare_directory()

    @property
    def directory(self) -> Path:
        return self._dir

    def _prepare_directory(self) -> None:
        try:
            self._dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        except OSError as exc:
            raise StoreError(f"cannot create the results folder {str(self._dir)!r}: {exc.strerror or exc}") from exc
        if not self._dir.is_dir():
            raise StoreError(f"the results path {str(self._dir)!r} is not a folder")
        if not os.access(self._dir, os.R_OK | os.W_OK | os.X_OK):
            raise StoreError(f"the results folder {str(self._dir)!r} is not readable and writable")

    # --- the store interface -------------------------------------------------

    def save(self, record: AnalysisRecord) -> None:
        """Write a record to disk, replacing any record with the same ID.

        Raises:
            ValueError: If the record's ID is not a valid analysis ID.
            OSError: If the file cannot be written.
        """
        if not is_valid_analysis_id(record.analysis_id):
            raise ValueError("invalid analysis ID")
        payload = json.dumps(
            {
                "format": _FORMAT,
                "analysis_id": record.analysis_id,
                "created_at": record.created_at,
                "result": record.result,
                "report_markdown": record.report_markdown,
                "report_filename": record.report_filename,
            },
            ensure_ascii=False,
        ).encode("utf-8")
        with self._lock:
            now = self._clock()
            temp = self._dir / f".{record.analysis_id}.{os.urandom(4).hex()}.tmp"
            try:
                fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as handle:
                    handle.write(payload)
                os.utime(temp, (now, now))
                os.replace(temp, self._path(record.analysis_id))
            except BaseException:
                self._remove(temp)
                raise
            self._prune(now)

    def get(self, analysis_id: str) -> Optional[AnalysisRecord]:
        """Return the record, or None if it is unknown, expired or unreadable."""
        if not is_valid_analysis_id(analysis_id):
            return None
        path = self._path(analysis_id)
        with self._lock:
            now = self._clock()
            try:
                saved_at = path.stat().st_mtime
            except OSError:
                return None
            if now - saved_at >= self._ttl:
                self._remove(path)
                return None
            record = self._read(path, analysis_id)
            if record is None:
                self._remove(path)  # corrupt: do not keep failing on it
            return record

    def list(self, limit: int, offset: int) -> ResultPage:
        """Return one page of summaries (newest first) and the total count.

        Only the files of the requested page are read.

        Raises:
            ValueError: If ``limit`` is below 1 or ``offset`` below 0.
        """
        if limit < 1 or offset < 0:
            raise ValueError("limit must be at least 1 and offset at least 0")
        with self._lock:
            self._prune(self._clock())
            files = sorted(self._record_files(), key=lambda item: (item[1], item[0].name), reverse=True)
            items = []
            unreadable = 0
            for path, saved_at in files[offset:offset + limit]:
                record = self._read(path, path.stem)
                if record is None:
                    self._remove(path)  # corrupt: not part of the history
                    unreadable += 1
                    continue
                items.append(listed_from_record(record, saved_at, self._ttl))
            return ResultPage(items=items, total=len(files) - unreadable)

    def delete(self, analysis_id: str) -> bool:
        """Remove a record. False if it was unknown, expired or already deleted.

        Raises:
            OSError: If the file exists but cannot be removed.
        """
        if not is_valid_analysis_id(analysis_id):
            return False
        path = self._path(analysis_id)
        with self._lock:
            try:
                saved_at = path.stat().st_mtime
            except OSError:
                return False
            expired = self._clock() - saved_at >= self._ttl
            try:
                path.unlink()
            except FileNotFoundError:
                return False
            return not expired

    def __len__(self) -> int:
        with self._lock:
            self._prune(self._clock())
            return sum(1 for _ in self._record_files())

    # --- internals -----------------------------------------------------------

    def _path(self, analysis_id: str) -> Path:
        return self._dir / f"{analysis_id}.json"

    @staticmethod
    def _remove(path: Path) -> None:
        try:
            path.unlink()
        except OSError:
            pass  # already gone, or not ours to remove: either way, nothing to do

    @staticmethod
    def _read(path: Path, analysis_id: str) -> Optional[AnalysisRecord]:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict) or data.get("format") != _FORMAT:
            return None
        if data.get("analysis_id") != analysis_id:
            return None
        result = data.get("result")
        report = data.get("report_markdown")
        created_at = data.get("created_at")
        filename = data.get("report_filename")
        if not (
            isinstance(result, dict)
            and isinstance(report, str)
            and isinstance(created_at, str)
            and isinstance(filename, str)
        ):
            return None
        return AnalysisRecord(
            analysis_id=analysis_id,
            created_at=created_at,
            result=result,
            report_markdown=report,
            report_filename=filename,
        )

    def _record_files(self):
        """Yield (path, modification time) for every record file, ignoring other files."""
        try:
            names = os.listdir(self._dir)
        except OSError:
            return
        for name in names:
            if not _RECORD_NAME_RE.match(name):
                continue
            path = self._dir / name
            try:
                yield path, path.stat().st_mtime
            except OSError:
                continue  # removed by someone else in the meantime

    def _prune(self, now: float) -> None:
        """Remove expired records, leftover temp files and the oldest surplus records.

        Must be called with the lock held.
        """
        try:
            names = os.listdir(self._dir)
        except OSError:
            return
        for name in names:
            if _TEMP_NAME_RE.match(name):
                path = self._dir / name
                try:
                    if now - path.stat().st_mtime >= self._ttl:
                        self._remove(path)  # left behind by a crashed write
                except OSError:
                    continue
        live = []
        for path, saved_at in self._record_files():
            if now - saved_at >= self._ttl:
                self._remove(path)
            else:
                live.append((saved_at, path.name, path))
        live.sort()
        for _, _, path in live[: max(0, len(live) - self._max_items)]:
            self._remove(path)
