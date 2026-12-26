"""Keep analyses in a SQLite database, so history survives restarts.

This is the only module (with ``sqlite_migrations.py``) that contains SQL. It
implements :class:`src.storage.base.AnalysisRepository`; a PostgreSQL version
would be a sibling module with the same four public methods.

What it guarantees:

* **Atomic saves.** One write transaction does everything for a save: purge
  expired rows, replace any row with the same ID, insert the analysis and its
  findings, evict the oldest rows beyond the limit. All of it happens, or none.
* **Newest first, always.** Each save gets a strictly later ``saved_at_ms``
  than every stored row, so order is the order of saving even if the clock
  stands still or moves back.
* **Complete deletes.** Deleting an analysis removes its findings (foreign key
  with ``ON DELETE CASCADE``), result and report in one statement.
* **Safe connections.** Every operation opens its own connection, turns
  ``foreign_keys`` on, waits for locks (``busy_timeout``) and closes the
  connection again, so FastAPI's worker threads and several server processes
  can share one file.
* **Private files.** A folder this class creates gets mode 0700 and the
  database file 0600 (where the platform supports it); SQLite gives the
  ``-wal`` and ``-shm`` side files the same mode as the database.

The raw uploaded log is never stored: a record only holds the result the API
returns and the Markdown report. With ``redact=false`` those contain MAC
addresses, so the database can too; see the security notes in the README.
"""

import json
import os
import shutil
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator, List, Optional, Union

from src.service import AnalysisRecord, is_valid_analysis_id
from src.storage.accounting import stored_bytes as count_stored_bytes
from src.storage.base import (
    SCOPE_DISK,
    SCOPE_SERVER,
    SCOPE_USER,
    StorageFullError,
    ListedAnalysis,
    ResultPage,
    StorageError,
    facts_from_record,
    format_utc,
)
from src.storage.sqlite_migrations import apply_migrations

DEFAULT_MAX_ITEMS = 1000
DEFAULT_TTL_SECONDS = 30 * 24 * 3600

_BUSY_TIMEOUT_SECONDS = 5.0


class SqliteAnalysisRepository:
    """A bounded, expiring store of analyses in one SQLite file.

    Args:
        path: The database file. Its folder is created if missing. ``~`` is
            expanded. ``:memory:`` is refused: every operation uses its own
            connection, so an in-memory database would be empty each time.
        max_items: Maximum number of analyses kept (at least 1); saving more
            removes the oldest.
        ttl_seconds: How long an analysis is kept, counted from saving.
        clock: Function returning the current Unix time in seconds; replaceable
            in tests.
        purge_on_open: Delete expired analyses when the database is opened (default). Only the
            process that serves this database, with the retention that was configured for it,
            should do that. A maintenance program (such as ``python -m src.auth``) must pass
            ``False``: it knows nothing about the server's retention, and with a different one it
            would delete analyses the server still serves. Opening then only applies schema
            upgrades, so it deletes nothing.
        user_quota_bytes: The most one user's analyses may count (see ``accounting.py`` for what
            counts). ``None``: no limit. A save that would pass it raises ``StorageFullError``.
        storage_budget_bytes: The same, for all analyses together (including ones without an
            owner). ``None``: no limit.
        min_free_disk_bytes: A save is refused when it would leave less than this much free disk
            space where the database lives. ``None``: not checked.
        free_disk_bytes: Returns the free disk space in bytes; replaceable in tests. Default:
            the free space of the database's folder.

    The three limits are checked inside the same write transaction that stores the analysis,
    after expired analyses are purged and after a replaced analysis of the same ID is removed, so
    two uploads at the same moment cannot both pass a check that only one of them fits. A refused
    save changes nothing (the transaction is rolled back).

    Raises:
        ValueError: If ``max_items`` or ``ttl_seconds`` is out of range.
        StorageError: If the file cannot be created or opened, is damaged, is
            a database of something else, or is from a newer program version.
    """

    def __init__(
        self,
        path: Union[str, "os.PathLike[str]"],
        max_items: int = DEFAULT_MAX_ITEMS,
        ttl_seconds: float = DEFAULT_TTL_SECONDS,
        clock: Callable[[], float] = time.time,
        purge_on_open: bool = True,
        user_quota_bytes: Optional[int] = None,
        storage_budget_bytes: Optional[int] = None,
        min_free_disk_bytes: Optional[int] = None,
        free_disk_bytes: Optional[Callable[[], int]] = None,
    ) -> None:
        if max_items < 1:
            raise ValueError("max_items must be at least 1")
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be greater than 0")
        if str(path) == ":memory:":
            raise StorageError(
                "an in-memory SQLite database cannot be used here; leave the database path "
                "unset to keep results in memory"
            )
        try:
            self._path = Path(path).expanduser()
        except RuntimeError as exc:  # "~" used but no home directory can be found
            raise StorageError(f"cannot work out the home directory for {str(path)!r}") from exc
        self._max_items = max_items
        self._ttl_ms = int(ttl_seconds * 1000)
        self._ttl_seconds = ttl_seconds
        self._clock = clock
        self._purge_on_open = purge_on_open
        self._user_quota = user_quota_bytes
        self._budget = storage_budget_bytes
        self._min_free = min_free_disk_bytes
        self._free_disk = free_disk_bytes or self._default_free_disk
        self._prepare_files()
        self._initialise()

    @property
    def path(self) -> Path:
        return self._path

    # --- the repository interface --------------------------------------------

    def save(self, record: AnalysisRecord, owner_id: Optional[str] = None) -> None:
        """Store a record atomically, replacing any record with the same ID.

        With ``owner_id`` the analysis belongs to that user: only that user's own record with the
        same ID is replaced (never another user's), and the oldest-first eviction counts only that
        user's analyses, so one user cannot push another user's history out.

        Raises:
            ValueError: If the record's ID is not a valid analysis ID.
            StorageError: If the database could not be written. Nothing is
                stored in that case.
        """
        if not is_valid_analysis_id(record.analysis_id):
            raise ValueError("invalid analysis ID")
        facts = facts_from_record(record)
        result_json = json.dumps(record.result)
        finding_rows = [
            (
                record.analysis_id, f.position, f.rule, f.title, f.category, f.severity,
                f.occurrences, f.advice, f.first_seen, f.last_seen,
            )
            for f in facts.findings
        ]

        def work(conn: sqlite3.Connection) -> None:
            # What this analysis counts against a quota (not the upload size). Worked out before
            # the transaction opens, so a value that cannot be stored fails as before: a
            # UnicodeError becomes a StorageError in _run.
            counted = count_stored_bytes(
                result_json, record.report_markdown, record.report_filename, facts.source,
                facts.findings,
            )
            with self._write(conn):
                now_ms = self._now_ms()
                self._purge_expired(conn, now_ms)
                newest = conn.execute("SELECT MAX(saved_at_ms) FROM analyses").fetchone()[0]
                saved_ms = now_ms if newest is None or now_ms > newest else newest + 1
                if owner_id is None:
                    conn.execute("DELETE FROM analyses WHERE analysis_id = ?", (record.analysis_id,))
                else:
                    conn.execute(
                        "DELETE FROM analyses WHERE analysis_id = ? AND owner_id = ?",
                        (record.analysis_id, owner_id),
                    )
                self._enforce_limits(conn, owner_id, counted)
                conn.execute(
                    "INSERT INTO analyses (analysis_id, saved_at_ms, created_at, schema_version, "
                    "source_name, redacted, size_bytes, total_entries, error_count, warning_count, "
                    "info_count, finding_count, first_timestamp, last_timestamp, result_json, "
                    "report_filename, report_markdown, owner_id, stored_bytes) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        record.analysis_id, saved_ms, record.created_at, facts.schema_version,
                        facts.source, 1 if facts.redacted else 0, facts.size_bytes,
                        facts.total_entries, facts.severity_counts["ERROR"],
                        facts.severity_counts["WARNING"], facts.severity_counts["INFO"],
                        facts.finding_count, facts.first_timestamp, facts.last_timestamp,
                        result_json, record.report_filename, record.report_markdown, owner_id,
                        counted,
                    ),
                )
                conn.executemany(
                    "INSERT INTO findings (analysis_id, position, rule, title, category, severity, "
                    "occurrences, advice, first_seen, last_seen) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    finding_rows,
                )
                self._evict_surplus(conn, owner_id)

        self._run("save the analysis", work)

    def get(self, analysis_id: str, owner_id: Optional[str] = None) -> Optional[AnalysisRecord]:
        """Return the record, or None if it is unknown, expired, deleted or unreadable.

        With ``owner_id`` only that user's own analysis is returned: another user's analysis is
        None, exactly like an unknown ID.
        """
        if not is_valid_analysis_id(analysis_id):
            return None
        cutoff = self._cutoff_ms()

        def read(conn: sqlite3.Connection) -> Optional[sqlite3.Row]:
            sql = (
                "SELECT created_at, result_json, report_filename, report_markdown "
                "FROM analyses WHERE analysis_id = ? AND saved_at_ms > ?"
            )
            args: tuple = (analysis_id, cutoff)
            if owner_id is not None:
                sql += " AND owner_id = ?"
                args += (owner_id,)
            return conn.execute(sql, args).fetchone()

        row = self._run("read the analysis", read)
        if row is None:
            return None
        record = _record_from_row(analysis_id, row)
        if record is None:
            # A row that cannot be read back is useless; remove it so it stops failing.
            self.delete(analysis_id, owner_id)
        return record

    def list(self, limit: int, offset: int, owner_id: Optional[str] = None) -> ResultPage:
        """Return one page of summaries (newest first) and the total count.

        With ``owner_id`` only that user's analyses are listed and counted.

        Raises:
            ValueError: If ``limit`` is below 1 or ``offset`` below 0.
        """
        if limit < 1 or offset < 0:
            raise ValueError("limit must be at least 1 and offset at least 0")
        cutoff = self._cutoff_ms()

        def read(conn: sqlite3.Connection) -> ResultPage:
            conn.execute("BEGIN")  # one snapshot for the count and the rows
            if owner_id is None:
                count_sql, list_sql, scope = _SQL_COUNT_ALL, _SQL_LIST_ALL, (cutoff,)
            else:
                count_sql, list_sql, scope = _SQL_COUNT_OWNED, _SQL_LIST_OWNED, (cutoff, owner_id)
            try:
                total = conn.execute(count_sql, scope).fetchone()[0]
                rows = conn.execute(list_sql, scope + (limit, offset)).fetchall()
            finally:
                conn.execute("COMMIT")
            items = [
                ListedAnalysis(
                    analysis_id=r[0],
                    source=r[3],
                    generated_at=r[2],
                    expires_at=format_utc(r[1] / 1000 + self._ttl_seconds),
                    redacted=bool(r[4]),
                    total_entries=r[5],
                    severity_counts={"ERROR": r[6], "WARNING": r[7], "INFO": r[8]},
                    finding_count=r[9],
                    report_filename=r[10],
                )
                for r in rows
            ]
            return ResultPage(items=items, total=total)

        return self._run("list the analyses", read)

    def delete(self, analysis_id: str, owner_id: Optional[str] = None) -> bool:
        """Remove an analysis, its findings and its report.

        With ``owner_id`` only that user's own analysis can be removed; another user's is
        reported as not found.

        Returns:
            True if it existed and was removed; False if it was unknown,
            malformed, expired or already deleted.
        """
        if not is_valid_analysis_id(analysis_id):
            return False

        def work(conn: sqlite3.Connection) -> bool:
            with self._write(conn):
                self._purge_expired(conn, self._now_ms())  # an expired row counts as gone
                if owner_id is None:
                    cursor = conn.execute(
                        "DELETE FROM analyses WHERE analysis_id = ?", (analysis_id,))
                else:
                    cursor = conn.execute(
                        "DELETE FROM analyses WHERE analysis_id = ? AND owner_id = ?",
                        (analysis_id, owner_id),
                    )
                return cursor.rowcount > 0

        return self._run("delete the analysis", work)

    def __len__(self) -> int:
        cutoff = self._cutoff_ms()
        return self._run(
            "count the analyses",
            lambda conn: conn.execute(
                "SELECT COUNT(*) FROM analyses WHERE saved_at_ms > ?", (cutoff,)
            ).fetchone()[0],
        )

    # --- shared with the accounts repository (same file, same connection rules) ----------
    def run(self, action: str, work: Callable[[sqlite3.Connection], Any]) -> Any:
        """Run ``work`` on a fresh, correctly configured connection (see ``_run``)."""
        return self._run(action, work)

    @staticmethod
    def write(conn: sqlite3.Connection):
        """Context manager for one write transaction (see ``_write``)."""
        return SqliteAnalysisRepository._write(conn)

    def expiry_cutoff_ms(self) -> int:
        """Analyses saved at or before this moment (Unix ms) are expired and no longer served."""
        return self._cutoff_ms()

    @property
    def clock(self) -> Callable[[], float]:
        return self._clock

    # --- setup ---------------------------------------------------------------

    def _prepare_files(self) -> None:
        folder = self._path.parent
        existed = folder.exists()
        try:
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            if not folder.is_dir():
                raise StorageError(f"{str(folder)!r} is not a folder")
            if not existed:
                _restrict(folder, 0o700)  # only a folder we made; never touch an existing one
            if self._path.exists() and not self._path.is_file():
                raise StorageError(f"{str(self._path)!r} is not a file")
            os.close(os.open(self._path, os.O_RDWR | os.O_CREAT, 0o600))
        except OSError as exc:
            raise StorageError(
                f"cannot create the database file {str(self._path)!r}: {exc.strerror or exc}"
            ) from exc
        _restrict(self._path, 0o600)

    def _initialise(self) -> None:
        def work(conn: sqlite3.Connection) -> None:
            conn.execute("PRAGMA journal_mode = WAL")  # persistent; readers do not block the writer
            apply_migrations(conn, format_utc(self._clock()))
            if self._purge_on_open:
                with self._write(conn):
                    self._purge_expired(conn, self._now_ms())

        try:
            self._run("open the database", work)
        except StorageError as exc:
            raise StorageError(f"{str(self._path)!r}: {exc}") from exc

    # --- connection handling -------------------------------------------------

    def _run(self, action: str, work: Callable[[sqlite3.Connection], Any]) -> Any:
        """Run ``work`` on a fresh connection and turn database errors into StorageError."""
        try:
            conn = sqlite3.connect(
                self._path, timeout=_BUSY_TIMEOUT_SECONDS, isolation_level=None
            )
        except sqlite3.Error as exc:
            raise StorageError(f"could not {action}: {exc}") from exc
        try:
            conn.execute("PRAGMA foreign_keys = ON")  # off by default in SQLite, per connection
            return work(conn)
        except StorageError:
            raise
        except sqlite3.OperationalError as exc:
            if _is_disk_full(exc):
                # The disk filled up under the write. The transaction was rolled back, so what was
                # stored before is untouched.
                raise StorageFullError(SCOPE_DISK) from exc
            raise StorageError(f"could not {action}: {exc}") from exc
        except (sqlite3.Error, UnicodeError, OverflowError) as exc:
            raise StorageError(f"could not {action}: {exc}") from exc
        finally:
            conn.close()

    @staticmethod
    @contextmanager
    def _write(conn: sqlite3.Connection) -> Iterator[None]:
        """One write transaction: commit if the block finishes, roll back if it raises."""
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")

    # --- storage limits ------------------------------------------------------

    def _default_free_disk(self) -> int:
        return shutil.disk_usage(self._path.parent).free

    def _enforce_limits(self, conn: sqlite3.Connection, owner_id: Optional[str], counted: int) -> None:
        """Refuse the save (StorageFullError) when it would pass a limit.

        Called inside the write transaction, before the new rows are inserted, so the sums see
        exactly what is stored now. ``counted`` is what the new analysis adds.
        """
        if self._user_quota is not None and owner_id is not None:
            used = conn.execute(
                "SELECT COALESCE(SUM(stored_bytes), 0) FROM analyses WHERE owner_id = ?", (owner_id,)
            ).fetchone()[0]
            if used + counted > self._user_quota:
                raise StorageFullError(SCOPE_USER)
        if self._budget is not None:
            used = conn.execute("SELECT COALESCE(SUM(stored_bytes), 0) FROM analyses").fetchone()[0]
            if used + counted > self._budget:
                raise StorageFullError(SCOPE_SERVER)
        if self._min_free is not None:
            try:
                free = self._free_disk()
            except OSError as exc:
                # Cannot tell how much room there is: do not write blind.
                raise StorageError(f"could not check the free disk space: {exc}") from exc
            if free - counted < self._min_free:
                raise StorageFullError(SCOPE_DISK)

    # --- retention -----------------------------------------------------------

    def _now_ms(self) -> int:
        return int(self._clock() * 1000)

    def _cutoff_ms(self) -> int:
        """Rows saved at or before this moment have expired."""
        return self._now_ms() - self._ttl_ms

    def _purge_expired(self, conn: sqlite3.Connection, now_ms: int) -> None:
        conn.execute("DELETE FROM analyses WHERE saved_at_ms <= ?", (now_ms - self._ttl_ms,))

    def _evict_surplus(self, conn: sqlite3.Connection, owner_id: Optional[str] = None) -> None:
        """Drop the oldest rows beyond ``max_items`` (of one user's, when ``owner_id`` is given)."""
        if owner_id is None:
            count_sql, oldest_sql, scope = _SQL_EVICT_COUNT_ALL, _SQL_EVICT_OLDEST_ALL, ()
        else:
            count_sql, oldest_sql, scope = (
                _SQL_EVICT_COUNT_OWNED, _SQL_EVICT_OLDEST_OWNED, (owner_id,))
        total = conn.execute(count_sql, scope).fetchone()[0]
        surplus = total - self._max_items
        if surplus <= 0:
            return
        oldest: List[tuple] = conn.execute(oldest_sql, scope + (surplus,)).fetchall()
        conn.executemany("DELETE FROM analyses WHERE analysis_id = ?", oldest)


def _is_disk_full(exc: sqlite3.OperationalError) -> bool:
    """True for SQLite's "database or disk is full" (SQLITE_FULL, 13)."""
    return getattr(exc, "sqlite_errorcode", None) == 13 or "disk is full" in str(exc).lower()


# Fixed SQL texts. Nothing from a request is ever placed into them: values travel only as bound
# parameters, and the "which user's rows" choice is made by picking one of these constants.
_LIST_COLUMNS = (
    "analysis_id, saved_at_ms, created_at, source_name, redacted, total_entries, error_count, "
    "warning_count, info_count, finding_count, report_filename"
)
_SQL_COUNT_ALL = "SELECT COUNT(*) FROM analyses WHERE saved_at_ms > ?"
_SQL_COUNT_OWNED = "SELECT COUNT(*) FROM analyses WHERE saved_at_ms > ? AND owner_id = ?"
_SQL_LIST_ALL = (
    "SELECT " + _LIST_COLUMNS + " FROM analyses WHERE saved_at_ms > ? "
    "ORDER BY saved_at_ms DESC, analysis_id DESC LIMIT ? OFFSET ?"
)
_SQL_LIST_OWNED = (
    "SELECT " + _LIST_COLUMNS + " FROM analyses WHERE saved_at_ms > ? AND owner_id = ? "
    "ORDER BY saved_at_ms DESC, analysis_id DESC LIMIT ? OFFSET ?"
)
_SQL_EVICT_COUNT_ALL = "SELECT COUNT(*) FROM analyses"
_SQL_EVICT_COUNT_OWNED = "SELECT COUNT(*) FROM analyses WHERE owner_id = ?"
_SQL_EVICT_OLDEST_ALL = "SELECT analysis_id FROM analyses ORDER BY saved_at_ms ASC, analysis_id ASC LIMIT ?"
_SQL_EVICT_OLDEST_OWNED = (
    "SELECT analysis_id FROM analyses WHERE owner_id = ? ORDER BY saved_at_ms ASC, analysis_id ASC LIMIT ?"
)


def _record_from_row(analysis_id: str, row: tuple) -> Optional[AnalysisRecord]:
    created_at, result_json, report_filename, report_markdown = row
    try:
        result = json.loads(result_json)
    except ValueError:
        return None
    if not (
        isinstance(result, dict)
        and isinstance(created_at, str)
        and isinstance(report_filename, str)
        and isinstance(report_markdown, str)
    ):
        return None
    return AnalysisRecord(
        analysis_id=analysis_id,
        created_at=created_at,
        result=result,
        report_markdown=report_markdown,
        report_filename=report_filename,
    )


def _restrict(path: Path, mode: int) -> None:
    """Set owner-only permissions where the platform supports them."""
    if os.name != "posix":
        return
    try:
        os.chmod(path, mode)
    except OSError:
        pass  # e.g. a file system without permission bits: nothing more can be done
