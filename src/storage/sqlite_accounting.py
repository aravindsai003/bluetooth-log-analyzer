"""SQL for storage accounting: recompute stored bytes, and report on a database's size.

Part of the storage layer (the only place SQL lives). Two things are here:

* the SQL twin of :func:`src.storage.accounting.stored_bytes`, used to repair ``stored_bytes``
  (``recount``) and to report on databases that do not have the column yet; and
* a **read-only** report: what is in the file, per user, and how big the file is in each of the
  senses that matter (see the ``StorageReport`` fields). It never changes the database: it opens
  it with ``mode=ro``, does not create it, does not run migrations and does not purge expired rows.

Maintenance connections here deliberately do not go through ``SqliteAnalysisRepository``: that
class purges expired analyses when it opens, using the retention it was given, which a maintenance
command run with a different environment than the server could get wrong.
"""

import os
import sqlite3
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from src.storage.accounting import ANALYSIS_OVERHEAD_BYTES, FINDING_OVERHEAD_BYTES
from src.storage.base import StorageError
from src.storage.sqlite_migrations import LATEST_VERSION

_BUSY_TIMEOUT_SECONDS = 5.0

# The SQL twin of accounting.stored_bytes(). It refers to the outer ``analyses`` row by the
# table's own name (no alias), so it works unchanged inside SELECT and UPDATE. The two ``?`` are
# the allowances, in the order of EXPECTED_BYTES_ARGS; nothing from a request is placed in it.
_EXPECTED_BYTES_SQL = (
    "(? "
    "+ COALESCE(length(CAST(result_json AS BLOB)), 0) "
    "+ COALESCE(length(CAST(report_markdown AS BLOB)), 0) "
    "+ COALESCE(length(CAST(report_filename AS BLOB)), 0) "
    "+ COALESCE(length(CAST(source_name AS BLOB)), 0) "
    "+ COALESCE((SELECT SUM(? "
    "+ COALESCE(length(CAST(f.rule AS BLOB)), 0) "
    "+ COALESCE(length(CAST(f.title AS BLOB)), 0) "
    "+ COALESCE(length(CAST(f.category AS BLOB)), 0) "
    "+ COALESCE(length(CAST(f.severity AS BLOB)), 0) "
    "+ COALESCE(length(CAST(f.advice AS BLOB)), 0) "
    "+ COALESCE(length(CAST(f.first_seen AS BLOB)), 0) "
    "+ COALESCE(length(CAST(f.last_seen AS BLOB)), 0)) "
    "FROM findings f WHERE f.analysis_id = analyses.analysis_id), 0))"
)
EXPECTED_BYTES_ARGS = (ANALYSIS_OVERHEAD_BYTES, FINDING_OVERHEAD_BYTES)

_SQL_RECOUNT = (
    "UPDATE analyses SET stored_bytes = " + _EXPECTED_BYTES_SQL
    + " WHERE stored_bytes != " + _EXPECTED_BYTES_SQL
)
_SQL_TOTALS_WITH_COLUMN = (
    "SELECT COUNT(*), COALESCE(SUM(" + _EXPECTED_BYTES_SQL + "), 0), "
    "COALESCE(SUM(stored_bytes), 0), "
    "COALESCE(SUM(CASE WHEN stored_bytes != " + _EXPECTED_BYTES_SQL + " THEN 1 ELSE 0 END), 0) "
    "FROM analyses"
)
_SQL_TOTALS_NO_COLUMN = (
    "SELECT COUNT(*), COALESCE(SUM(" + _EXPECTED_BYTES_SQL + "), 0) FROM analyses"
)
_SQL_OWNERS = (
    "SELECT owner_id, COUNT(*), COALESCE(SUM(" + _EXPECTED_BYTES_SQL + "), 0) "
    "FROM analyses GROUP BY owner_id"
)


@dataclass(frozen=True)
class OwnerStats:
    """The spread of stored bytes over the accounts that own analyses (no emails, no IDs)."""

    owners: int
    max_bytes: int
    median_bytes: int
    p90_bytes: int
    p99_bytes: int
    over_quota: Optional[int]  # owners above the ``quota`` asked about, if one was given


@dataclass(frozen=True)
class StorageReport:
    """What a database holds and how big it is, in each sense that matters.

    The sizes answer different questions and are not interchangeable:

    * ``expected_bytes``: the *logical* data (stored text plus the fixed allowances), recomputed
      from the rows. This is what per-user quotas count.
    * ``pages_in_use_bytes``: SQLite pages that hold something (``page_count - freelist_count``).
      This is what the server-wide budget counts.
    * ``file_bytes``: every page of the file, in use or free. A file never shrinks by itself.
    * ``wal_bytes``: the write-ahead log beside it. It is extra disk, and it grows while readers
      hold old snapshots.
    * ``filesystem_free_bytes``: free space for this user on the volume, now. A snapshot only.
    """

    database_path: str
    schema_version: int
    latest_schema_version: int
    page_size: int
    page_count: int
    freelist_count: int
    file_bytes: int
    pages_in_use_bytes: int
    free_pages_bytes: int
    wal_bytes: int
    analyses: int
    expired_not_yet_purged: int
    findings: int
    expected_bytes: int
    recorded_bytes: Optional[int]       # None before schema version 3 (no stored_bytes column)
    rows_out_of_date: Optional[int]     # rows whose stored_bytes differs from expected
    ownerless_analyses: int
    ownerless_bytes: int
    owner_stats: Optional[OwnerStats]
    filesystem_free_bytes: Optional[int]

    def as_dict(self) -> Dict[str, Any]:
        return asdict(self)


def open_maintenance_connection(
    path: Union[str, "os.PathLike[str]"], read_only: bool
) -> sqlite3.Connection:
    """Open an existing database for a maintenance command.

    The file is never created. ``read_only`` opens it with ``mode=ro`` and ``query_only``.

    Raises:
        StorageError: If the file does not exist or cannot be opened.
    """
    target = Path(path).expanduser()
    if not target.is_file():
        raise StorageError(f"there is no database file at {str(target)!r}")
    try:
        if read_only:
            conn = sqlite3.connect(
                f"{target.resolve().as_uri()}?mode=ro", uri=True,
                timeout=_BUSY_TIMEOUT_SECONDS, isolation_level=None,
            )
            conn.execute("PRAGMA query_only = ON")
        else:
            conn = sqlite3.connect(target, timeout=_BUSY_TIMEOUT_SECONDS, isolation_level=None)
        conn.execute("PRAGMA foreign_keys = ON")
        return conn
    except sqlite3.Error as exc:
        raise StorageError(f"cannot open the database {str(target)!r}: {exc}") from exc


def schema_version(conn: sqlite3.Connection) -> int:
    """The newest applied schema version.

    Raises:
        StorageError: If the file is not a database made by this program.
    """
    try:
        row = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()
    except sqlite3.Error as exc:
        raise StorageError(f"this is not a database made by this program: {exc}") from exc
    return int(row[0] or 0)


def recount(conn: sqlite3.Connection) -> int:
    """Set ``stored_bytes`` of every row that differs from its recomputed value.

    Changes only the ``stored_bytes`` column, and only of rows that need it. The caller owns the
    transaction.

    Returns:
        The number of rows changed.
    """
    return conn.execute(_SQL_RECOUNT, EXPECTED_BYTES_ARGS + EXPECTED_BYTES_ARGS).rowcount


def collect_report(
    path: Union[str, "os.PathLike[str]"],
    ttl_seconds: float,
    quota: Optional[int] = None,
    now: Optional[float] = None,
) -> StorageReport:
    """Read a database (read-only) and describe it.

    Args:
        path: The database file; it must exist.
        ttl_seconds: The retention the server uses, only to count rows that are expired but not yet
            purged (purging happens on the next save).
        quota: A per-user limit in bytes to ask about ("how many accounts are above this?").
        now: The current Unix time (replaceable in tests).

    Raises:
        StorageError: If the file is missing or is not a database of this program.
    """
    target = Path(path).expanduser()
    conn = open_maintenance_connection(target, read_only=True)
    try:
        version = schema_version(conn)
        columns = {row[1] for row in conn.execute("PRAGMA table_info(analyses)")}
        has_owner = "owner_id" in columns
        has_column = "stored_bytes" in columns
        page_size = conn.execute("PRAGMA page_size").fetchone()[0]
        page_count = conn.execute("PRAGMA page_count").fetchone()[0]
        freelist = conn.execute("PRAGMA freelist_count").fetchone()[0]
        cutoff_ms = int(((time.time() if now is None else now) - ttl_seconds) * 1000)
        expired = conn.execute(
            "SELECT COUNT(*) FROM analyses WHERE saved_at_ms <= ?", (cutoff_ms,)
        ).fetchone()[0]
        findings = conn.execute("SELECT COUNT(*) FROM findings").fetchone()[0]

        recorded: Optional[int] = None
        out_of_date: Optional[int] = None
        if has_column:
            count, expected, recorded, out_of_date = conn.execute(
                _SQL_TOTALS_WITH_COLUMN, EXPECTED_BYTES_ARGS * 2  # the expression appears twice
            ).fetchone()
        else:
            count, expected = conn.execute(
                _SQL_TOTALS_NO_COLUMN, EXPECTED_BYTES_ARGS
            ).fetchone()

        ownerless_count, ownerless_bytes = count, expected
        stats: Optional[OwnerStats] = None
        if has_owner:
            per_owner: List[int] = []
            ownerless_count = ownerless_bytes = 0
            for owner_id, owned_count, owned_bytes in conn.execute(
                _SQL_OWNERS, EXPECTED_BYTES_ARGS
            ):
                if owner_id is None:
                    ownerless_count, ownerless_bytes = owned_count, owned_bytes
                else:
                    per_owner.append(owned_bytes)
            stats = _owner_stats(per_owner, quota)
        try:
            wal_bytes = os.stat(str(target) + "-wal").st_size
        except OSError:  # no log file (the database is idle and checkpointed)
            wal_bytes = 0
        return StorageReport(
            database_path=str(target),
            schema_version=version,
            latest_schema_version=LATEST_VERSION,
            page_size=page_size,
            page_count=page_count,
            freelist_count=freelist,
            file_bytes=page_count * page_size,
            pages_in_use_bytes=(page_count - freelist) * page_size,
            free_pages_bytes=freelist * page_size,
            wal_bytes=wal_bytes,
            analyses=count,
            expired_not_yet_purged=expired,
            findings=findings,
            expected_bytes=expected,
            recorded_bytes=recorded,
            rows_out_of_date=out_of_date,
            ownerless_analyses=ownerless_count,
            ownerless_bytes=ownerless_bytes,
            owner_stats=stats,
            filesystem_free_bytes=filesystem_free_bytes(target.parent),
        )
    except sqlite3.Error as exc:
        raise StorageError(f"could not read the database: {exc}") from exc
    finally:
        conn.close()


def filesystem_free_bytes(folder: Union[str, "os.PathLike[str]"]) -> Optional[int]:
    """Free space on the volume holding ``folder`` for an unprivileged process, or None.

    This is what ``statvfs`` reports right now. It can be wrong or unavailable (some container,
    network and quota file systems), and it can change before the next write.
    """
    try:
        info = os.statvfs(folder)
    except (OSError, AttributeError):  # AttributeError: platforms without statvfs
        return None
    return int(info.f_bavail) * int(info.f_frsize)


def _owner_stats(sizes: List[int], quota: Optional[int]) -> OwnerStats:
    ordered = sorted(sizes)

    def percentile(percent: int) -> int:
        """Nearest-rank percentile: the smallest value that at least ``percent``% are at or below."""
        if not ordered:
            return 0
        rank = (percent * len(ordered) + 99) // 100  # ceil(percent / 100 * n), in integers
        return ordered[max(rank, 1) - 1]

    return OwnerStats(
        owners=len(ordered),
        max_bytes=ordered[-1] if ordered else 0,
        median_bytes=percentile(50),
        p90_bytes=percentile(90),
        p99_bytes=percentile(99),
        over_quota=None if quota is None else sum(1 for size in ordered if size > quota),
    )
