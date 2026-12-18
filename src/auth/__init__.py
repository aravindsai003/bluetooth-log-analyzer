"""Accounts, sessions and roles for the Bluetooth Log Analyzer backend.

Framework-free, like the analysis engine: nothing in this package imports FastAPI, so it can be
tested and reused without the web layer. The web layer (``src/web/auth_*.py``) only maps HTTP to
the :class:`~src.auth.service.AuthService`.

What is implemented here, and what depends on an outside provider:

* **Implemented and tested:** scrypt password hashing, random session tokens stored only as
  SHA-256 hashes, accounts with the roles ``user`` and ``admin``, account lockout after repeated
  failures, password change, a single-use password-reset token flow, usage events and metrics.
* **Needs a provider, not included:** actually *sending* email (reset codes). The service talks
  to the :class:`~src.auth.mailer.Mailer` interface; with none configured the reset endpoints
  answer ``501 email_not_configured``. Email OTP as a login second factor is not implemented.
"""
