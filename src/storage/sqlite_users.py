"""Accounts, sessions, reset tokens and usage events in the same SQLite file as the analyses.

Like ``sqlite_repository.py`` this module contains SQL (a PostgreSQL version would be a sibling
with the same methods). It stores only what the accounts layer hands it: password *hashes* and
token *hashes*, never passwords or tokens. Every method is one short transaction on a fresh
connection from the analysis repository, so it follows the same locking, foreign-key and
permission rules.
"""

import sqlite3
from typing import Any, Dict, List, Optional, Tuple

from src.auth.models import EmailTaken, LastAdmin, ROLE_ADMIN, User, UserNotFound
from src.storage.sqlite_repository import SqliteAnalysisRepository

MAX_SESSIONS_PER_USER = 10
EVENT_RETENTION_DAYS = 90

_USER_COLUMNS = (
    "user_id, email, password_hash, role, is_active, created_at, password_changed_at, "
    "last_login_at, failed_logins, locked_until_ms"
)


def _user(row: Optional[tuple]) -> Optional[User]:
    if row is None:
        return None
    return User(row[0], row[1], row[2], row[3], bool(row[4]), row[5], row[6], row[7], row[8], row[9])


class SqliteUserRepository:
    def __init__(self, analyses: SqliteAnalysisRepository) -> None:
        self._db = analyses

    # --- accounts --------------------------------------------------------------------------
    def create_user(self, user_id: str, email: str, password_hash: str, role: str, now_iso: str) -> User:
        def work(conn: sqlite3.Connection) -> None:
            with self._db.write(conn):
                try:
                    conn.execute(
                        "INSERT INTO users (user_id, email, password_hash, role, is_active, "
                        "created_at, password_changed_at) VALUES (?, ?, ?, ?, 1, ?, ?)",
                        (user_id, email, password_hash, role, now_iso, now_iso),
                    )
                except sqlite3.IntegrityError as exc:
                    raise EmailTaken("an account with that email already exists") from exc
        self._db.run("create the account", work)
        user = self.get_by_id(user_id)
        assert user is not None
        return user

    def get_by_email(self, email: str) -> Optional[User]:
        return self._db.run("read the account", lambda conn: _user(conn.execute(
            f"SELECT {_USER_COLUMNS} FROM users WHERE email = ?", (email,)).fetchone()))

    def get_by_id(self, user_id: str) -> Optional[User]:
        return self._db.run("read the account", lambda conn: _user(conn.execute(
            f"SELECT {_USER_COLUMNS} FROM users WHERE user_id = ?", (user_id,)).fetchone()))

    def list_users(self, limit: int, offset: int) -> Tuple[List[Tuple[User, int]], int]:
        """One page of accounts (oldest first) with how many analyses each has stored."""
        def work(conn: sqlite3.Connection) -> Tuple[List[Tuple[User, int]], int]:
            total = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            rows = conn.execute(
                "SELECT " + ", ".join("u." + c.strip() for c in _USER_COLUMNS.split(",")) + ", "
                "(SELECT COUNT(*) FROM analyses a WHERE a.owner_id = u.user_id) "
                "FROM users u ORDER BY u.created_at ASC, u.user_id ASC LIMIT ? OFFSET ?",
                (limit, offset),
            ).fetchall()
            return [(_user(r[:10]), r[10]) for r in rows], total
        return self._db.run("list the accounts", work)

    def count_users(self) -> int:
        return self._db.run("count the accounts", lambda conn: conn.execute(
            "SELECT COUNT(*) FROM users").fetchone()[0])

    def update_user(self, user_id: str, role: Optional[str], is_active: Optional[bool]) -> User:
        """Change the role and/or the active flag; refuses to remove the last active admin."""
        def work(conn: sqlite3.Connection) -> None:
            with self._db.write(conn):
                if conn.execute("SELECT 1 FROM users WHERE user_id = ?", (user_id,)).fetchone() is None:
                    raise UserNotFound("no such account")
                admins_before = self._active_admins(conn)
                if role is not None:
                    conn.execute("UPDATE users SET role = ? WHERE user_id = ?", (role, user_id))
                if is_active is not None:
                    conn.execute("UPDATE users SET is_active = ? WHERE user_id = ?",
                                 (1 if is_active else 0, user_id))
                    if not is_active:
                        conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
                self._require_an_admin(conn, admins_before)
        self._db.run("update the account", work)
        user = self.get_by_id(user_id)
        assert user is not None
        return user

    def delete_user(self, user_id: str) -> None:
        """Delete an account with its sessions, reset tokens and analyses (cascade)."""
        def work(conn: sqlite3.Connection) -> None:
            with self._db.write(conn):
                admins_before = self._active_admins(conn)
                cursor = conn.execute("DELETE FROM users WHERE user_id = ?", (user_id,))
                if cursor.rowcount == 0:
                    raise UserNotFound("no such account")
                self._require_an_admin(conn, admins_before)
        self._db.run("delete the account", work)

    @staticmethod
    def _active_admins(conn: sqlite3.Connection) -> int:
        return conn.execute(
            "SELECT COUNT(*) FROM users WHERE role = ? AND is_active = 1", (ROLE_ADMIN,)
        ).fetchone()[0]

    @classmethod
    def _require_an_admin(cls, conn: sqlite3.Connection, admins_before: int) -> None:
        """Inside a write transaction: a change may not take the last active admin away.

        Raising makes the surrounding transaction roll the change back. (A server that never had
        an admin, say with open registration only, is not blocked from unrelated changes.)
        """
        if admins_before >= 1 and cls._active_admins(conn) == 0:
            raise LastAdmin("this would leave no active administrator")

    def adopt_unowned_analyses(self, user_id: str) -> int:
        """Give every analysis that has no owner (made before accounts) to one user."""
        def work(conn: sqlite3.Connection) -> int:
            with self._db.write(conn):
                if conn.execute("SELECT 1 FROM users WHERE user_id = ?", (user_id,)).fetchone() is None:
                    raise UserNotFound("no such account")
                return conn.execute(
                    "UPDATE analyses SET owner_id = ? WHERE owner_id IS NULL", (user_id,)).rowcount
        return self._db.run("assign the old analyses", work)

    # --- passwords and lockout ---------------------------------------------------------------
    def set_password(self, user_id: str, password_hash: str, now_iso: str, revoke_sessions: bool,
                     keep_session_hash: Optional[str] = None) -> None:
        def work(conn: sqlite3.Connection) -> None:
            with self._db.write(conn):
                cursor = conn.execute(
                    "UPDATE users SET password_hash = ?, password_changed_at = ?, failed_logins = 0, "
                    "locked_until_ms = 0 WHERE user_id = ?", (password_hash, now_iso, user_id))
                if cursor.rowcount == 0:
                    raise UserNotFound("no such account")
                conn.execute("DELETE FROM password_resets WHERE user_id = ?", (user_id,))
                if revoke_sessions:
                    conn.execute(
                        "DELETE FROM sessions WHERE user_id = ? AND token_hash != ?",
                        (user_id, keep_session_hash or ""))
        self._db.run("change the password", work)

    def register_failed_login(self, user_id: str, threshold: int, lock_ms: int, now_ms: int) -> None:
        def work(conn: sqlite3.Connection) -> None:
            with self._db.write(conn):
                failed = conn.execute(
                    "SELECT failed_logins FROM users WHERE user_id = ?", (user_id,)).fetchone()
                if failed is None:
                    return
                count = failed[0] + 1
                locked_until = 0
                if count >= threshold:
                    count, locked_until = 0, now_ms + lock_ms
                conn.execute(
                    "UPDATE users SET failed_logins = ?, locked_until_ms = MAX(locked_until_ms, ?) "
                    "WHERE user_id = ?", (count, locked_until, user_id))
        self._db.run("record the failed login", work)

    def record_successful_login(self, user_id: str, now_iso: str) -> None:
        self._db.run("record the login", lambda conn: conn.execute(
            "UPDATE users SET failed_logins = 0, locked_until_ms = 0, last_login_at = ? "
            "WHERE user_id = ?", (now_iso, user_id)))

    def upgrade_password_hash(self, user_id: str, old_hash: str, new_hash: str) -> None:
        """Replace a hash made with weaker parameters, only if the password did not change meanwhile."""
        self._db.run("upgrade the password hash", lambda conn: conn.execute(
            "UPDATE users SET password_hash = ? WHERE user_id = ? AND password_hash = ?",
            (new_hash, user_id, old_hash)))

    # --- sessions --------------------------------------------------------------------------
    def create_session(self, token_hash: str, user_id: str, now_ms: int, expires_ms: int) -> None:
        def work(conn: sqlite3.Connection) -> None:
            with self._db.write(conn):
                conn.execute("DELETE FROM sessions WHERE expires_at_ms <= ?", (now_ms,))
                conn.execute(
                    "INSERT INTO sessions (token_hash, user_id, created_at_ms, expires_at_ms) "
                    "VALUES (?, ?, ?, ?)", (token_hash, user_id, now_ms, expires_ms))
                conn.execute(
                    "DELETE FROM sessions WHERE user_id = ? AND token_hash NOT IN ("
                    "SELECT token_hash FROM sessions WHERE user_id = ? "
                    "ORDER BY created_at_ms DESC, rowid DESC LIMIT ?)",
                    (user_id, user_id, MAX_SESSIONS_PER_USER))
        self._db.run("start the session", work)

    def user_for_session(self, token_hash: str, now_ms: int) -> Optional[User]:
        """The active user a live session belongs to, or None (unknown, expired, user disabled)."""
        return self._db.run("check the session", lambda conn: _user(conn.execute(
            "SELECT " + ", ".join("u." + c.strip() for c in _USER_COLUMNS.split(",")) +
            " FROM sessions s JOIN users u ON u.user_id = s.user_id "
            "WHERE s.token_hash = ? AND s.expires_at_ms > ? AND u.is_active = 1",
            (token_hash, now_ms)).fetchone()))

    def delete_session(self, token_hash: str) -> None:
        self._db.run("end the session", lambda conn: conn.execute(
            "DELETE FROM sessions WHERE token_hash = ?", (token_hash,)))

    # --- password reset tokens ---------------------------------------------------------------
    def create_reset(self, token_hash: str, user_id: str, expires_ms: int) -> None:
        def work(conn: sqlite3.Connection) -> None:
            with self._db.write(conn):
                conn.execute("DELETE FROM password_resets WHERE user_id = ?", (user_id,))
                conn.execute("INSERT INTO password_resets (token_hash, user_id, expires_at_ms) "
                             "VALUES (?, ?, ?)", (token_hash, user_id, expires_ms))
        self._db.run("create the reset token", work)

    def consume_reset(self, token_hash: str, now_ms: int) -> Optional[str]:
        """Use a reset token once: returns its user ID, or None if unknown, used or expired."""
        def work(conn: sqlite3.Connection) -> Optional[str]:
            with self._db.write(conn):
                conn.execute("DELETE FROM password_resets WHERE expires_at_ms <= ?", (now_ms,))
                row = conn.execute("SELECT user_id FROM password_resets WHERE token_hash = ?",
                                   (token_hash,)).fetchone()
                if row is None:
                    return None
                conn.execute("DELETE FROM password_resets WHERE token_hash = ?", (token_hash,))
                return row[0]
        return self._db.run("use the reset token", work)

    # --- usage events and metrics ------------------------------------------------------------
    def record_event(self, kind: str, user_id: Optional[str], amount: int, now_ms: int) -> None:
        def work(conn: sqlite3.Connection) -> None:
            with self._db.write(conn):
                conn.execute("INSERT INTO usage_events (at_ms, kind, user_id, amount) "
                             "VALUES (?, ?, ?, ?)", (now_ms, kind, user_id, amount))
                conn.execute("DELETE FROM usage_events WHERE at_ms <= ?",
                             (now_ms - EVENT_RETENTION_DAYS * 86_400_000,))
        self._db.run("record the event", work)

    def metrics(self, now_ms: int) -> Dict[str, Any]:
        """Aggregate counts only: no emails, no hashes, no tokens, no file names."""
        day_ms = 86_400_000

        def work(conn: sqlite3.Connection) -> Dict[str, Any]:
            def one(sql: str, *args: Any) -> int:
                return conn.execute(sql, args).fetchone()[0] or 0

            def events(since_ms: int) -> Dict[str, int]:
                return {kind: n for kind, n in conn.execute(
                    "SELECT kind, COUNT(*) FROM usage_events WHERE at_ms > ? GROUP BY kind",
                    (since_ms,)).fetchall()}

            return {
                "users": {
                    "total": one("SELECT COUNT(*) FROM users"),
                    "active": one("SELECT COUNT(*) FROM users WHERE is_active = 1"),
                    "disabled": one("SELECT COUNT(*) FROM users WHERE is_active = 0"),
                    "admins": one("SELECT COUNT(*) FROM users WHERE role = ? AND is_active = 1",
                                  ROLE_ADMIN),
                    "locked": one("SELECT COUNT(*) FROM users WHERE locked_until_ms > ?", now_ms),
                    "logged_in_last_24h": one(
                        "SELECT COUNT(DISTINCT user_id) FROM usage_events WHERE kind = 'login_ok' "
                        "AND at_ms > ?", now_ms - day_ms),
                },
                "sessions": {"active": one("SELECT COUNT(*) FROM sessions WHERE expires_at_ms > ?",
                                           now_ms)},
                "analyses": {
                    "stored": one("SELECT COUNT(*) FROM analyses WHERE owner_id IS NOT NULL"),
                    "stored_without_owner": one(
                        "SELECT COUNT(*) FROM analyses WHERE owner_id IS NULL"),
                    "stored_bytes_analysed": one(
                        "SELECT SUM(size_bytes) FROM analyses WHERE owner_id IS NOT NULL"),
                },
                "events_last_24h": events(now_ms - day_ms),
                "events_last_7d": events(now_ms - 7 * day_ms),
            }
        return self._db.run("read the metrics", work)
