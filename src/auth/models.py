"""Plain data types and domain errors of the accounts layer (no I/O, no framework)."""

from dataclasses import dataclass
from typing import Optional

ROLE_USER = "user"
ROLE_ADMIN = "admin"
ROLES = (ROLE_USER, ROLE_ADMIN)


@dataclass(frozen=True)
class User:
    """One account as stored. ``password_hash`` must never leave the backend."""

    user_id: str
    email: str
    password_hash: str
    role: str
    is_active: bool
    created_at: str
    password_changed_at: str
    last_login_at: Optional[str]
    failed_logins: int
    locked_until_ms: int


@dataclass(frozen=True)
class Principal:
    """Who a request acts as: all the rest of the backend gets to know about the caller."""

    user_id: str
    email: str
    role: str

    @property
    def is_admin(self) -> bool:
        return self.role == ROLE_ADMIN


class AuthError(Exception):
    """Base class of the expected, user-facing failures of the accounts layer.

    Messages are safe to show: they never contain a password, token or email address.
    """


class InvalidCredentials(AuthError):
    """Wrong email or password, a disabled or locked account: deliberately not distinguished."""


class InvalidToken(AuthError):
    """A password-reset token that is unknown, used or expired."""


class InvalidInput(AuthError):
    """A value that cannot be used (bad email, weak password, unknown role)."""

    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field
        self.message = message


class EmailTaken(AuthError):
    """An account with that email already exists."""


class UserNotFound(AuthError):
    """No such account."""


class PasswordChanged(InvalidCredentials):
    """The password changed between reading the account and acting on it (nothing was changed)."""


class LastAdmin(AuthError):
    """The change would leave the system without an active administrator."""


class EmailNotConfigured(AuthError):
    """Password reset needs a mailer and none is configured."""


def public_user(user: "User") -> dict:
    """What the API may say about an account. Never the hash, the lockout counters or tokens."""
    return {
        "user_id": user.user_id,
        "email": user.email,
        "role": user.role,
        "is_active": user.is_active,
        "created_at": user.created_at,
        "last_login_at": user.last_login_at,
    }
