"""Storage maintenance for the SQLite database: ``python -m src.storage <command>``.

Commands:
  report     describe the database: what it holds and how big it is, in each sense (read-only)
  recount    repair the stored-bytes accounting of rows that are out of date

Both work on the database file directly, so run them as the user that runs the server (and with
the same environment, so the retention settings match). Neither creates a database, runs
migrations or deletes an analysis. ``report`` opens the file read-only and works on databases from
before the accounting existed; ``recount`` needs a database that the server has already upgraded.

The report shows sizes and counts only: no analysis contents, no email addresses, no account IDs.
"""

import argparse
import json
import sqlite3
import sys
from typing import List, Optional

from src.config import ConfigError, maintenance_database, parse_byte_size
from src.storage.base import StorageError
from src.storage.sqlite_accounting import (
    StorageReport,
    collect_report,
    open_maintenance_connection,
    recount,
    schema_version,
)
from src.storage.sqlite_migrations import LATEST_VERSION


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m src.storage", description=__doc__.split("\n\n")[0]
    )
    parser.add_argument("--db", help="database file (default: BTLA_DB_PATH, else the standard location)")
    commands = parser.add_subparsers(dest="command", required=True)
    report = commands.add_parser("report", help="describe the database (read-only)")
    report.add_argument("--json", action="store_true", help="print the report as JSON")
    report.add_argument(
        "--quota", metavar="SIZE",
        help="count the accounts above this per-user size (bytes, or e.g. 512MiB)",
    )
    commands.add_parser("recount", help="repair out-of-date stored-bytes values")
    return parser


def _mib(value: int) -> str:
    """A size for people, in the unit that keeps it readable (the JSON report has exact bytes)."""
    size = float(value)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if size < 1024 or unit == "GiB":
            return f"{size:,.0f} {unit}" if unit == "B" else f"{size:,.1f} {unit}"
        size /= 1024
    raise AssertionError("unreachable")


def _printable(text: str) -> str:
    """``text`` with control characters replaced, so a file name cannot drive the terminal."""
    return "".join(ch if ch.isprintable() else "?" for ch in text)


def format_report(report: StorageReport, quota: Optional[int]) -> str:
    """The report as text for people (``--json`` gives the same facts for scripts)."""
    lines = [
        f"Database: {_printable(report.database_path)}",
        f"Schema version {report.schema_version} (this program: {report.latest_schema_version})"
        + ("" if report.schema_version == report.latest_schema_version
           else "  <- not upgraded yet; start the server once to upgrade it"),
        "",
        "Size, in the senses that differ:",
        f"  logical data          {_mib(report.expected_bytes):>14}   stored text plus the fixed "
        "allowances; what a per-user quota would count (none is enforced yet)",
        f"  pages in use          {_mib(report.pages_in_use_bytes):>14}   what the server-wide "
        "budget would count (none is enforced yet)",
        f"  free pages in file    {_mib(report.free_pages_bytes):>14}   reusable by the database, "
        "never returned to the disk",
        f"  database file         {_mib(report.file_bytes):>14}   on disk; every page, in use or free",
        f"  write-ahead log       {_mib(report.wal_bytes):>14}   extra disk beside the file",
        "  filesystem free       "
        + (f"{_mib(report.filesystem_free_bytes):>14}   a snapshot; it changes, and some file "
           "systems report it wrongly"
           if report.filesystem_free_bytes is not None else f"{'unknown':>14}"),
    ]
    if report.pages_total_bytes > report.file_bytes:
        lines.append(
            f"  (the log holds {_mib(report.pages_total_bytes - report.file_bytes)} of growth "
            "that is not in the file yet)"
        )
    lines += [
        "",
        f"Analyses: {report.analyses:,} ({report.findings:,} findings)",
        f"  expired, not yet purged: {report.expired_not_yet_purged:,} "
        "(removed at the next save; they are already hidden)",
    ]
    if report.recorded_bytes is None:
        lines.append("  stored_bytes: not recorded yet (schema version 2); sizes above are recomputed")
    elif report.rows_out_of_date:
        lines.append(
            f"  stored_bytes: {report.rows_out_of_date:,} row(s) out of date; "
            "run `python -m src.storage recount`"
        )
    else:
        lines.append("  stored_bytes: every row matches its recomputed value")
    stats = report.owner_stats
    if stats is not None:
        lines += [
            "",
            f"Accounts with analyses: {stats.owners:,}",
            f"  per account (logical bytes): median {_mib(stats.median_bytes)}, "
            f"90th percentile {_mib(stats.p90_bytes)}, 99th {_mib(stats.p99_bytes)}, "
            f"largest {_mib(stats.max_bytes)}",
        ]
        if quota is not None:
            lines.append(
                f"  accounts above {_mib(quota)}: {stats.over_quota:,} "
                "(a per-user limit of that size would reject their next upload)"
            )
        lines.append(
            f"  analyses without an owner: {report.ownerless_analyses:,} "
            f"({_mib(report.ownerless_bytes)})"
        )
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        # Only the two settings a maintenance command needs, so an unrelated invalid setting in
        # the environment cannot stop it, and --db gets the database retention (not the one-hour
        # file-store default that BTLA_STORE_DIR would imply).
        env_path, ttl_seconds = maintenance_database()
        path = args.db or env_path
        if path is None:
            raise StorageError(
                "no database is selected: BTLA_STORE_DIR is set, which keeps results as files; "
                "pass --db FILE to name a database"
            )
        if args.command == "report":
            quota = None
            if args.quota is not None:
                try:
                    quota = parse_byte_size(args.quota)
                except ValueError as exc:
                    print(f"Error: --quota: {exc}", file=sys.stderr)
                    return 2
            report = collect_report(path, ttl_seconds, quota=quota)
            if args.json:
                print(json.dumps(report.as_dict(), indent=2, sort_keys=True))
            else:
                print(format_report(report, quota))
            return 0
        conn = open_maintenance_connection(path, read_only=False)
        try:
            version = schema_version(conn)
            if version != LATEST_VERSION:
                raise StorageError(
                    f"the database is at schema version {version}, this program is at "
                    f"{LATEST_VERSION}; start the server once to upgrade it, then run recount"
                )
            conn.execute("BEGIN IMMEDIATE")
            try:
                changed = recount(conn)
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()
        print(f"{changed} row(s) updated." if changed else "Nothing to update: every row is correct.")
        return 0
    except (ConfigError, StorageError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except sqlite3.Error as exc:  # e.g. the database stayed locked for longer than the timeout
        print(f"Error: the database could not be used: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
