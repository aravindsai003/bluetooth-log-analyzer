"""The accounts logic: registration, login, sessions, roles, password reset, metrics.

Framework-free and storage-agnostic (it talks to a repository object), so it is tested without
HTTP. Security rules it enforces, each covered by tests:

* Passwords are only ever stored as salted scrypt hashes; a password never appears in a return
  value, an exception message, a log line or an event.
* Login answers the same way (:class:`InvalidCredentials`) for an unknown email, a wrong
  password, a disabled account and a locked account, and does the same password work in each
  case, so neither the response nor its timing tells which one it was.
* After ``max_failures`` wrong passwords an account is locked for ``lockout_seconds``.
* Session and reset tokens are 256-bit random values stored only as hashes; a reset token works
  once, expires, and a successful reset ends every session of the account.
* An administrator cannot remove, demote or disable the last active administrator.
"""

import logging
import re
import time
import unicodedata
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from src.auth import passwords
from src.auth.mailer import Mailer, MailerError
from src.auth.models import (
    EmailNotConfigured,
    EmailTaken,
    InvalidCredentials,
    InvalidInput,
    InvalidToken,
    Principal,
    ROLE_ADMIN,
    ROLE_USER,
    ROLES,
    User,
    UserNotFound,
)
from src.auth.tokens import hash_token, looks_like_token, new_token
from src.storage.base import format_utc

logger = logging.getLogger("btla.auth")

EVENT_LOGIN_OK = "login_ok"
EVENT_LOGIN_FAILED = "login_failed"
EVENT_USER_CREATED = "user_created"
EVENT_ANALYSIS_CREATED = "analysis_created"
EVENT_ANALYSIS_DELETED = "analysis_deleted"
EVENT_RESET_REQUESTED = "password_reset_requested"
RESET_COOLDOWN_SECONDS = 60  # at most one reset email per account per this long (anti inbox flooding)
EVENT_RESET_DONE = "password_reset_done"
EVENT_PASSWORD_CHANGED = "password_changed"

_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s.]+(\.[^@\s.]+)+$")
MAX_EMAIL_LENGTH = 254


def normalise_email(value: object) -> str:
    """Lower-case, trimmed email; raises :class:`InvalidInput` if it cannot be one."""
    if not isinstance(value, str):
        raise InvalidInput("email", "The email must be text.")
    email = unicodedata.normalize("NFKC", value).strip().lower()
    if (not email or len(email) > MAX_EMAIL_LENGTH or not _EMAIL.match(email)
            or any(unicodedata.category(c) in ("Cc", "Cf", "Cs", "Zs", "Zl", "Zp") for c in email)):
        raise InvalidInput("email", "That does not look like an email address.")
    return email


@dataclass(frozen=True)
class LoginResult:
    token: str
    expires_at: str
    principal: Principal


class AuthService:
    """Accounts on top of a user repository (see ``src.storage.sqlite_users``)."""

    def __init__(
        self,
        users: Any,
        *,
        clock: Callable[[], float] = time.time,
        session_ttl_seconds: int = 8 * 3600,
        reset_ttl_seconds: int = 1800,
        max_failures: int = 5,
        lockout_seconds: int = 900,
        mailer: Optional[Mailer] = None,
        hash_cost: Optional[Tuple[int, int, int]] = None,
        dispatch: Optional[Callable[[Callable[[], None]], None]] = None,
    ) -> None:
        self._users = users
        self._clock = clock
        self._session_ttl = session_ttl_seconds
        self._reset_ttl = reset_ttl_seconds
        self._max_failures = max_failures
        self._lockout_ms = lockout_seconds * 1000
        self._mailer = mailer
        self._cost = hash_cost or (passwords.DEFAULT_N, passwords.DEFAULT_R, passwords.DEFAULT_P)
        self._dispatch = dispatch or (lambda job: job())  # how email sending is run (inline by default)
        # Made now, not on the first failed login, so no failed login is slower than another.
        self._dummy_hash = self._hash(uuid.uuid4().hex)
        try:
            self._users.purge_old_events(self._now_ms())
        except Exception as exc:  # noqa: BLE001 - cleanup is best effort
            logger.error("Could not clean up old usage events: %s", type(exc).__name__)

    # --- helpers -----------------------------------------------------------------------------
    @property
    def has_mailer(self) -> bool:
        return self._mailer is not None

    def _now_ms(self) -> int:
        return int(self._clock() * 1000)

    def now_ms(self) -> int:
        """The service's clock, in Unix milliseconds (for callers that compare with stored times)."""
        return self._now_ms()

    def _now_iso(self) -> str:
        return format_utc(self._clock())

    def _hash(self, password: str) -> str:
        return passwords.hash_password(password, *self._cost)

    def _burn_a_verification(self, password: str) -> None:
        """Do the work of checking a password when there is no real hash to check against."""
        passwords.verify_password(password if isinstance(password, str) else "", self._dummy_hash)

    @staticmethod
    def principal_of(user: User) -> Principal:
        return Principal(user.user_id, user.email, user.role)

    def _event(self, kind: str, user_id: Optional[str], amount: int = 0) -> None:
        """Best effort: counting something must never make the action itself fail."""
        try:
            self._users.record_event(kind, user_id, amount, self._now_ms())
        except Exception as exc:  # noqa: BLE001 - never log the message: it may hold data
            logger.error("Could not record a usage event: %s", type(exc).__name__)

    def record_usage(self, kind: str, user_id: Optional[str], amount: int = 0) -> None:
        self._event(kind, user_id, amount)

    # --- accounts ----------------------------------------------------------------------------
    def create_user(self, email: object, password: object, role: str = ROLE_USER) -> User:
        """Create an account. Raises InvalidInput (email, password, role) or EmailTaken."""
        address = normalise_email(email)
        if role not in ROLES:
            raise InvalidInput("role", "The role must be 'user' or 'admin'.")
        problem = passwords.password_problem(password, address)
        if problem:
            raise InvalidInput("password", problem)
        user = self._users.create_user(
            uuid.uuid4().hex, address, self._hash(str(password)), role, self._now_iso())
        self._event(EVENT_USER_CREATED, user.user_id)
        return user

    def login(self, email: object, password: object) -> LoginResult:
        """Check the credentials and start a session. Raises InvalidCredentials for any failure."""
        try:
            address = normalise_email(email)
        except InvalidInput:
            self._burn_a_verification(str(password))
            raise InvalidCredentials("invalid email or password") from None
        if (not isinstance(password, str) or not password
                or len(password) > passwords.MAX_PASSWORD_LENGTH * 2
                or any(unicodedata.category(c) == "Cs" for c in password)):
            self._burn_a_verification("")
            raise InvalidCredentials("invalid email or password")
        user = self._users.get_by_email(address)
        if user is None:
            self._burn_a_verification(password)
            self._event(EVENT_LOGIN_FAILED, None)
            raise InvalidCredentials("invalid email or password")
        correct = passwords.verify_password(password, user.password_hash)
        now = self._now_ms()
        locked = user.locked_until_ms > now
        if not correct or locked or not user.is_active:
            if not correct and not locked and user.is_active:
                self._users.register_failed_login(
                    user.user_id, self._max_failures, self._lockout_ms, now)
            self._event(EVENT_LOGIN_FAILED, user.user_id)
            raise InvalidCredentials("invalid email or password")
        token = new_token()
        expires = now + self._session_ttl * 1000
        # Only if the account is still active with the password we just checked: a password change
        # or a disable that committed meanwhile must not be undone by this login.
        if not self._users.create_session(hash_token(token), user.user_id, now, expires,
                                          user.password_hash):
            self._event(EVENT_LOGIN_FAILED, user.user_id)
            raise InvalidCredentials("invalid email or password")
        self._users.record_successful_login(user.user_id, self._now_iso())
        if passwords.needs_rehash(user.password_hash, *self._cost):
            self._users.upgrade_password_hash(user.user_id, user.password_hash, self._hash(password))
        self._event(EVENT_LOGIN_OK, user.user_id)
        return LoginResult(token, format_utc(expires / 1000), self.principal_of(user))

    def authenticate(self, token: object) -> Optional[Principal]:
        """The principal a bearer token stands for, or None."""
        if not looks_like_token(token):
            return None
        user = self._users.user_for_session(hash_token(str(token)), self._now_ms())
        return self.principal_of(user) if user else None

    def logout(self, token: object) -> None:
        if looks_like_token(token):
            self._users.delete_session(hash_token(str(token)))

    def change_password(self, principal: Principal, current: object, new: object,
                        keep_token: Optional[str] = None) -> None:
        """Change one's own password; every other session of the account is ended."""
        user = self._users.get_by_id(principal.user_id)
        if user is None:
            raise UserNotFound("no such account")
        if not isinstance(current, str) or not passwords.verify_password(current, user.password_hash):
            raise InvalidCredentials("the current password is wrong")
        problem = passwords.password_problem(new, user.email)
        if problem:
            raise InvalidInput("new_password", problem)
        keep = hash_token(keep_token) if keep_token and looks_like_token(keep_token) else None
        self._users.set_password(user.user_id, self._hash(str(new)), self._now_iso(), True, keep,
                                 expect_hash=user.password_hash)
        self._event(EVENT_PASSWORD_CHANGED, user.user_id)

    # --- password reset (delivery needs a mailer; see src/auth/mailer.py) ---------------------
    def request_password_reset(self, email: object) -> None:
        """Mail a reset token to the account, if it exists. Says nothing about whether it does.

        Raises:
            EmailNotConfigured: If no mailer is set up (the only case the caller can learn from).
            InvalidInput: If ``email`` is not an email address at all.
        """
        if self._mailer is None:
            raise EmailNotConfigured("password reset by email is not set up on this server")
        address = normalise_email(email)
        user = self._users.get_by_email(address)
        if user is None or not user.is_active:
            return
        token = new_token()
        if not self._users.create_reset(hash_token(token), user.user_id,
                                        self._now_ms() + self._reset_ttl * 1000, user.password_hash,
                                        min_gap_ms=min(RESET_COOLDOWN_SECONDS, self._reset_ttl) * 1000):
            # The account changed under us (disabled, password changed), or a code was made for it
            # less than RESET_COOLDOWN_SECONDS ago: send nothing. The answer stays the same either way.
            return
        self._event(EVENT_RESET_REQUESTED, user.user_id)
        body = (
            "A password reset was requested for your Bluetooth Log Analyzer account.\n\n"
            f"Reset code: {token}\n\n"
            f"It works once and expires in {self._reset_ttl // 60} minutes. "
            "If you did not ask for it, ignore this message."
        )
        mailer, address = self._mailer, user.email

        def send() -> None:
            try:
                mailer.send(address, "Your password reset code", body)
            except MailerError as exc:
                logger.error("Password reset email could not be sent: %s", type(exc).__name__)
            except Exception as exc:  # noqa: BLE001
                logger.error("Password reset email failed: %s", type(exc).__name__)

        self._dispatch(send)  # a slow mail server must not make known addresses answer slower

    def confirm_password_reset(self, token: object, new_password: object) -> None:
        """Set a new password with a reset token (once). Ends all sessions of the account."""
        if not looks_like_token(token):
            raise InvalidToken("the reset code is invalid or has expired")
        # Check the password first, so a weak one does not use up the single-use token.
        probe = passwords.password_problem(new_password, "")
        if probe:
            raise InvalidInput("new_password", probe)
        digest = hash_token(str(token))
        user_id = self._users.peek_reset(digest, self._now_ms())  # not used up yet
        user = self._users.get_by_id(user_id) if user_id else None
        if user is None or not user.is_active:
            raise InvalidToken("the reset code is invalid or has expired")
        if passwords.password_problem(new_password, user.email):
            # A rejected password leaves the code valid, so the user can try another one.
            raise InvalidInput("new_password", "The password must not contain the email address.")
        # Using up the code and setting the password are one transaction.
        done = self._users.consume_reset_and_set_password(
            digest, self._now_ms(), self._hash(str(new_password)), self._now_iso())
        if done is None:
            raise InvalidToken("the reset code is invalid or has expired")
        self._event(EVENT_RESET_DONE, done)

    # --- administration ----------------------------------------------------------------------
    def list_users(self, limit: int, offset: int) -> Tuple[List[Tuple[User, int]], int]:
        return self._users.list_users(limit, offset)

    def update_user(self, user_id: str, role: Optional[str], is_active: Optional[bool]) -> User:
        if role is not None and role not in ROLES:
            raise InvalidInput("role", "The role must be 'user' or 'admin'.")
        return self._users.update_user(user_id, role, is_active)

    def delete_user(self, user_id: str) -> None:
        self._users.delete_user(user_id)

    def set_password_directly(self, user_id: str, new_password: str) -> None:
        """Administrative reset from the command line (no old password, no email)."""
        user = self._users.get_by_id(user_id)
        if user is None:
            raise UserNotFound("no such account")
        problem = passwords.password_problem(new_password, user.email)
        if problem:
            raise InvalidInput("password", problem)
        self._users.set_password(user_id, self._hash(new_password), self._now_iso(), True)

    def find_by_email(self, email: object) -> Optional[User]:
        return self._users.get_by_email(normalise_email(email))

    def metrics(self) -> Dict[str, Any]:
        now = self._now_ms()
        data = self._users.metrics(now)
        data["generated_at"] = format_utc(now / 1000)
        return data
