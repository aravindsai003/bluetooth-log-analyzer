"""The SQLite schema and the code that brings a database up to date.

All SQL that creates or changes tables lives here. The schema is forward-only:
each migration has a number, is applied once, and is recorded in
``schema_migrations``. To change the schema, add a new :class:`Migration` at the
end of :data:`MIGRATIONS`; never edit one that has been released.

Only plain ``TEXT`` and ``INTEGER`` columns and standard constraints are used,
so the same tables can later be created on PostgreSQL by a sibling module.

Tables (version 1):

``analyses``
    One row per analysis. ``result_json`` is exactly the object that
    ``GET /api/results/{id}`` returns, and ``report_markdown`` the report; the
    other columns are facts copied from the result so lists and filters do not
    have to parse it. ``saved_at_ms`` (Unix time in milliseconds) drives
    retention and ordering. The raw uploaded log has no column anywhere.

``findings``
    One row per detected failure, deleted together with its analysis
    (``ON DELETE CASCADE``; connections must enable ``foreign_keys``).

Tables (version 2, accounts; see ``src/auth``):

``users``
    Accounts: a normalised email, a scrypt password hash, the role (``user`` or
    ``admin``), and the counters behind account lockout. Passwords are never
    stored, only their hashes.

``sessions`` and ``password_resets``
    Only the SHA-256 hash of each token is stored, never the token. Both are
    deleted with their user.

``usage_events``
    One row per countable event (login, analysis created, ...) with a user ID and
    an amount. No email address, IP address or file name is recorded.

``analyses.owner_id`` (new column)
    The user an analysis belongs to. ``NULL`` marks an analysis made before
    accounts existed, or with accounts switched off; accounts never see those.
    Deleting a user deletes their analyses.

Version 3 (storage accounting):

``analyses.stored_bytes`` (new column)
    What the analysis counts against a storage quota: its stored text plus a fixed allowance for
    row and index overhead (see ``src/storage/accounting.py``). It is not the size of the upload.
    The migration fills it in for every existing row with one ``UPDATE``, which rewrites each row
    once: the write-ahead log grows by about the size of the ``analyses`` table while it runs,
    and the transaction is all-or-nothing. Nothing is deleted. A row with ``0`` was written by a
    program that did not know the column (every real value includes the allowance, so is at least
    2048); ``python -m src.storage recount`` repairs such rows.
"""

import sqlite3
from dataclasses import dataclass
from typing import List, Tuple

from src.storage.base import StorageError


class MigrationError(StorageError):
    """Raised when the database cannot be brought up to date."""


@dataclass(frozen=True)
class Migration:
    """One numbered, never-edited schema change."""

    version: int
    description: str
    statements: Tuple[str, ...]


MIGRATIONS: Tuple[Migration, ...] = (
    Migration(
        1,
        "analyses and findings",
        (
            """
            CREATE TABLE analyses (
                analysis_id     TEXT PRIMARY KEY,
                saved_at_ms     INTEGER NOT NULL,
                created_at      TEXT NOT NULL,
                schema_version  TEXT NOT NULL,
                source_name     TEXT NOT NULL,
                redacted        INTEGER NOT NULL,
                size_bytes      INTEGER NOT NULL,
                total_entries   INTEGER NOT NULL,
                error_count     INTEGER NOT NULL,
                warning_count   INTEGER NOT NULL,
                info_count      INTEGER NOT NULL,
                finding_count   INTEGER NOT NULL,
                first_timestamp TEXT,
                last_timestamp  TEXT,
                result_json     TEXT NOT NULL,
                report_filename TEXT NOT NULL,
                report_markdown TEXT NOT NULL
            )
            """,
            "CREATE INDEX idx_analyses_saved ON analyses (saved_at_ms DESC, analysis_id DESC)",
            """
            CREATE TABLE findings (
                analysis_id TEXT NOT NULL REFERENCES analyses (analysis_id) ON DELETE CASCADE,
                position    INTEGER NOT NULL,
                rule        TEXT NOT NULL,
                title       TEXT NOT NULL,
                category    TEXT NOT NULL,
                severity    TEXT NOT NULL,
                occurrences INTEGER NOT NULL,
                advice      TEXT NOT NULL,
                first_seen  TEXT,
                last_seen   TEXT,
                PRIMARY KEY (analysis_id, position)
            )
            """,
            "CREATE INDEX idx_findings_rule ON findings (rule)",
        ),
    ),
    Migration(
        2,
        "accounts, sessions, password resets, usage events and analysis ownership",
        (
            """
            CREATE TABLE users (
                user_id             TEXT PRIMARY KEY,
                email               TEXT NOT NULL UNIQUE,
                password_hash       TEXT NOT NULL,
                role                TEXT NOT NULL CHECK (role IN ('user', 'admin')),
                is_active           INTEGER NOT NULL DEFAULT 1,
                created_at          TEXT NOT NULL,
                password_changed_at TEXT NOT NULL,
                last_login_at       TEXT,
                failed_logins       INTEGER NOT NULL DEFAULT 0,
                locked_until_ms     INTEGER NOT NULL DEFAULT 0
            )
            """,
            """
            CREATE TABLE sessions (
                token_hash    TEXT PRIMARY KEY,
                user_id       TEXT NOT NULL REFERENCES users (user_id) ON DELETE CASCADE,
                created_at_ms INTEGER NOT NULL,
                expires_at_ms INTEGER NOT NULL
            )
            """,
            "CREATE INDEX idx_sessions_user ON sessions (user_id, created_at_ms)",
            """
            CREATE TABLE password_resets (
                token_hash    TEXT PRIMARY KEY,
                user_id       TEXT NOT NULL REFERENCES users (user_id) ON DELETE CASCADE,
                expires_at_ms INTEGER NOT NULL
            )
            """,
            """
            CREATE TABLE usage_events (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                at_ms    INTEGER NOT NULL,
                kind     TEXT NOT NULL,
                user_id  TEXT,
                amount   INTEGER NOT NULL DEFAULT 0
            )
            """,
            "CREATE INDEX idx_usage_at ON usage_events (at_ms, kind)",
            "ALTER TABLE analyses ADD COLUMN owner_id TEXT REFERENCES users (user_id) ON DELETE CASCADE",
            "CREATE INDEX idx_analyses_owner ON analyses (owner_id, saved_at_ms DESC)",
        ),
    ),
    Migration(
        3,
        "stored_bytes: what each analysis counts against a quota",
        (
            "ALTER TABLE analyses ADD COLUMN stored_bytes INTEGER NOT NULL DEFAULT 0",
            # This text is frozen with the migration, so it spells the allowances out (2048 per
            # analysis, 128 per finding) instead of importing them: a later change to those
            # numbers must not change what this migration did. tests/test_storage_accounting.py
            # checks that it still equals src.storage.accounting.stored_bytes().
            """
            UPDATE analyses SET stored_bytes = (
                2048
                + COALESCE(length(CAST(result_json AS BLOB)), 0)
                + COALESCE(length(CAST(report_markdown AS BLOB)), 0)
                + COALESCE(length(CAST(report_filename AS BLOB)), 0)
                + COALESCE(length(CAST(source_name AS BLOB)), 0)
                + COALESCE((
                    SELECT SUM(
                        128
                        + COALESCE(length(CAST(f.rule AS BLOB)), 0)
                        + COALESCE(length(CAST(f.title AS BLOB)), 0)
                        + COALESCE(length(CAST(f.category AS BLOB)), 0)
                        + COALESCE(length(CAST(f.severity AS BLOB)), 0)
                        + COALESCE(length(CAST(f.advice AS BLOB)), 0)
                        + COALESCE(length(CAST(f.first_seen AS BLOB)), 0)
                        + COALESCE(length(CAST(f.last_seen AS BLOB)), 0)
                    )
                    FROM findings f WHERE f.analysis_id = analyses.analysis_id
                ), 0)
            )
            """,
        ),
    ),
)

LATEST_VERSION = MIGRATIONS[-1].version


def apply_migrations(conn: sqlite3.Connection, applied_at: str) -> List[int]:
    """Bring the database up to :data:`LATEST_VERSION`.

    Safe to call on every start and from several processes at once: the work
    happens in one write transaction, and a process that waited for it finds
    nothing left to do.

    Args:
        conn: A connection in autocommit mode (``isolation_level=None``).
        applied_at: UTC timestamp recorded for the migrations applied now.

    Returns:
        The versions applied by this call (empty if already up to date).

    Raises:
        MigrationError: If the file is a database of something else, or was
            written by a newer version of this program.
        sqlite3.Error: For problems of the database itself (damaged, locked).
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        if tables and "schema_migrations" not in tables:
            raise MigrationError(
                "this file is already a database of something else (it has tables but no "
                "schema_migrations table); refusing to add to it"
            )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            "version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
        )
        applied = {row[0] for row in conn.execute("SELECT version FROM schema_migrations")}
        newest = max(applied) if applied else 0
        if newest > LATEST_VERSION:
            raise MigrationError(
                f"this database has schema version {newest}, but this program only knows up "
                f"to version {LATEST_VERSION}; upgrade the program or use another database file"
            )
        done: List[int] = []
        for migration in MIGRATIONS:
            if migration.version in applied:
                continue
            for statement in migration.statements:
                conn.execute(statement)
            conn.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                (migration.version, applied_at),
            )
            done.append(migration.version)
        conn.execute("COMMIT")
        return done
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
