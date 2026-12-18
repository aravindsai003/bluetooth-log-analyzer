"""How the backend would send email, without choosing a provider.

This is the seam between what is implemented (the reset-token flow) and what needs an outside
provider (delivery). No real provider is included: with no mailer configured, the password-reset
endpoints answer ``501 email_not_configured`` instead of pretending a message was sent.

A real adapter (SMTP, or a provider's API) implements :class:`Mailer`, must never log the
message body (it holds the reset token), and is passed to ``create_app(mailer=...)``.
"""

from typing import Protocol


class MailerError(Exception):
    """Raised by a mailer when delivery failed. The message must not contain the body."""


class Mailer(Protocol):
    def send(self, to: str, subject: str, body: str) -> None:
        """Deliver one plain-text message, or raise :class:`MailerError`."""
