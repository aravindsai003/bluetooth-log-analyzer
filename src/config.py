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
BTLA_STORE_MAX_ITEMS     100         Results kept in memory (oldest dropped)
BTLA_STORE_TTL_SECONDS   3600        How long a result stays available
BTLA_STORE_DIR           (none)      Folder to keep results in, so they survive
                                     a restart (default: memory only)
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
    rules_file: Optional[str] = None
    cors_origins: Tuple[str, ...] = DEFAULT_CORS_ORIGINS

    @classmethod
    def from_env(cls, env: Optional[Mapping[str, str]] = None) -> "Settings":
        """Build settings from environment variables.

        Args:
            env: Mapping to read from; defaults to ``os.environ``.

        Raises:
            ConfigError: If a value is missing its type or outside its range.
        """
        source = os.environ if env is None else env
        defaults = cls()
        origins = _parse_origins(source.get("BTLA_CORS_ORIGINS"), defaults.cors_origins)
        rules_file = (source.get("BTLA_RULES_FILE") or "").strip() or None
        store_dir = (source.get("BTLA_STORE_DIR") or "").strip() or None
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
                source, "BTLA_STORE_MAX_ITEMS", defaults.store_max_items, 1, 10000
            ),
            store_ttl_seconds=_int_setting(
                source, "BTLA_STORE_TTL_SECONDS", defaults.store_ttl_seconds, 1, 7 * 24 * 3600
            ),
            store_dir=store_dir,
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
