"""Password-reset email over SMTP, using only the standard library.

This implements :class:`src.auth.mailer.Mailer`. Rules it keeps:

* The mail account name and password come from ``BTLA_SMTP_*`` environment variables
  (see ``src.config``), never from code or files in the repository.
* A message body holds a reset code, so it is never logged, and no :class:`MailerError`
  message contains the body, the password or the server's reply text.
* The connection is encrypted (``starttls`` or ``ssl``). If the server does not offer STARTTLS the
  send fails: it is never silently downgraded to plain text. Certificates are verified.
* Addresses and header values are checked, so a value cannot add headers (header injection).
"""

import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from typing import Callable, Optional

from src.auth.mailer import MailerError
from src.config import Settings

# One plain address: ASCII only (SMTPUTF8 is not supported), no spaces, double quotes, angle
# brackets, commas or control characters. An apostrophe is allowed (O'Brien@example.com is valid).
_BAD_ADDRESS_CHARS = set(' \t\r\n<>,;"()[]\\')
_LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "::1")
_DEFAULT_PORTS = {"starttls": 587, "ssl": 465, "none": 25}


def _is_plain_address(value: object) -> bool:
    if not isinstance(value, str) or not 3 <= len(value) <= 254 or not value.isascii():
        return False
    if any(c in _BAD_ADDRESS_CHARS or ord(c) < 32 or ord(c) == 127 for c in value):
        return False
    local, _, domain = value.partition("@")
    return bool(local) and bool(domain) and "@" not in domain


class SmtpMailer:
    """Sends one plain-text message per call through an SMTP server."""

    def __init__(
        self,
        host: str,
        port: int,
        sender: str,
        *,
        security: str = "starttls",
        username: Optional[str] = None,
        password: Optional[str] = None,
        timeout: float = 10,
        ssl_context: Optional[ssl.SSLContext] = None,
        smtp_class: Optional[Callable[..., smtplib.SMTP]] = None,
        smtp_ssl_class: Optional[Callable[..., smtplib.SMTP]] = None,
    ) -> None:
        if security not in ("starttls", "ssl", "none"):
            raise ValueError("security must be starttls, ssl or none")
        if not _is_plain_address(sender):
            raise ValueError("the sender must be a plain email address")
        if (username is None) != (password is None):
            raise ValueError("username and password must be given together")
        if security == "none" and host.lower() not in _LOOPBACK_HOSTS:
            raise ValueError("plain (unencrypted) SMTP is only allowed for a server on this machine")
        if ssl_context is not None and (ssl_context.verify_mode != ssl.CERT_REQUIRED
                                        or not ssl_context.check_hostname):
            raise ValueError("the SSL context must verify the server certificate and host name")
        self._host, self._port, self._sender = host, port, sender
        self._security, self._username, self._password = security, username, password
        self._timeout = timeout
        self._context = ssl_context
        self._smtp_class = smtp_class or smtplib.SMTP
        self._smtp_ssl_class = smtp_ssl_class or smtplib.SMTP_SSL

    @classmethod
    def from_settings(cls, settings: Settings) -> "SmtpMailer":
        """Build from validated settings (``settings.smtp_host`` must be set)."""
        if not settings.smtp_host or not settings.smtp_from:
            raise ValueError("BTLA_SMTP_HOST and BTLA_SMTP_FROM are not set")
        return cls(
            settings.smtp_host,
            settings.smtp_port or _DEFAULT_PORTS.get(settings.smtp_security, 587),
            settings.smtp_from,
            security=settings.smtp_security,
            username=settings.smtp_username,
            password=settings.smtp_password,
            timeout=settings.smtp_timeout_seconds,
        )

    def _message(self, to: str, subject: str, body: str) -> EmailMessage:
        if not _is_plain_address(to):
            raise MailerError("the recipient is not a plain email address")
        message = EmailMessage()
        try:
            message["From"] = self._sender
            message["To"] = to
            message["Subject"] = subject
        except ValueError:  # a header value with a line break
            raise MailerError("a header value is not allowed") from None
        message["Date"] = formatdate(localtime=False)
        message["Message-ID"] = make_msgid(domain=self._sender.rpartition("@")[2])
        message.set_content(body)
        return message

    def send(self, to: str, subject: str, body: str) -> None:
        """Deliver one message, or raise :class:`MailerError` (without the body in its text)."""
        message = self._message(to, subject, body)
        try:
            self._deliver(message)
        except smtplib.SMTPAuthenticationError:  # before SMTPResponseException, its parent class
            raise MailerError("the mail server did not accept the account name and password") from None
        except smtplib.SMTPResponseException as exc:
            raise MailerError(f"the mail server refused the message (SMTP code {exc.smtp_code})") from None
        except smtplib.SMTPException as exc:
            raise MailerError(f"SMTP delivery failed ({type(exc).__name__})") from None
        except OSError as exc:  # connection refused, timeout, DNS, TLS verification
            raise MailerError(f"could not reach the mail server ({type(exc).__name__})") from None

    def _deliver(self, message: EmailMessage) -> None:
        if self._security == "ssl":
            context = self._context or ssl.create_default_context()
            client = self._smtp_ssl_class(self._host, self._port, timeout=self._timeout, context=context)
        else:
            client = self._smtp_class(self._host, self._port, timeout=self._timeout)
        try:
            client.ehlo()
            if self._security == "starttls":
                # Raises SMTPNotSupportedError if the server does not offer it: no plain-text fallback.
                client.starttls(context=self._context or ssl.create_default_context())
                client.ehlo()
            if self._username is not None:
                client.login(self._username, self._password)
            client.send_message(message)
        finally:
            try:
                client.quit()
            except (smtplib.SMTPException, OSError):
                client.close()
