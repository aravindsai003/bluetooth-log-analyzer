"""Command-line account administration: ``python -m src.auth <command>``.

This is how the first administrator is created (the HTTP API has no unauthenticated way to make
one) and how a lost admin password is recovered. It works on the database file directly, so run
it as the same user that runs the server. Passwords are read from the terminal (or from standard
input with ``--password-stdin``), never from the command line, so they do not end up in shell
history or the process list.

Commands:
  create-admin EMAIL            create an administrator account
  create-user EMAIL             create a normal account
  set-password EMAIL            set a new password (ends the account's sessions)
  list                          list accounts (no passwords or hashes are ever shown)
  adopt-old-analyses EMAIL      give analyses made before accounts existed to this account
"""

import argparse
import getpass
import os
import sys
from typing import List, Optional

from src.auth.models import AuthError, InvalidInput, ROLE_ADMIN, ROLE_USER
from src.auth.service import AuthService
from src.config import DEFAULT_DB_PATH, ConfigError, Settings
from src.storage.base import StorageError
from src.storage.sqlite_repository import SqliteAnalysisRepository
from src.storage.sqlite_users import SqliteUserRepository


def _read_password(from_stdin: bool, confirm: bool = True) -> str:
    if from_stdin:
        return sys.stdin.readline().rstrip("\r\n")
    first = getpass.getpass("Password: ")
    if confirm and getpass.getpass("Repeat the password: ") != first:
        raise InvalidInput("password", "The two passwords do not match.")
    return first


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m src.auth", description=__doc__.split("\n\n")[0])
    parser.add_argument("--db", help="database file (default: BTLA_DB_PATH, else the standard location)")
    parser.add_argument("--password-stdin", action="store_true",
                        help="read the password from standard input (for scripts)")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("create-admin", "create-user", "set-password", "adopt-old-analyses"):
        commands.add_parser(name).add_argument("email")
    commands.add_parser("list")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        settings = Settings.from_env(default_db_path=DEFAULT_DB_PATH)
        path = args.db or settings.db_path or DEFAULT_DB_PATH
        # This program is not the server: it must never delete analyses. Opening the repository
        # purges expired ones with the retention it is given, and this program cannot know the
        # server's (it may run without the service's environment), so purging is off. The settings
        # are passed so the counts `list` shows use the same retention as the server when the
        # environment is the same.
        analyses = SqliteAnalysisRepository(
            path, max_items=settings.store_max_items, ttl_seconds=settings.store_ttl_seconds,
            purge_on_open=False,
        )
        users = SqliteUserRepository(analyses)
        service = AuthService(
            users, session_ttl_seconds=settings.session_ttl_seconds,
            max_failures=settings.login_max_failures, lockout_seconds=settings.login_lockout_seconds)
        if args.command in ("create-admin", "create-user"):
            role = ROLE_ADMIN if args.command == "create-admin" else ROLE_USER
            user = service.create_user(args.email, _read_password(args.password_stdin), role)
            print(f"Created {role} account {user.email} (id {user.user_id}).")
        elif args.command == "set-password":
            user = service.find_by_email(args.email)
            if user is None:
                print("No such account.", file=sys.stderr)
                return 1
            service.set_password_directly(user.user_id, _read_password(args.password_stdin))
            print(f"Password changed for {user.email}; its sessions were ended.")
        elif args.command == "adopt-old-analyses":
            user = service.find_by_email(args.email)
            if user is None:
                print("No such account.", file=sys.stderr)
                return 1
            print(f"{users.adopt_unowned_analyses(user.user_id)} analyses now belong to {user.email}.")
        else:
            rows, total = service.list_users(1000, 0)
            for user, stored in rows:
                state = "active" if user.is_active else "disabled"
                print(f"{user.role:5} {state:8} {user.email}  ({stored} analyses)  id {user.user_id}")
            print(f"{total} account(s).")
        return 0
    except AuthError as exc:
        print(f"Error: {getattr(exc, 'message', None) or exc}", file=sys.stderr)
        return 1
    except (ConfigError, StorageError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
