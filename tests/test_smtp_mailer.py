"""The SMTP mailer: settings, message contents, encryption rules, what an error may say,
a real conversation with a local mail server, and the wiring into the app."""

import dataclasses
import smtplib
import socketserver
import ssl
import threading
import time

import pytest

from src.auth.mailer import MailerError
from src.auth.smtp_mailer import SmtpMailer
from src.config import ConfigError, Settings

BODY = "Reset code: SECRET-RESET-CODE-1234\nIt works once."
PASSWORD = "hunter2-mail-password"
ENV = {"BTLA_SMTP_HOST": "smtp.example.com", "BTLA_SMTP_FROM": "noreply@example.com"}


class FakeSmtp:
    """Records what the mailer does, in order. ``plan`` makes chosen calls fail."""

    instances = []
    plan = {}

    def __init__(self, host, port, timeout=None, context=None):
        self.args = (host, port, timeout, context)
        self.calls = []
        self.messages = []
        self.attempted = []
        FakeSmtp.instances.append(self)

    def _step(self, name, *args):
        self.calls.append(name)
        failure = FakeSmtp.plan.get(name)
        if failure is not None:
            raise failure

    def ehlo(self):
        self._step("ehlo")

    def starttls(self, context=None):
        self.context = context
        self._step("starttls")

    def login(self, user, password):
        self.login_args = (user, password)
        self._step("login")

    def send_message(self, message):
        self.attempted.append(message)
        self._step("send_message")
        self.messages.append(message)

    def quit(self):
        self._step("quit")

    def close(self):
        self.calls.append("close")


@pytest.fixture(autouse=True)
def fresh_fake():
    FakeSmtp.instances, FakeSmtp.plan = [], {}


def mailer(**kw):
    kw.setdefault("security", "starttls")
    return SmtpMailer("smtp.example.com", 587, "noreply@example.com",
                      smtp_class=FakeSmtp, smtp_ssl_class=FakeSmtp, **kw)


# --- settings ---------------------------------------------------------------------------------

def test_without_a_host_there_is_no_email_and_the_defaults_are_unchanged():
    settings = Settings.from_env({})

    assert settings.smtp_host is None and settings.smtp_from is None
    assert (settings.smtp_port, settings.smtp_security, settings.smtp_timeout_seconds) == (None, "starttls", 10)


def test_a_complete_configuration_is_read_and_the_default_port_follows_the_security():
    settings = Settings.from_env({**ENV, "BTLA_SMTP_USERNAME": "u", "BTLA_SMTP_PASSWORD": PASSWORD})

    assert (settings.smtp_host, settings.smtp_port, settings.smtp_security) == ("smtp.example.com", 587, "starttls")
    assert (settings.smtp_username, settings.smtp_password) == ("u", PASSWORD)
    assert Settings.from_env({**ENV, "BTLA_SMTP_SECURITY": "ssl"}).smtp_port == 465
    assert Settings.from_env({**ENV, "BTLA_SMTP_SECURITY": "SSL", "BTLA_SMTP_PORT": "2465"}).smtp_port == 2465


def test_the_password_never_appears_in_the_settings_text():
    settings = Settings.from_env({**ENV, "BTLA_SMTP_USERNAME": "u", "BTLA_SMTP_PASSWORD": PASSWORD})

    assert PASSWORD not in repr(settings) and PASSWORD not in str(settings)
    assert PASSWORD not in repr(dataclasses.replace(settings, smtp_port=25))


@pytest.mark.parametrize("env, text", [
    ({"BTLA_SMTP_HOST": "smtp.example.com"}, "BTLA_SMTP_FROM is required"),
    ({**ENV, "BTLA_SMTP_FROM": "not an address"}, "plain email address"),
    ({**ENV, "BTLA_SMTP_FROM": "a@example.com\r\nBcc: x@example.com"}, "plain email address"),
    ({**ENV, "BTLA_SMTP_FROM": "Name <a@example.com>"}, "plain email address"),
    ({**ENV, "BTLA_SMTP_USERNAME": "u"}, "set together"),
    ({**ENV, "BTLA_SMTP_PASSWORD": PASSWORD}, "set together"),
    ({**ENV, "BTLA_SMTP_SECURITY": "tls"}, "BTLA_SMTP_SECURITY must be one of"),
    ({**ENV, "BTLA_SMTP_SECURITY": "none"}, "only allowed for a mail server on this machine"),
    ({**ENV, "BTLA_SMTP_PORT": "0"}, "between 1 and 65535"),
    ({**ENV, "BTLA_SMTP_PORT": "abc"}, "whole number"),
    ({**ENV, "BTLA_SMTP_TIMEOUT_SECONDS": "61"}, "between 1 and 60"),
    ({**ENV, "BTLA_SMTP_HOST": "smtp.example.com/evil"}, "without spaces or slashes"),
    ({"BTLA_SMTP_FROM": "noreply@example.com"}, "BTLA_SMTP_HOST is not"),
    ({"BTLA_SMTP_PASSWORD": PASSWORD}, "BTLA_SMTP_HOST is not"),
])
def test_bad_mail_settings_are_refused_with_a_clear_message(env, text):
    with pytest.raises(ConfigError) as caught:
        Settings.from_env(env)

    assert text in str(caught.value)
    assert PASSWORD not in str(caught.value)


def test_plain_mail_is_allowed_only_for_a_server_on_this_machine():
    for host in ("localhost", "127.0.0.1", "::1"):
        settings = Settings.from_env({**ENV, "BTLA_SMTP_HOST": host, "BTLA_SMTP_SECURITY": "none"})
        assert settings.smtp_security == "none" and settings.smtp_port == 25


# --- the conversation with the server ---------------------------------------------------------

def test_starttls_encrypts_before_logging_in_and_before_sending():
    mailer(username="u", password=PASSWORD).send("alice@example.com", "Subject", BODY)

    server = FakeSmtp.instances[0]
    assert server.calls == ["ehlo", "starttls", "ehlo", "login", "send_message", "quit"]
    assert isinstance(server.context, ssl.SSLContext) and server.context.verify_mode == ssl.CERT_REQUIRED
    assert server.context.check_hostname is True
    assert server.login_args == ("u", PASSWORD)


def test_ssl_mode_uses_an_encrypted_connection_from_the_start_with_verification():
    mailer(security="ssl").send("alice@example.com", "Subject", BODY)

    server = FakeSmtp.instances[0]
    assert server.calls == ["ehlo", "send_message", "quit"]
    context = server.args[3]
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname is True


def test_no_login_is_attempted_without_an_account():
    mailer().send("alice@example.com", "Subject", BODY)

    assert "login" not in FakeSmtp.instances[0].calls


def test_a_server_that_does_not_offer_starttls_is_never_used_in_plain_text():
    FakeSmtp.plan["starttls"] = smtplib.SMTPNotSupportedError("STARTTLS extension not supported by server.")

    with pytest.raises(MailerError):
        mailer(username="u", password=PASSWORD).send("alice@example.com", "Subject", BODY)

    server = FakeSmtp.instances[0]
    assert "login" not in server.calls and "send_message" not in server.calls  # no password, no code sent


def test_the_timeout_is_passed_to_the_connection():
    mailer(timeout=7).send("alice@example.com", "Subject", BODY)

    assert FakeSmtp.instances[0].args[2] == 7


# --- the message itself -----------------------------------------------------------------------

def test_the_message_has_the_expected_headers_and_the_body_as_plain_text():
    mailer().send("alice@example.com", "Your password reset code", BODY)

    message = FakeSmtp.instances[0].messages[0]
    assert message["From"] == "noreply@example.com" and message["To"] == "alice@example.com"
    assert message["Subject"] == "Your password reset code"
    assert message["Date"] and message["Message-ID"].endswith("@example.com>")
    assert not message.is_multipart() and message.get_content_type() == "text/plain"
    assert "SECRET-RESET-CODE-1234" in message.get_content()
    assert set(message.keys()) == {"Content-Type", "Content-Transfer-Encoding", "MIME-Version",
                                   "From", "To", "Subject", "Date", "Message-ID"}


@pytest.mark.parametrize("recipient", [
    "alice@example.com\r\nBcc: attacker@example.com",
    "alice@example.com\nBcc: attacker@example.com",
    "alice@example.com, attacker@example.com",
    "alice@example.com;attacker@example.com",
    "Alice <alice@example.com>",
    "alice example@example.com",
    "alice@@example.com",
    "@example.com",
    "alice@",
    "",
])
def test_a_recipient_that_could_add_headers_or_recipients_is_refused_before_connecting(recipient):
    with pytest.raises(MailerError):
        mailer().send(recipient, "Subject", BODY)

    assert FakeSmtp.instances == []


def test_a_subject_with_a_line_break_is_refused_before_connecting():
    with pytest.raises(MailerError):
        mailer().send("alice@example.com", "Hi\r\nBcc: attacker@example.com", BODY)

    assert FakeSmtp.instances == []


def test_a_bad_sender_or_half_an_account_is_a_programming_error_at_construction():
    with pytest.raises(ValueError):
        SmtpMailer("h", 587, "bad sender")
    with pytest.raises(ValueError):
        SmtpMailer("h", 587, "a@example.com", username="u")
    with pytest.raises(ValueError):
        SmtpMailer("h", 587, "a@example.com", security="plain")


# --- what an error may say --------------------------------------------------------------------

@pytest.mark.parametrize("step, failure", [
    ("ehlo", smtplib.SMTPServerDisconnected("Connection unexpectedly closed: " + BODY)),
    ("starttls", smtplib.SMTPNotSupportedError("no tls " + BODY)),
    ("login", smtplib.SMTPAuthenticationError(535, ("bad login " + PASSWORD).encode())),
    ("send_message", smtplib.SMTPRecipientsRefused({"alice@example.com": (550, b"no such user " + BODY.encode())})),
    ("send_message", smtplib.SMTPDataError(554, ("rejected: " + BODY).encode())),
    ("ehlo", ConnectionRefusedError(111, "refused " + BODY)),
    ("ehlo", TimeoutError("timed out " + BODY)),
    ("starttls", ssl.SSLCertVerificationError(1, "certificate verify failed " + PASSWORD)),
])
def test_an_error_never_contains_the_body_the_password_or_the_servers_words(step, failure):
    FakeSmtp.plan[step] = failure

    with pytest.raises(MailerError) as caught:
        mailer(username="u", password=PASSWORD).send("alice@example.com", "Subject", BODY)

    text = str(caught.value)
    assert "SECRET-RESET-CODE" not in text and PASSWORD not in text and "no such user" not in text
    assert "rejected" not in text and "bad login" not in text
    assert caught.value.__cause__ is None and caught.value.__suppress_context__


def test_a_refusal_reports_the_code_and_a_wrong_password_says_so_plainly():
    FakeSmtp.plan["send_message"] = smtplib.SMTPDataError(554, b"nope")
    with pytest.raises(MailerError, match="SMTP code 554"):
        mailer().send("alice@example.com", "Subject", BODY)

    FakeSmtp.plan = {"login": smtplib.SMTPAuthenticationError(535, b"x")}
    with pytest.raises(MailerError, match="account name and password"):
        mailer(username="u", password=PASSWORD).send("alice@example.com", "Subject", BODY)


def test_the_connection_is_closed_after_a_failure_and_a_failing_quit_changes_nothing():
    FakeSmtp.plan["send_message"] = smtplib.SMTPDataError(554, b"nope")
    with pytest.raises(MailerError):
        mailer().send("alice@example.com", "Subject", BODY)
    assert FakeSmtp.instances[0].calls[-1] == "quit"

    FakeSmtp.instances, FakeSmtp.plan = [], {"quit": smtplib.SMTPServerDisconnected("gone")}
    mailer().send("alice@example.com", "Subject", BODY)  # delivered; the failed goodbye is ignored
    assert FakeSmtp.instances[0].calls[-2:] == ["quit", "close"] and FakeSmtp.instances[0].messages


# --- a real conversation over a socket --------------------------------------------------------

class _MiniSmtp(socketserver.StreamRequestHandler):
    """Just enough SMTP (no TLS, no AUTH) to see exactly what goes over the wire."""

    def handle(self):
        server = self.server
        write = lambda line: (self.wfile.write(line.encode() + b"\r\n"), self.wfile.flush())
        write("220 mini ESMTP")
        in_data = False
        for raw in self.rfile:
            line = raw.decode().rstrip("\r\n")
            server.transcript.append(line)
            if in_data:
                if line == ".":
                    in_data = False
                    write("250 queued")
                continue
            command = line.split(" ", 1)[0].upper()
            if command == "EHLO":
                write("250 mini")
            elif command in ("MAIL", "RCPT", "RSET", "NOOP"):
                write("250 ok")
            elif command == "DATA":
                in_data = True
                write("354 go on")
            elif command == "QUIT":
                write("221 bye")
                return
            else:
                write("502 not implemented")


@pytest.fixture
def mini_server():
    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _MiniSmtp)
    server.daemon_threads = True
    server.transcript = []
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()


def test_a_real_message_goes_over_the_wire_with_the_right_envelope_and_content(mini_server):
    port = mini_server.server_address[1]
    settings = Settings.from_env({"BTLA_SMTP_HOST": "127.0.0.1", "BTLA_SMTP_PORT": str(port),
                                  "BTLA_SMTP_SECURITY": "none", "BTLA_SMTP_FROM": "noreply@example.com"})

    SmtpMailer.from_settings(settings).send("alice@example.com", "Your password reset code", BODY)

    wire = "\n".join(mini_server.transcript)
    commands = [line.lower() for line in mini_server.transcript]
    assert "mail from:<noreply@example.com>" in commands and "rcpt to:<alice@example.com>" in commands
    assert sum(c.startswith("rcpt to") for c in commands) == 1
    assert "Subject: Your password reset code" in wire and "SECRET-RESET-CODE-1234" in wire
    assert "bcc" not in wire.lower()
    assert not any(c.startswith(("auth", "starttls")) for c in commands)


def test_a_server_that_is_not_there_gives_a_short_error_not_a_traceback_with_the_body():
    port = _free_port()
    settings = Settings.from_env({"BTLA_SMTP_HOST": "127.0.0.1", "BTLA_SMTP_PORT": str(port),
                                  "BTLA_SMTP_SECURITY": "none", "BTLA_SMTP_FROM": "noreply@example.com",
                                  "BTLA_SMTP_TIMEOUT_SECONDS": "2"})

    with pytest.raises(MailerError) as caught:
        SmtpMailer.from_settings(settings).send("alice@example.com", "Subject", BODY)

    assert "could not reach the mail server" in str(caught.value) and "SECRET" not in str(caught.value)


def test_from_settings_refuses_settings_without_a_host():
    with pytest.raises(ValueError):
        SmtpMailer.from_settings(Settings())


def _free_port():
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# --- wired into the app -----------------------------------------------------------------------

def test_the_app_sends_reset_codes_through_the_configured_server_and_never_returns_them(tmp_path, monkeypatch):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient
    from src.auth.service import AuthService
    from src.storage.sqlite_repository import SqliteAnalysisRepository
    from src.storage.sqlite_users import SqliteUserRepository
    from src.web.app import create_app

    monkeypatch.setattr(smtplib, "SMTP", FakeSmtp)
    settings = Settings.from_env({**ENV, "BTLA_SMTP_USERNAME": "u", "BTLA_SMTP_PASSWORD": PASSWORD,
                                  "BTLA_AUTH_MODE": "required", "BTLA_DB_PATH": str(tmp_path / "a.db")})
    store = SqliteAnalysisRepository(settings.db_path)
    AuthService(SqliteUserRepository(store), hash_cost=(1024, 8, 1)).create_user(
        "alice@example.com", "correct horse battery")
    client = TestClient(create_app(settings, store=store), base_url="http://localhost")

    assert client.get("/api/auth/config").json()["password_reset_available"] is True
    known = client.post("/api/auth/password-reset/request", json={"email": "alice@example.com"})
    unknown = client.post("/api/auth/password-reset/request", json={"email": "ghost@example.com"})

    assert known.status_code == unknown.status_code == 202 and known.json() == unknown.json()
    deadline = time.time() + 5
    while not [m for s in FakeSmtp.instances for m in s.messages] and time.time() < deadline:
        time.sleep(0.02)
    messages = [m for s in FakeSmtp.instances for m in s.messages]
    assert len(messages) == 1 and messages[0]["To"] == "alice@example.com"
    code = next(l.split(": ", 1)[1] for l in messages[0].get_content().splitlines() if l.startswith("Reset code"))
    assert code not in known.text and code not in unknown.text and PASSWORD not in known.text
    assert FakeSmtp.instances[0].login_args == ("u", PASSWORD)
    assert client.post("/api/auth/password-reset/confirm",
                       json={"token": code, "new_password": "another long passphrase"}).status_code == 204


def test_without_a_mail_host_the_app_still_answers_501(tmp_path):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient
    from src.web.app import create_app

    settings = Settings.from_env({"BTLA_AUTH_MODE": "required", "BTLA_DB_PATH": str(tmp_path / "a.db")})
    client = TestClient(create_app(settings), base_url="http://localhost")

    assert client.get("/api/auth/config").json()["password_reset_available"] is False
    response = client.post("/api/auth/password-reset/request", json={"email": "alice@example.com"})
    assert response.status_code == 501 and response.json()["error"]["code"] == "email_not_configured"


def test_a_failing_mail_server_still_answers_202_and_nothing_secret_reaches_the_log(tmp_path, monkeypatch, caplog):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    import logging
    from fastapi.testclient import TestClient
    from src.auth.service import AuthService
    from src.storage.sqlite_repository import SqliteAnalysisRepository
    from src.storage.sqlite_users import SqliteUserRepository
    from src.web.app import create_app

    monkeypatch.setattr(smtplib, "SMTP", FakeSmtp)
    FakeSmtp.plan["send_message"] = smtplib.SMTPDataError(554, ("rejected " + BODY).encode())
    settings = Settings.from_env({**ENV, "BTLA_SMTP_USERNAME": "u", "BTLA_SMTP_PASSWORD": PASSWORD,
                                  "BTLA_AUTH_MODE": "required", "BTLA_DB_PATH": str(tmp_path / "a.db")})
    store = SqliteAnalysisRepository(settings.db_path)
    AuthService(SqliteUserRepository(store), hash_cost=(1024, 8, 1)).create_user(
        "alice@example.com", "correct horse battery")
    client = TestClient(create_app(settings, store=store), base_url="http://localhost")

    with caplog.at_level(logging.DEBUG):
        response = client.post("/api/auth/password-reset/request", json={"email": "alice@example.com"})
        deadline = time.time() + 5
        while not (FakeSmtp.instances and FakeSmtp.instances[0].calls[-1:] == ["quit"]) and time.time() < deadline:
            time.sleep(0.02)
        time.sleep(0.1)

    assert response.status_code == 202 and response.json() == {"status": "accepted"}
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert "MailerError" in logged  # the failure is recorded, by class name only
    attempted = FakeSmtp.instances[0].attempted
    assert len(attempted) == 1  # a real reset code really was in the message that failed
    code = next(l.split(": ", 1)[1] for l in attempted[0].get_content().splitlines() if l.startswith("Reset code"))
    for secret in (PASSWORD, code, "rejected", "alice@example.com"):
        assert secret not in logged


# --- review follow-ups: constructor guards, address rules, port default --------------------------

def test_the_mailer_itself_refuses_plain_smtp_to_another_machine_even_with_hand_built_settings():
    with pytest.raises(ValueError, match="only allowed for a server on this machine"):
        SmtpMailer("smtp.example.com", 25, "a@example.com", security="none")
    with pytest.raises(ValueError):
        SmtpMailer.from_settings(Settings(smtp_host="smtp.example.com", smtp_from="a@example.com",
                                          smtp_security="none"))
    SmtpMailer("localhost", 25, "a@example.com", security="none")  # this machine is fine


def test_a_context_that_does_not_verify_the_server_is_refused():
    weak = ssl.create_default_context()
    weak.check_hostname = False
    weak.verify_mode = ssl.CERT_NONE
    with pytest.raises(ValueError, match="verify"):
        SmtpMailer("smtp.example.com", 587, "a@example.com", ssl_context=weak)
    half = ssl.create_default_context()
    half.check_hostname = False
    half.verify_mode = ssl.CERT_REQUIRED
    with pytest.raises(ValueError, match="host name"):
        SmtpMailer("smtp.example.com", 587, "a@example.com", ssl_context=half)
    SmtpMailer("smtp.example.com", 587, "a@example.com", ssl_context=ssl.create_default_context())


def test_an_address_with_an_apostrophe_is_valid_and_gets_its_mail():
    mailer().send("o'brien@example.com", "Subject", BODY)

    assert FakeSmtp.instances[0].messages[0]["To"] == "o'brien@example.com"
    assert Settings.from_env({**ENV, "BTLA_SMTP_FROM": "o'brien@example.com"}).smtp_from == "o'brien@example.com"


def test_non_ascii_addresses_are_refused_up_front_and_documented_as_unsupported():
    with pytest.raises(MailerError, match="plain email address"):
        mailer().send("jos\u00e9@example.com", "Subject", BODY)
    assert FakeSmtp.instances == []
    with pytest.raises(ConfigError):
        Settings.from_env({**ENV, "BTLA_SMTP_FROM": "jos\u00e9@example.com"})


def test_an_overlong_sender_is_a_settings_error_not_a_crash_at_startup():
    long_sender = "a" * 250 + "@example.com"

    with pytest.raises(ConfigError, match="plain email address"):
        Settings.from_env({**ENV, "BTLA_SMTP_FROM": long_sender})


def test_a_hand_built_ssl_setting_without_a_port_uses_the_ssl_port():
    FakeSmtp.instances.clear()
    settings = Settings(smtp_host="smtp.example.com", smtp_from="a@example.com", smtp_security="ssl")
    built = SmtpMailer.from_settings(dataclasses.replace(settings))

    assert settings.smtp_port is None and built._port == 465
    assert SmtpMailer.from_settings(dataclasses.replace(settings, smtp_security="starttls"))._port == 587
    assert SmtpMailer.from_settings(dataclasses.replace(settings, smtp_port=2525))._port == 2525
