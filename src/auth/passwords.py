"""Password hashing (scrypt, standard library) and the password policy.

Hashes are strings ``scrypt$N$r$p$<salt>$<hash>`` (URL-safe base64, no padding), so the cost
parameters travel with each hash and can be raised later without breaking old passwords
(:func:`needs_rehash`). Nothing here logs or returns a password.
"""

import base64
import binascii
import hashlib
import hmac
import secrets
import unicodedata
from typing import Optional, Tuple

SCHEME = "scrypt"
# OWASP's minimum for scrypt is N=2^15, r=8, p=1 (about 32 MiB of memory, tens of milliseconds).
DEFAULT_N = 2 ** 15
DEFAULT_R = 8
DEFAULT_P = 1
KEY_BYTES = 32
SALT_BYTES = 16

# A hash read back from the database is trusted, but a damaged or tampered row must not be able
# to make the server allocate gigabytes, so the parameters are bounded before use.
_MAX_N = 2 ** 20
_MAX_R = 32
_MAX_P = 16
_MAX_MEMORY = 256 * 1024 * 1024

MIN_PASSWORD_LENGTH = 10
MAX_PASSWORD_LENGTH = 128  # characters; also bounds the work an attacker can make us do

# Length matters more than composition rules (NIST SP 800-63B), but the most common choices that
# still satisfy a length rule are refused. A small list, not a breach database: see the README.
_COMMON_PASSWORDS = frozenset({
    "password12", "password123", "password1234", "1234567890", "12345678910", "qwertyuiop",
    "qwerty12345", "letmein1234", "iloveyou123", "admin12345", "administrator", "welcome1234",
    "changeme123", "abcdefghij", "0123456789", "1q2w3e4r5t", "passw0rd123", "p@ssw0rd123",
    "bluetooth123", "bluetoothlog",
})


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _prepare(password: str) -> bytes:
    """NFKC-normalise, so the same password typed on another keyboard or OS still matches."""
    return unicodedata.normalize("NFKC", password).encode("utf-8")


def _scrypt(password: bytes, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(password, salt=salt, n=n, r=r, p=p, dklen=KEY_BYTES,
                          maxmem=_MAX_MEMORY)


def hash_password(password: str, n: int = DEFAULT_N, r: int = DEFAULT_R, p: int = DEFAULT_P) -> str:
    """Return a salted scrypt hash of ``password``."""
    salt = secrets.token_bytes(SALT_BYTES)
    digest = _scrypt(_prepare(password), salt, n, r, p)
    return f"{SCHEME}${n}${r}${p}${_b64(salt)}${_b64(digest)}"


def _parse(stored: str) -> Optional[Tuple[int, int, int, bytes, bytes]]:
    try:
        scheme, n, r, p, salt, digest = stored.split("$")
        n, r, p = int(n), int(r), int(p)
        salt_bytes, digest_bytes = _unb64(salt), _unb64(digest)
    except (ValueError, AttributeError, binascii.Error):
        return None
    if scheme != SCHEME:
        return None
    if not (2 <= n <= _MAX_N and n & (n - 1) == 0 and 1 <= r <= _MAX_R and 1 <= p <= _MAX_P):
        return None
    if len(digest_bytes) != KEY_BYTES or not 8 <= len(salt_bytes) <= 64:
        return None
    return n, r, p, salt_bytes, digest_bytes


def verify_password(password: str, stored: str) -> bool:
    """True if ``password`` matches ``stored``. Never raises for a malformed ``stored``."""
    parsed = _parse(stored)
    if parsed is None:
        return False
    n, r, p, salt, expected = parsed
    try:
        actual = _scrypt(_prepare(password), salt, n, r, p)
    except (ValueError, MemoryError, UnicodeError):  # UnicodeError: a lone surrogate cannot be hashed
        return False
    return hmac.compare_digest(actual, expected)


def needs_rehash(stored: str, n: int = DEFAULT_N, r: int = DEFAULT_R, p: int = DEFAULT_P) -> bool:
    """True if ``stored`` was made with weaker parameters than the current ones."""
    parsed = _parse(stored)
    if parsed is None:
        return True
    return (parsed[0], parsed[1], parsed[2]) != (n, r, p) and (
        parsed[0] < n or parsed[1] < r or parsed[2] < p)


def password_problem(password: object, email: str = "") -> Optional[str]:
    """The reason ``password`` is not acceptable, or None. The message never echoes it."""
    if not isinstance(password, str):
        return "The password must be text."
    if any(unicodedata.category(c) in ("Cc", "Cs") for c in password):  # control, lone surrogate
        return "The password must not contain control characters."
    # Judge the text that will actually be hashed (NFKC), or a look-alike form could slip a banned
    # password past the rules.
    password = unicodedata.normalize("NFKC", password)
    if any(unicodedata.category(c) == "Cc" for c in password):
        return "The password must not contain control characters."
    length = len(password)
    if length < MIN_PASSWORD_LENGTH:
        return f"The password must be at least {MIN_PASSWORD_LENGTH} characters long."
    if length > MAX_PASSWORD_LENGTH:
        return f"The password must be at most {MAX_PASSWORD_LENGTH} characters long."
    lowered = password.lower()
    if lowered in _COMMON_PASSWORDS or len(set(lowered)) < 4:
        return "That password is too common or too repetitive."
    local = email.split("@", 1)[0].lower()
    if email and (lowered == email.lower() or (len(local) >= 4 and local in lowered)):
        return "The password must not contain the email address."
    return None
