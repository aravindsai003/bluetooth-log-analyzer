"""Run the whole app with one command: ``python -m src.web``.

It starts the API and serves the web app from the same server, so there is
one process, one port and one origin (no CORS setup):

    python -m src.web
    open http://127.0.0.1:8000/?mode=live

``uvicorn src.web.main:app`` still starts the API alone, as before.
"""

import argparse
import sys
from pathlib import Path
from typing import List, Optional, Sequence

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000
_LOOPBACK = {"127.0.0.1", "localhost", "::1"}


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
    parser.add_argument("--api-only", action="store_true",
                        help="do not serve the web app, only /api (like uvicorn src.web.main:app)")
    return parser


def startup_lines(host: str, port: int, api_only: bool) -> List[str]:
    """The text shown before the server starts (kept separate so it can be tested)."""
    shown = DEFAULT_HOST if host in ("0.0.0.0", "::") else host
    base = f"http://{shown}:{port}"
    lines = []
    if api_only:
        lines.append(f"Bluetooth Log Analyzer API: {base}/api/health")
    else:
        lines.append(f"Bluetooth Log Analyzer: open {base}/?mode=live")
        lines.append(f"API health check:       {base}/api/health")
    if host not in _LOOPBACK:
        lines.append(
            "WARNING: listening beyond this computer. There is no login, so anyone who "
            "can reach this address can upload logs and read results."
        )
    return lines


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)

    # Imported here so --help works even if the web dependencies are missing.
    try:
        import uvicorn

        from src.config import ConfigError
        from src.detectors import RuleConfigError
        from src.web.app import create_app
    except ImportError as exc:
        print(f"error: missing a dependency ({exc}). Run: pip install -r requirements.txt",
              file=sys.stderr)
        return 2

    try:
        app = create_app(web_dir=None if args.api_only else default_web_dir())
    except (ConfigError, RuleConfigError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    for line in startup_lines(args.host, args.port, args.api_only):
        print(line, file=sys.stderr if line.startswith("WARNING") else sys.stdout, flush=True)
    uvicorn.run(app, host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    sys.exit(main())
