"""Run the whole app with one command: ``python -m src.web``.

It starts the API and serves the web app from the same server, so there is
one process, one port and one origin (no CORS setup):

    python -m src.web
    open http://127.0.0.1:8000/?mode=live

``uvicorn src.web.main:app`` still starts the API alone, as before.
"""

import argparse
import dataclasses
import ipaddress
import os
import sys
from pathlib import Path
from typing import List, Mapping, Optional, Sequence

from src.config import DEFAULT_ALLOWED_HOSTS, DEFAULT_DB_PATH, Settings

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000


def is_loopback_host(host: str) -> bool:
    """True if ``host`` can only be reached from this computer (``localhost`` or a loopback address)."""
    if host.strip().lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip().strip("[]")).is_loopback
    except ValueError:
        return False


def allow_remote_settings(
    settings: Settings, host: str, env: Optional[Mapping[str, str]] = None
) -> Settings:
    """Settings for a server that was deliberately opened to the network.

    The ``Host`` check (see :mod:`src.web.guard`) would otherwise refuse every
    request that does not say ``localhost``. Unless ``BTLA_ALLOWED_HOSTS`` is set,
    the address the server listens on is allowed too; listening on every
    interface (``0.0.0.0`` or ``::``) cannot know its own names, so any is allowed.
    """
    source = os.environ if env is None else env
    if (source.get("BTLA_ALLOWED_HOSTS") or "").strip():
        return settings
    if host in ("0.0.0.0", "::", ""):
        return dataclasses.replace(settings, allowed_hosts=("*",))
    return dataclasses.replace(
        settings, allowed_hosts=tuple(DEFAULT_ALLOWED_HOSTS) + (host.strip("[]").lower(),)
    )


def default_web_dir() -> Path:
    """The ``web/`` folder next to ``src/`` in this repository."""
    return Path(__file__).resolve().parents[2] / "web"


def _port(value: str) -> int:
    try:
        port = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{value!r} is not a whole number") from None
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("the port must be between 1 and 65535")
    return port


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m src.web",
        description="Serve the Bluetooth Log Analyzer web app and its API from one server.",
        epilog="Settings (upload limit, results folder, rules file, ...) come from "
        "BTLA_* environment variables; see docs/api-contract.md.",
    )
    parser.add_argument("--host", default=DEFAULT_HOST,
                        help=f"address to listen on (default {DEFAULT_HOST}, this computer only)")
    parser.add_argument("--port", type=_port, default=DEFAULT_PORT,
                        help=f"port to listen on (default {DEFAULT_PORT})")
    parser.add_argument("--allow-remote", action="store_true",
                        help="allow --host to be an address other computers can reach. There is no "
                        "login: anyone who can reach it can read and delete every saved analysis")
    parser.add_argument("--api-only", action="store_true",
                        help="do not serve the web app, only /api (like uvicorn src.web.main:app)")
    parser.add_argument("--in-memory", action="store_true",
                        help="keep analyses in memory only (nothing is saved; BTLA_DB_PATH and "
                        "BTLA_STORE_DIR are ignored)")
    return parser


def build_settings(in_memory: bool, env: Optional[Mapping[str, str]] = None) -> Settings:
    """Settings for this launcher.

    Unless ``BTLA_DB_PATH`` or ``BTLA_STORE_DIR`` says otherwise, analyses are
    saved in the history database at :data:`src.config.DEFAULT_DB_PATH`.
    ``in_memory`` turns saving off, whatever the environment says.

    Raises:
        src.config.ConfigError: If a ``BTLA_*`` variable has an invalid value.
    """
    source = dict(os.environ if env is None else env)
    if in_memory:
        source.pop("BTLA_DB_PATH", None)
        source.pop("BTLA_STORE_DIR", None)
        return Settings.from_env(source)
    return Settings.from_env(source, default_db_path=DEFAULT_DB_PATH)


def _duration(seconds: int) -> str:
    if seconds % 86400 == 0:
        days = seconds // 86400
        return f"{days} day" + ("" if days == 1 else "s")
    if seconds % 3600 == 0:
        hours = seconds // 3600
        return f"{hours} hour" + ("" if hours == 1 else "s")
    return f"{seconds} seconds"


def describe_storage(settings: Settings) -> str:
    """One line saying where analyses go and how long they are kept."""
    kept = f"kept {_duration(settings.store_ttl_seconds)}, newest {settings.store_max_items}"
    if settings.db_path is not None:
        return f"Analyses are saved in {os.path.expanduser(settings.db_path)} ({kept})"
    if settings.store_dir is not None:
        return f"Analyses are saved as files in {os.path.expanduser(settings.store_dir)} ({kept})"
    return f"Analyses are kept in memory only and are lost when the server stops ({kept})"


def startup_lines(
    host: str, port: int, api_only: bool, storage: Optional[str] = None
) -> List[str]:
    """The text shown before the server starts (kept separate so it can be tested)."""
    shown = DEFAULT_HOST if host in ("0.0.0.0", "::") else host
    base = f"http://{shown}:{port}"
    lines = []
    if api_only:
        lines.append(f"Bluetooth Log Analyzer API: {base}/api/health")
    else:
        lines.append(f"Bluetooth Log Analyzer: open {base}/?mode=live")
        lines.append(f"API health check:       {base}/api/health")
    if storage:
        lines.append(storage)
    if not is_loopback_host(host):
        lines.append(
            "WARNING: listening beyond this computer. There is no login, so anyone who "
            "can reach this address can upload logs and list, read and delete every saved analysis."
        )
    return lines


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)

    if not is_loopback_host(args.host) and not args.allow_remote:
        print(
            f"error: refusing to listen on {args.host!r}, which other computers can reach. The "
            "app has no login, so anyone who can reach it could read and delete every saved "
            "analysis. Use the default (127.0.0.1), or add --allow-remote if you really mean it.",
            file=sys.stderr,
        )
        return 2

    # Imported here so --help works even if the web dependencies are missing.
    try:
        import uvicorn

        from src.config import ConfigError
        from src.detectors import RuleConfigError
        from src.web.app import create_app
        from src.web.site import PUBLIC_SITE_RULES
    except ImportError as exc:
        print(f"error: missing a dependency ({exc}). Run: pip install -r requirements.txt",
              file=sys.stderr)
        return 2

    try:
        settings = build_settings(args.in_memory)
        if args.allow_remote:
            settings = allow_remote_settings(settings, args.host)
        app = create_app(
            settings=settings,
            web_dir=None if args.api_only else default_web_dir(),
            # Only the files the app loads; not web/tests, web/docs, web/dev or the kit demo.
            site_rules=PUBLIC_SITE_RULES,
        )
    except (ConfigError, RuleConfigError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    for line in startup_lines(args.host, args.port, args.api_only, describe_storage(settings)):
        print(line, file=sys.stderr if line.startswith("WARNING") else sys.stdout, flush=True)
    # proxy_headers=False: the rate limiter must see the real TCP peer. With uvicorn's default, a
    # request from 127.0.0.1 could make it believe any client address via X-Forwarded-For.
    uvicorn.run(app, host=args.host, port=args.port, proxy_headers=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
