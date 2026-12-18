"""Random bearer tokens. Only their SHA-256 hash is ever stored.

A token is 256 bits from the operating system's CSPRNG, so a fast hash is enough (there is
nothing to brute-force, unlike a password); a database leak then does not hand out usable
sessions or reset tokens.
"""

import hashlib
import hmac
import secrets

TOKEN_BYTES = 32
_MAX_TOKEN_CHARS = 128  # anything longer cannot be one of ours


def new_token() -> str:
    return secrets.token_urlsafe(TOKEN_BYTES)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def looks_like_token(value: object) -> bool:
    """Cheap shape check so garbage never reaches the database."""
    return (isinstance(value, str) and 20 <= len(value) <= _MAX_TOKEN_CHARS
            and all(c.isalnum() or c in "-_" for c in value))


def same_hash(a: str, b: str) -> bool:
    return hmac.compare_digest(a, b)
