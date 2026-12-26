"""Runtime settings, read from environment variables.

Every limit the backend enforces lives here so it can be changed without
editing code. The analysis engine itself never reads the environment; callers
pass a :class:`Settings` object in.

Environment variables (all optional):

======================== =========== ==========================================
Variable                 Default     Meaning
======================== =========== ==========================================
BTLA_MAX_UPLOAD_BYTES    5242880     Largest accepted upload (bytes)
BTLA_MAX_LINE_LENGTH     4096        Longer log lines are truncated
BTLA_MAX_CONCURRENT_UPLOADS  4       Uploads handled at the same time. One more is refused
                                     at once (503 busy) before its body is read, which
                                     bounds the memory uploads can use
BTLA_UPLOAD_IDLE_TIMEOUT_SECONDS  30  An upload is cancelled (408) if no data arrives for
                                     this long, so a stalled client cannot hold an upload slot
BTLA_UPLOAD_TOTAL_TIMEOUT_SECONDS 300 An upload is cancelled (408) if receiving its body takes
                                     longer than this, however steadily the data trickles in
BTLA_MAX_LINES           200000      Uploads with more lines are rejected (a 5 MiB file of
                                     one-character lines would otherwise cost ~13 s CPU
                                     and ~700 MB memory)
BTLA_MAX_RESULT_ENTRIES  2000        Log entries returned per result (errors and
                                     warnings are kept first)
BTLA_STORE_MAX_ITEMS     100 / 1000  Results kept (oldest dropped); 1000 when a
                                     database is used
BTLA_STORE_TTL_SECONDS   3600 / 30d  How long a result stays available (up to 366
                                     days); 30 days when a database is used
BTLA_DB_PATH             (none)      SQLite database file for saved analyses and
                                     history; survives restarts. ``python -m
                                     src.web`` defaults it to DEFAULT_DB_PATH
BTLA_USER_QUOTA_BYTES    50MiB       The most one user's stored analyses may count (database only).
                                     A number of bytes or a size such as ``50MiB``; ``0`` = no limit
BTLA_STORAGE_BUDGET_BYTES 2GiB       The same for all stored analyses together (database only); ``0`` = off
BTLA_MIN_FREE_DISK_BYTES 500MiB      An analysis is refused if it would leave less free disk space than
                                     this where the database lives (database only); ``0`` = off
BTLA_STORE_DIR           (none)      Folder of JSON files to keep results in
                                     instead (ignored when BTLA_DB_PATH is set)
BTLA_RULES_FILE          (none)      JSON rules file replacing the built-in rules
BTLA_CORS_ORIGINS        localhost   Comma-separated browser origins allowed to
                                     call the API, e.g. ``https://app.example``
BTLA_ALLOW_ANY_ORIGIN    (none)      Set to ``yes`` to let BTLA_CORS_ORIGINS be ``*``
                                     (any website can then read the API from the
                                     user's browser; see docs/api-contract.md)
BTLA_ALLOWED_HOSTS       localhost   Comma-separated host names the API answers to
                                     (the HTTP ``Host`` header); ``*`` allows any.
                                     Blocks DNS-rebinding attacks on localhost
BTLA_AUTH_MODE           off         ``off``: no accounts, exactly the behaviour of earlier
                                     versions. ``required``: every API call except health and
                                     login needs a session, and each user sees only their own
                                     analyses. ``required`` needs a database (BTLA_DB_PATH)
BTLA_REGISTRATION        closed      ``closed``: only an administrator creates accounts.
                                     ``open``: anyone who can reach the API may register
                                     (as a plain user; limited only by the per-address rate limit below)
BTLA_SESSION_TTL_SECONDS 28800       How long a login session lasts (300 to 30 days)
BTLA_RESET_TTL_SECONDS   1800        How long a password-reset code works (60 to 86400)
BTLA_LOGIN_MAX_FAILURES  5           Wrong passwords before an account is locked (3 to 100)
BTLA_LOGIN_LOCKOUT_SECONDS 900       How long a locked account refuses logins (60 to 86400)
BTLA_SMTP_HOST          (none)      Mail server for password-reset emails. Unset: no email is
                                     sent and resets answer 501 email_not_configured
BTLA_SMTP_PORT          587/465/25  Mail server port (default follows BTLA_SMTP_SECURITY)
BTLA_SMTP_SECURITY      starttls    starttls, ssl, or none (none only for a server on this machine)
BTLA_SMTP_USERNAME      (none)      Mail account name; needs BTLA_SMTP_PASSWORD
BTLA_SMTP_PASSWORD      (none)      Mail account password. Keep it in the environment only
BTLA_SMTP_FROM          (none)      Sender address of the emails (required with BTLA_SMTP_HOST)
BTLA_SMTP_TIMEOUT_SECONDS 10        How long to wait for the mail server (1-60)
BTLA_RATE_LIMIT_ATTEMPTS   10        Sign-in / register / reset calls per client per window (1 to 10000)
BTLA_RATE_LIMIT_WINDOW_SECONDS 60    The rate-limit window (1 to 3600)
======================== =========== ==========================================
"""

import os
import re
from dataclasses import dataclass, field
from typing import List, Mapping, Optional, Tuple

from src.detectors import Rule, load_rules_file

MIB = 1024 * 1024
DEFAULT_USER_QUOTA_BYTES = 50 * MIB
DEFAULT_STORAGE_BUDGET_BYTES = 2048 * MIB
DEFAULT_MIN_FREE_DISK_BYTES = 500 * MIB

# Where ``python -m src.web`` keeps the history database unless told otherwise.
DEFAULT_DB_PATH = "~/.local/share/bluetooth-log-analyzer/analyses.db"
# Retention defaults that apply when a database is used (memory keeps 100 for an hour).
DB_DEFAULT_MAX_ITEMS = 1000
DB_DEFAULT_TTL_SECONDS = 30 * 24 * 3600
MAX_TTL_SECONDS = 366 * 24 * 3600
DEFAULT_MAX_LINES = 200_000
DEFAULT_MAX_CONCURRENT_UPLOADS = 4
AUTH_MODES = ("off", "required")
REGISTRATION_MODES = ("closed", "open")
DEFAULT_UPLOAD_IDLE_TIMEOUT_SECONDS = 30
DEFAULT_UPLOAD_TOTAL_TIMEOUT_SECONDS = 300

DEFAULT_CORS_ORIGINS: Tuple[str, ...] = (
    "http://localhost:3000",
    "http://127.0.0.1:3000",
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:8080",
    "http://127.0.0.1:8080",
)

_ORIGIN_RE = re.compile(r"^https?://[A-Za-z0-9.-]+(?::\d{1,5})?\Z")
# Host names (no port) the API answers to unless BTLA_ALLOWED_HOSTS says otherwise: this
# computer only. A page on another site cannot use these names (DNS rebinding sends its
# own name in the Host header).
DEFAULT_ALLOWED_HOSTS: Tuple[str, ...] = ("localhost", "127.0.0.1", "::1")
_HOST_RE = re.compile(r"^(?:[A-Za-z0-9.-]+|\[[0-9A-Fa-f:.]+\]|[0-9A-Fa-f:]+)\Z")
_TRUE_WORDS = frozenset({"1", "yes", "true", "on"})


class ConfigError(Exception):
    """Raised when a setting has an invalid value."""


@dataclass(frozen=True)
class Settings:
    """All tunable limits and options for the backend."""

    max_upload_bytes: int = 5 * MIB
    max_line_length: int = 4096
    max_lines: int = DEFAULT_MAX_LINES
    max_concurrent_uploads: int = DEFAULT_MAX_CONCURRENT_UPLOADS
    upload_idle_timeout_seconds: int = DEFAULT_UPLOAD_IDLE_TIMEOUT_SECONDS
    upload_total_timeout_seconds: int = DEFAULT_UPLOAD_TOTAL_TIMEOUT_SECONDS
    top_n: int = 5
    max_errors: int = 10
    max_result_entries: int = 2000
    store_max_items: int = 100
    store_ttl_seconds: int = 3600
    store_dir: Optional[str] = None
    db_path: Optional[str] = None
    # Storage protection (database only). 0 switches a limit off.
    user_quota_bytes: int = DEFAULT_USER_QUOTA_BYTES
    storage_budget_bytes: int = DEFAULT_STORAGE_BUDGET_BYTES
    min_free_disk_bytes: int = DEFAULT_MIN_FREE_DISK_BYTES
    rules_file: Optional[str] = None
    cors_origins: Tuple[str, ...] = DEFAULT_CORS_ORIGINS
    allowed_hosts: Tuple[str, ...] = DEFAULT_ALLOWED_HOSTS
    auth_mode: str = "off"
    registration: str = "closed"
    session_ttl_seconds: int = 8 * 3600
    reset_ttl_seconds: int = 1800
    login_max_failures: int = 5
    login_lockout_seconds: int = 900
    rate_limit_attempts: int = 10
    rate_limit_window_seconds: int = 60
    smtp_host: Optional[str] = None
    smtp_port: Optional[int] = None  # None: the default for smtp_security (587, 465 or 25)
    smtp_security: str = "starttls"
    smtp_username: Optional[str] = None
    smtp_password: Optional[str] = field(default=None, repr=False)  # never printed or logged
    smtp_from: Optional[str] = None
    smtp_timeout_seconds: int = 10

    @property
    def auth_required(self) -> bool:
        return self.auth_mode == "required"

    @classmethod
    def from_env(
        cls, env: Optional[Mapping[str, str]] = None, default_db_path: Optional[str] = None
    ) -> "Settings":
        """Build settings from environment variables.

        Args:
            env: Mapping to read from; defaults to ``os.environ``.
            default_db_path: Database file to use when neither ``BTLA_DB_PATH``
                nor ``BTLA_STORE_DIR`` is set (an explicit choice of storage is
                never overridden). ``None`` keeps results in memory.

        Raises:
            ConfigError: If a value is missing its type or outside its range.
        """
        source = os.environ if env is None else env
        defaults = cls()
        idle_timeout = _int_setting(
            source, "BTLA_UPLOAD_IDLE_TIMEOUT_SECONDS", defaults.upload_idle_timeout_seconds, 1, 3600
        )
        total_timeout = _int_setting(
            source, "BTLA_UPLOAD_TOTAL_TIMEOUT_SECONDS", defaults.upload_total_timeout_seconds, 1, 3600
        )
        if total_timeout < idle_timeout:
            raise ConfigError(
                "BTLA_UPLOAD_TOTAL_TIMEOUT_SECONDS must not be smaller than "
                "BTLA_UPLOAD_IDLE_TIMEOUT_SECONDS"
            )
        allow_any_origin = (source.get("BTLA_ALLOW_ANY_ORIGIN") or "").strip().lower() in _TRUE_WORDS
        origins = _parse_origins(
            source.get("BTLA_CORS_ORIGINS"), defaults.cors_origins, allow_any_origin
        )
        hosts = _parse_hosts(source.get("BTLA_ALLOWED_HOSTS"), defaults.allowed_hosts)
        rules_file = (source.get("BTLA_RULES_FILE") or "").strip() or None
        store_dir = (source.get("BTLA_STORE_DIR") or "").strip() or None
        db_path = (source.get("BTLA_DB_PATH") or "").strip() or None
        if db_path is None and store_dir is None:
            db_path = default_db_path
        auth_mode = _choice_setting(source, "BTLA_AUTH_MODE", defaults.auth_mode, AUTH_MODES)
        registration = _choice_setting(
            source, "BTLA_REGISTRATION", defaults.registration, REGISTRATION_MODES)
        if auth_mode == "required" and db_path is None:
            raise ConfigError(
                "BTLA_AUTH_MODE=required needs a database: set BTLA_DB_PATH (accounts and "
                "per-user history are kept in SQLite; start with `python -m src.web`, which "
                "uses a default database)"
            )
        # A database is for history, so it keeps more, for longer, than memory does.
        max_items_default = DB_DEFAULT_MAX_ITEMS if db_path else defaults.store_max_items
        ttl_default = DB_DEFAULT_TTL_SECONDS if db_path else defaults.store_ttl_seconds
        return cls(
            max_upload_bytes=_int_setting(
                source, "BTLA_MAX_UPLOAD_BYTES", defaults.max_upload_bytes, 1, 100 * MIB
            ),
            max_line_length=_int_setting(
                source, "BTLA_MAX_LINE_LENGTH", defaults.max_line_length, 128, 65536
            ),
            max_lines=_int_setting(source, "BTLA_MAX_LINES", defaults.max_lines, 1, 5_000_000),
            max_concurrent_uploads=_int_setting(
                source, "BTLA_MAX_CONCURRENT_UPLOADS", defaults.max_concurrent_uploads, 1, 64
            ),
            upload_idle_timeout_seconds=idle_timeout,
            upload_total_timeout_seconds=total_timeout,
            top_n=defaults.top_n,
            max_errors=defaults.max_errors,
            max_result_entries=_int_setting(
                source, "BTLA_MAX_RESULT_ENTRIES", defaults.max_result_entries, 1, 50000
            ),
            store_max_items=_int_setting(
                source, "BTLA_STORE_MAX_ITEMS", max_items_default, 1, 10000
            ),
            store_ttl_seconds=_int_setting(
                source, "BTLA_STORE_TTL_SECONDS", ttl_default, 1, MAX_TTL_SECONDS
            ),
            store_dir=store_dir,
            db_path=db_path,
            user_quota_bytes=_size_setting(
                source, "BTLA_USER_QUOTA_BYTES", defaults.user_quota_bytes),
            storage_budget_bytes=_size_setting(
                source, "BTLA_STORAGE_BUDGET_BYTES", defaults.storage_budget_bytes),
            min_free_disk_bytes=_size_setting(
                source, "BTLA_MIN_FREE_DISK_BYTES", defaults.min_free_disk_bytes),
            rules_file=rules_file,
            cors_origins=origins,
            allowed_hosts=hosts,
            auth_mode=auth_mode,
            registration=registration,
            session_ttl_seconds=_int_setting(
                source, "BTLA_SESSION_TTL_SECONDS", defaults.session_ttl_seconds, 300, 30 * 86400
            ),
            reset_ttl_seconds=_int_setting(
                source, "BTLA_RESET_TTL_SECONDS", defaults.reset_ttl_seconds, 60, 86400
            ),
            login_max_failures=_int_setting(
                source, "BTLA_LOGIN_MAX_FAILURES", defaults.login_max_failures, 3, 100
            ),
            login_lockout_seconds=_int_setting(
                source, "BTLA_LOGIN_LOCKOUT_SECONDS", defaults.login_lockout_seconds, 60, 86400
            ),
            rate_limit_attempts=_int_setting(
                source, "BTLA_RATE_LIMIT_ATTEMPTS", defaults.rate_limit_attempts, 1, 10000
            ),
            rate_limit_window_seconds=_int_setting(
                source, "BTLA_RATE_LIMIT_WINDOW_SECONDS", defaults.rate_limit_window_seconds, 1, 3600
            ),
            **_smtp_settings(source),
        )


_SMTP_DEFAULT_PORTS = {"starttls": 587, "ssl": 465, "none": 25}
_LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "::1")
_SENDER = re.compile(r"^[^\s<>@\",;()\[\]\\]+@[^\s<>@\",;()\[\]\\]+\.[^\s<>@\",;()\[\]\\]+$|^[^\s<>@\",;()\[\]\\]+@localhost$")


def _smtp_settings(source: Mapping[str, str]) -> dict:
    """The mail settings, checked together. All empty means "no email" (the default).

    Messages never contain the password. Plain (unencrypted) mail is refused for any server that is
    not on this machine, because the reset code travels in the message.
    """

    def text(name: str) -> Optional[str]:
        raw = source.get(name)
        return raw.strip() if raw is not None and raw.strip() else None

    host = text("BTLA_SMTP_HOST")
    if host is None:
        stray = [n for n in ("BTLA_SMTP_PORT", "BTLA_SMTP_USERNAME", "BTLA_SMTP_PASSWORD", "BTLA_SMTP_FROM")
                 if text(n) is not None]
        if stray:
            raise ConfigError(f"{stray[0]} is set but BTLA_SMTP_HOST is not: email stays off until the host is set")
        return {}
    if any(c.isspace() or c in "/\\" for c in host):
        raise ConfigError("BTLA_SMTP_HOST must be a host name or address, without spaces or slashes")
    security = _choice_setting(source, "BTLA_SMTP_SECURITY", "starttls", ("starttls", "ssl", "none"))
    port = _int_setting(source, "BTLA_SMTP_PORT", _SMTP_DEFAULT_PORTS[security], 1, 65535)
    sender = text("BTLA_SMTP_FROM")
    if sender is None:
        raise ConfigError("BTLA_SMTP_FROM is required when BTLA_SMTP_HOST is set")
    if len(sender) > 254 or not sender.isascii() or not _SENDER.match(sender):
        raise ConfigError("BTLA_SMTP_FROM must be a plain email address such as noreply@example.com")
    username, password = text("BTLA_SMTP_USERNAME"), source.get("BTLA_SMTP_PASSWORD")
    password = password if password else None
    if (username is None) != (password is None):
        raise ConfigError("BTLA_SMTP_USERNAME and BTLA_SMTP_PASSWORD must be set together")
    if security == "none" and host.lower() not in _LOOPBACK_HOSTS:
        raise ConfigError(
            "BTLA_SMTP_SECURITY=none is only allowed for a mail server on this machine "
            "(localhost, 127.0.0.1 or ::1): reset codes would otherwise cross the network unencrypted"
        )
    return {
        "smtp_host": host,
        "smtp_port": port,
        "smtp_security": security,
        "smtp_username": username,
        "smtp_password": password,
        "smtp_from": sender,
        "smtp_timeout_seconds": _int_setting(source, "BTLA_SMTP_TIMEOUT_SECONDS", 10, 1, 60),
    }


def _choice_setting(
    source: Mapping[str, str], name: str, default: str, allowed: Tuple[str, ...]
) -> str:
    """Read a setting that must be one of a few words (case-insensitive)."""
    raw = source.get(name)
    if raw is None or not raw.strip():
        return default
    value = raw.strip().lower()
    if value not in allowed:
        raise ConfigError(f"{name} must be one of {', '.join(allowed)}, got {raw.strip()!r}")
    return value


def _int_setting(
    source: Mapping[str, str], name: str, default: int, minimum: int, maximum: int
) -> int:
    """Read an integer setting and check its range."""
    raw = source.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError:
        raise ConfigError(f"{name} must be a whole number, got {raw!r}") from None
    if not minimum <= value <= maximum:
        raise ConfigError(f"{name} must be between {minimum} and {maximum}, got {value}")
    return value


def _size_setting(source: Mapping[str, str], name: str, default: int) -> int:
    """Read a size setting: bytes, or a number with a binary unit (``50MiB``). 0 = off."""
    raw = source.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return parse_byte_size(raw)
    except ValueError as exc:
        raise ConfigError(f"{name}: {exc}") from None


def maintenance_database(env: Optional[Mapping[str, str]] = None) -> Tuple[Optional[str], int]:
    """The database file and the retention (seconds) a maintenance command should assume.

    A maintenance command needs two settings, not the whole application configuration, so this
    reads only those two and an unrelated invalid setting cannot stop it. It mirrors
    ``Settings.from_env``: the database is ``BTLA_DB_PATH``, else the standard location unless
    ``BTLA_STORE_DIR`` selects file storage (then there is no database: ``None``). The retention
    is always the *database* retention (``BTLA_STORE_TTL_SECONDS``, else 30 days), because a
    database was named: the one-hour memory and file-store default must not apply to it.

    Raises:
        ConfigError: If ``BTLA_STORE_TTL_SECONDS`` is invalid.
    """
    source = os.environ if env is None else env
    db_path = (source.get("BTLA_DB_PATH") or "").strip() or None
    if db_path is None and not (source.get("BTLA_STORE_DIR") or "").strip():
        db_path = DEFAULT_DB_PATH
    ttl = _int_setting(source, "BTLA_STORE_TTL_SECONDS", DB_DEFAULT_TTL_SECONDS, 1, MAX_TTL_SECONDS)
    return db_path, ttl


_BYTE_UNITS = {"b": 1, "kib": 1024, "mib": 1024 ** 2, "gib": 1024 ** 3, "tib": 1024 ** 4}
_BYTE_SIZE_PATTERN = re.compile(r"^\s*(\d{1,19})\s*([A-Za-z]*)\s*$")


def parse_byte_size(text: str) -> int:
    """Read a size in bytes: a whole number, optionally with a binary unit.

    ``1048576``, ``1024KiB``, ``512 MiB``, ``2GiB`` and ``1TiB`` are accepted (units in any case).
    Decimal units (``MB``, ``GB``) are refused on purpose: ``512MB`` could mean 512,000,000 or
    536,870,912 bytes, and a quota should not depend on which one the reader assumed.

    Raises:
        ValueError: If the text is not a size, with a message that says what is accepted.
    """
    match = _BYTE_SIZE_PATTERN.match(text or "")
    if not match:
        raise ValueError(
            f"{text!r} is not a size; use a whole number of bytes, or a number with KiB, MiB, GiB or TiB"
        )
    number, unit = int(match.group(1)), (match.group(2) or "b").lower()
    if unit not in _BYTE_UNITS:
        raise ValueError(
            f"unknown unit {match.group(2)!r} in {text!r}; use B, KiB, MiB, GiB or TiB "
            "(decimal units such as MB and GB are not accepted)"
        )
    return number * _BYTE_UNITS[unit]


def _parse_origins(
    raw: Optional[str], default: Tuple[str, ...], allow_any: bool = False
) -> Tuple[str, ...]:
    """Parse a comma-separated origin list.

    ``*`` (every website may call the API from the user's browser) is only
    accepted when ``allow_any`` is True (``BTLA_ALLOW_ANY_ORIGIN=yes``): the API
    has no login, so it would let any page the user visits read and delete the
    saved analyses.
    """
    if raw is None or not raw.strip():
        return default
    origins: List[str] = []
    for part in raw.split(","):
        origin = part.strip()
        if not origin:
            continue
        if origin == "*" and not allow_any:
            raise ConfigError(
                "BTLA_CORS_ORIGINS: '*' would let any website the user visits read and delete "
                "the saved analyses (the API has no login). List the origins you trust, or "
                "set BTLA_ALLOW_ANY_ORIGIN=yes if you really want this"
            )
        if origin != "*" and not _ORIGIN_RE.match(origin):
            raise ConfigError(
                f"BTLA_CORS_ORIGINS: {origin!r} is not a valid origin "
                "(use scheme://host[:port] without a trailing slash, or '*')"
            )
        origins.append(origin)
    if not origins:
        return default
    return tuple(origins)


def _parse_hosts(raw: Optional[str], default: Tuple[str, ...]) -> Tuple[str, ...]:
    """Parse a comma-separated list of host names ('*' allows every host).

    Names are stored lower-case, without port and without IPv6 brackets.
    """
    if raw is None or not raw.strip():
        return default
    hosts: List[str] = []
    for part in raw.split(","):
        host = part.strip().lower()
        if not host:
            continue
        if host != "*" and not _HOST_RE.match(host):
            raise ConfigError(
                f"BTLA_ALLOWED_HOSTS: {host!r} is not a valid host name "
                "(use a name or IP address without a port, or '*')"
            )
        hosts.append(host.strip("[]"))
    return tuple(hosts) or default


def load_configured_rules(settings: Settings) -> Optional[List[Rule]]:
    """Load the rules named by ``settings.rules_file``, or None for the built-ins.

    Raises:
        src.detectors.RuleConfigError: If the rules file is invalid.
    """
    if settings.rules_file is None:
        return None
    return load_rules_file(settings.rules_file)
