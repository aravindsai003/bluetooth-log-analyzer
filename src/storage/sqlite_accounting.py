"""SQL for storage accounting: recompute stored bytes, and report on a database's size.

Part of the storage layer (the only place SQL lives). Two things are here:

* the SQL twin of :func:`src.storage.accounting.stored_bytes`, used to repair ``stored_bytes``
  (``recount``) and to report on databases that do not have the column yet; and
* a **read-only** report: what is in the file, per user, and how big the file is in each of the
  senses that matter (see the ``StorageReport`` fields). It never changes the database: it opens
  it with ``mode=ro``, does not create it, does not run migrations and does not purge expired rows.
  Everything it reads from the database comes from one read transaction, so the figures agree with
  each other even while the server saves and deletes.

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
# Per account, counting only analyses that are still served: an expired row is hidden already and
# is purged by the next save, before any quota check, so it must not count towards a quota.
_SQL_OWNERS = (
    "SELECT owner_id, COUNT(*), COALESCE(SUM(" + _EXPECTED_BYTES_SQL + "), 0) "
    "FROM analyses WHERE saved_at_ms > ? GROUP BY owner_id"
)
_SQL_LIVE_TOTAL_NO_OWNER = (
    "SELECT NULL, COUNT(*), COALESCE(SUM(" + _EXPECTED_BYTES_SQL + "), 0) "
    "FROM analyses WHERE saved_at_ms > ?"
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
      from the rows. This is what a per-user quota would count.
    * ``pages_in_use_bytes``: SQLite pages that hold something (``page_count - freelist_count``).
      This is what a server-wide budget would count.
    * ``file_bytes``: the size of the main database file on disk. A file never shrinks by itself.
    * ``pages_total_bytes``: every page SQLite counts (in use or free), including growth that
      is still only in the write-ahead log. It equals ``file_bytes`` once the log is checkpointed
      and is larger while some growth is still in the log.
    * ``wal_bytes``: the write-ahead log beside it. It is extra disk, and it grows while readers
      hold old snapshots.

    Per-account figures (``owner_stats``, ``ownerless_*``) count only analyses that are still
    served; ``analyses`` and ``expected_bytes`` count every row in the file.
    * ``filesystem_free_bytes``: free space for this user on the volume, now. A snapshot only.
    """

    database_path: str
    schema_version: int
    latest_schema_version: int
    page_size: int
    page_count: int
    freelist_count: int
    file_bytes: int
    pages_total_bytes: int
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


def resolve_database_path(path: Union[str, "os.PathLike[str]"]) -> Path:
    """The real location of a database file: ``~`` expanded and symlinks followed.

    SQLite names the ``-wal`` file after the real path and the free space that matters is the one
    of the volume that holds the real file, so everything here uses this one resolved path.

    Raises:
        StorageError: If the path cannot be worked out (for example ``~`` with no home directory).
    """
    try:
        return Path(path).expanduser().resolve()
    except (RuntimeError, OSError) as exc:
        raise StorageError(f"cannot work out where {str(path)!r} is: {exc}") from exc


def open_maintenance_connection(
    path: Union[str, "os.PathLike[str]"], read_only: bool
) -> sqlite3.Connection:
    """Open an existing database for a maintenance command.

    The file is never created, even if it disappears between the check and the open: both modes
    are opened with an explicit ``mode`` that cannot create. ``read_only`` also sets ``query_only``.

    Raises:
        StorageError: If the file does not exist or cannot be opened.
    """
    target = resolve_database_path(path)
    if not target.is_file():
        raise StorageError(f"there is no database file at {str(target)!r}")
    mode = "ro" if read_only else "rw"
    try:
        conn = sqlite3.connect(
            f"{target.as_uri()}?mode={mode}", uri=True,
            timeout=_BUSY_TIMEOUT_SECONDS, isolation_level=None,
        )
        if read_only:
            conn.execute("PRAGMA query_only = ON")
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
    target = resolve_database_path(path)
    conn = open_maintenance_connection(target, read_only=True)
    try:
        # One read transaction for everything read from the database, so the counts and the sizes
        # describe the same moment even while the server saves and deletes.
        conn.execute("BEGIN")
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

        # Per-account figures count only analyses that are still served (see _SQL_OWNERS).
        per_owner: List[int] = []
        ownerless_count = ownerless_bytes = 0
        owner_sql = _SQL_OWNERS if has_owner else _SQL_LIVE_TOTAL_NO_OWNER
        for owner_id, owned_count, owned_bytes in conn.execute(
            owner_sql, EXPECTED_BYTES_ARGS + (cutoff_ms,)
        ):
            if owner_id is None:
                ownerless_count, ownerless_bytes = owned_count, owned_bytes
            else:
                per_owner.append(owned_bytes)
        stats = _owner_stats(per_owner, quota) if has_owner else None
        conn.execute("COMMIT")

        # Files next to the *real* database (see resolve_database_path).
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
            file_bytes=target.stat().st_size,
            pages_total_bytes=page_count * page_size,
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
