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
BTLA_MAX_RESULT_ENTRIES  2000        Log entries returned per result (errors and
                                     warnings are kept first)
BTLA_STORE_MAX_ITEMS     100 / 1000  Results kept (oldest dropped); 1000 when a
                                     database is used
BTLA_STORE_TTL_SECONDS   3600 / 30d  How long a result stays available (up to 366
                                     days); 30 days when a database is used
BTLA_DB_PATH             (none)      SQLite database file for saved analyses and
                                     history; survives restarts. ``python -m
                                     src.web`` defaults it to DEFAULT_DB_PATH
BTLA_STORE_DIR           (none)      Folder of JSON files to keep results in
                                     instead (ignored when BTLA_DB_PATH is set)
BTLA_RULES_FILE          (none)      JSON rules file replacing the built-in rules
BTLA_CORS_ORIGINS        localhost   Comma-separated browser origins allowed to
                                     call the API, e.g. ``https://app.example``
======================== =========== ==========================================
"""

import os
import re
from dataclasses import dataclass
from typing import List, Mapping, Optional, Tuple

from src.detectors import Rule, load_rules_file

MIB = 1024 * 1024

# Where ``python -m src.web`` keeps the history database unless told otherwise.
DEFAULT_DB_PATH = "~/.local/share/bluetooth-log-analyzer/analyses.db"
# Retention defaults that apply when a database is used (memory keeps 100 for an hour).
DB_DEFAULT_MAX_ITEMS = 1000
DB_DEFAULT_TTL_SECONDS = 30 * 24 * 3600
MAX_TTL_SECONDS = 366 * 24 * 3600

DEFAULT_CORS_ORIGINS: Tuple[str, ...] = (
    "http://localhost:3000",
    "http://127.0.0.1:3000",
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:8080",
    "http://127.0.0.1:8080",
)

_ORIGIN_RE = re.compile(r"^https?://[A-Za-z0-9.-]+(?::\d{1,5})?\Z")


class ConfigError(Exception):
    """Raised when a setting has an invalid value."""


@dataclass(frozen=True)
class Settings:
    """All tunable limits and options for the backend."""

    max_upload_bytes: int = 5 * MIB
    max_line_length: int = 4096
    top_n: int = 5
    max_errors: int = 10
    max_result_entries: int = 2000
    store_max_items: int = 100
    store_ttl_seconds: int = 3600
    store_dir: Optional[str] = None
    db_path: Optional[str] = None
    rules_file: Optional[str] = None
    cors_origins: Tuple[str, ...] = DEFAULT_CORS_ORIGINS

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
        origins = _parse_origins(source.get("BTLA_CORS_ORIGINS"), defaults.cors_origins)
        rules_file = (source.get("BTLA_RULES_FILE") or "").strip() or None
        store_dir = (source.get("BTLA_STORE_DIR") or "").strip() or None
        db_path = (source.get("BTLA_DB_PATH") or "").strip() or None
        if db_path is None and store_dir is None:
            db_path = default_db_path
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
            rules_file=rules_file,
            cors_origins=origins,
        )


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


def _parse_origins(raw: Optional[str], default: Tuple[str, ...]) -> Tuple[str, ...]:
    """Parse a comma-separated origin list ('*' allows every origin)."""
    if raw is None or not raw.strip():
        return default
    origins: List[str] = []
    for part in raw.split(","):
        origin = part.strip()
        if not origin:
            continue
        if origin != "*" and not _ORIGIN_RE.match(origin):
            raise ConfigError(
                f"BTLA_CORS_ORIGINS: {origin!r} is not a valid origin "
                "(use scheme://host[:port] without a trailing slash, or '*')"
            )
        origins.append(origin)
    if not origins:
        return default
    return tuple(origins)


def load_configured_rules(settings: Settings) -> Optional[List[Rule]]:
    """Load the rules named by ``settings.rules_file``, or None for the built-ins.

    Raises:
        src.detectors.RuleConfigError: If the rules file is invalid.
    """
    if settings.rules_file is None:
        return None
    return load_rules_file(settings.rules_file)
