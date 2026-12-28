"""Accounts logic without HTTP: password hashing, the service, SQLite ownership and the CLI."""

import io
import sqlite3
import sys

import pytest

from src.auth import passwords
from src.auth.mailer import MailerError
from src.auth.models import (
    EmailNotConfigured,
    EmailTaken,
    InvalidCredentials,
    InvalidInput,
    InvalidToken,
    LastAdmin,
    Principal,
    UserNotFound,
)
from src.auth.service import AuthService, normalise_email
from src.auth.tokens import hash_token, looks_like_token, new_token
from src.service import AnalysisRecord
from src.storage.sqlite_repository import SqliteAnalysisRepository
from src.storage.sqlite_users import MAX_SESSIONS_PER_USER, SqliteUserRepository

FAST = (1024, 8, 1)  # cheap scrypt for tests; the production cost is checked separately
GOOD = "correct horse battery"
OTHER = "another long passphrase"


class Clock:
    def __init__(self, now=1_800_000_000.0):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class Outbox:
    """A fake mailer that keeps what it was asked to send."""

    def __init__(self, fail=False):
        self.sent = []
        self.fail = fail

    def send(self, to, subject, body):
        if self.fail:
            raise MailerError("provider down")
        self.sent.append((to, subject, body))

    def last_token(self):
        body = self.sent[-1][2]
        return next(line.split(": ", 1)[1] for line in body.splitlines() if line.startswith("Reset code: "))


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def repo(tmp_path):
    return SqliteAnalysisRepository(tmp_path / "db" / "a.db")


@pytest.fixture
def users(repo):
    return SqliteUserRepository(repo)


@pytest.fixture
def outbox():
    return Outbox()


@pytest.fixture
def service(users, clock, outbox):
    return AuthService(users, clock=clock, hash_cost=FAST, max_failures=3, lockout_seconds=600,
                       session_ttl_seconds=3600, reset_ttl_seconds=900, mailer=outbox)


def make_record(analysis_id, text="x"):
    return AnalysisRecord(
        analysis_id=analysis_id, created_at="2026-12-17T00:00:00Z",
        result={"schema_version": "1.0", "source": text, "redacted": True, "total_entries": 1,
                "severity_counts": {"ERROR": 0, "WARNING": 0, "INFO": 1}, "findings": []},
        report_markdown="# " + text, report_filename=text + ".md")


def aid(n):
    return f"{n:032x}"


# --- passwords -----------------------------------------------------------------------------

def test_a_password_verifies_and_a_wrong_one_does_not():
    stored = passwords.hash_password(GOOD, *FAST)

    assert stored.startswith("scrypt$1024$8$1$")
    assert passwords.verify_password(GOOD, stored)
    assert not passwords.verify_password(GOOD + "x", stored)
    assert GOOD not in stored


def test_the_same_password_gets_a_different_hash_each_time():
    assert passwords.hash_password(GOOD, *FAST) != passwords.hash_password(GOOD, *FAST)


def test_unicode_forms_of_one_password_match():
    composed = "caf\u00e9 au lait 123"
    decomposed = "cafe\u0301 au lait 123"
    assert passwords.verify_password(decomposed, passwords.hash_password(composed, *FAST))


@pytest.mark.parametrize("stored", [
    "", "garbage", "scrypt$1$1$1$a$b", "bcrypt$1024$8$1$AAAA$BBBB",
    "scrypt$1024$8$1$!!!$!!!", "scrypt$%d$8$1$AAAAAAAAAAAAAAAAAAAAAA$%s" % (2 ** 30, "A" * 43),
    "scrypt$1000$8$1$AAAAAAAAAAAAAAAAAAAAAA$" + "A" * 43,  # N not a power of two
])
def test_a_damaged_stored_hash_fails_closed_without_raising(stored):
    assert passwords.verify_password(GOOD, stored) is False


def test_old_cheaper_hashes_are_flagged_for_an_upgrade():
    assert passwords.needs_rehash(passwords.hash_password(GOOD, *FAST)) is True
    assert passwords.needs_rehash(passwords.hash_password(GOOD, *FAST), *FAST) is False
    assert passwords.needs_rehash("garbage") is True


def test_the_production_cost_meets_the_documented_minimum():
    assert (passwords.DEFAULT_N, passwords.DEFAULT_R, passwords.DEFAULT_P) == (2 ** 15, 8, 1)
    assert passwords.verify_password(GOOD, passwords.hash_password(GOOD))


@pytest.mark.parametrize("candidate, expected", [
    ("short", "at least"),
    ("x" * 129, "at most"),
    ("password123", "too common"),
    ("aaaaaaaaaaaa", "too common"),
    ("has\x00nul-byte-12", "control"),
    (12345678901234, "must be text"),
])
def test_the_password_policy_refuses_weak_or_unusable_passwords(candidate, expected):
    assert expected in passwords.password_problem(candidate)


def test_the_policy_refuses_a_password_that_contains_the_email_and_accepts_a_good_one():
    assert "email" in passwords.password_problem("alice-is-here-99", "alice@example.com")
    assert passwords.password_problem(GOOD, "alice@example.com") is None


def test_policy_messages_never_echo_the_password():
    for candidate in ("short", "password123", "x" * 200):
        assert candidate not in passwords.password_problem(candidate)


# --- tokens --------------------------------------------------------------------------------

def test_tokens_are_random_and_only_hashes_are_comparable():
    a, b = new_token(), new_token()

    assert a != b and looks_like_token(a) and len(a) >= 40
    assert hash_token(a) != a and len(hash_token(a)) == 64
    assert not looks_like_token("short") and not looks_like_token("x" * 500) and not looks_like_token(None)
    assert not looks_like_token("a" * 30 + "' OR 1=1 --")


# --- accounts and login --------------------------------------------------------------------

def test_emails_are_normalised_and_validated():
    assert normalise_email("  Alice@Example.COM ") == "alice@example.com"
    for bad in ("", "no-at-sign", "a@b", "a b@c.de", "x@y..z", "a@@b.cd", 5, "a" * 300 + "@b.cd",
                "a@b.c\u200bd"):
        with pytest.raises(InvalidInput):
            normalise_email(bad)


def test_create_user_stores_only_a_hash_and_refuses_duplicates(service, users):
    user = service.create_user("Alice@Example.com", GOOD)

    assert user.email == "alice@example.com" and user.role == "user" and user.is_active
    assert GOOD not in user.password_hash and user.password_hash.startswith("scrypt$")
    with pytest.raises(EmailTaken):
        service.create_user("alice@example.com", OTHER)
    with pytest.raises(InvalidInput) as weak:
        service.create_user("bob@example.com", "short")
    assert weak.value.field == "password"
    with pytest.raises(InvalidInput) as role:
        service.create_user("bob@example.com", GOOD, role="root")
    assert role.value.field == "role"
    assert users.count_users() == 1


def test_login_gives_a_session_that_authenticates_until_it_expires(service, clock):
    service.create_user("alice@example.com", GOOD)

    result = service.login("ALICE@example.com", GOOD)

    assert result.principal.email == "alice@example.com"
    assert service.authenticate(result.token) == result.principal
    clock.advance(3599)
    assert service.authenticate(result.token) is not None
    clock.advance(2)
    assert service.authenticate(result.token) is None  # expired


def test_every_login_failure_is_the_same_error(service, users):
    service.create_user("alice@example.com", GOOD)
    disabled = service.create_user("off@example.com", GOOD)
    service.create_user("admin@example.com", GOOD, role="admin")
    users.update_user(disabled.user_id, None, False)

    attempts = [
        ("nobody@example.com", GOOD), ("alice@example.com", "wrong password!"),
        ("off@example.com", GOOD), ("not an email", GOOD), ("alice@example.com", ""),
        ("alice@example.com", None), (None, GOOD),
    ]
    messages = set()
    for email, password in attempts:
        with pytest.raises(InvalidCredentials) as caught:
            service.login(email, password)
        messages.add(str(caught.value))
    assert messages == {"invalid email or password"}


def test_unknown_and_known_accounts_cost_the_same_work(monkeypatch, service):
    service.create_user("alice@example.com", GOOD)
    calls = []
    real = passwords.verify_password
    monkeypatch.setattr(passwords, "verify_password", lambda p, s: calls.append(1) or real(p, s))

    for email in ("alice@example.com", "nobody@example.com", "bad-address"):
        with pytest.raises(InvalidCredentials):
            service.login(email, "wrong password!")

    assert len(calls) == 3  # a password check happens in every case, so timing does not tell


def test_the_account_locks_after_repeated_failures_and_unlocks_later(service, clock):
    service.create_user("alice@example.com", GOOD)
    for _ in range(3):
        with pytest.raises(InvalidCredentials):
            service.login("alice@example.com", "wrong password!")

    with pytest.raises(InvalidCredentials):  # locked: even the right password is refused
        service.login("alice@example.com", GOOD)
    clock.advance(601)
    assert service.login("alice@example.com", GOOD).token


def test_a_successful_login_resets_the_failure_count(service):
    service.create_user("alice@example.com", GOOD)
    for _ in range(2):
        with pytest.raises(InvalidCredentials):
            service.login("alice@example.com", "wrong password!")
    service.login("alice@example.com", GOOD)
    for _ in range(2):
        with pytest.raises(InvalidCredentials):
            service.login("alice@example.com", "wrong password!")

    assert service.login("alice@example.com", GOOD).token  # 2 + 2 failures never reached 3 in a row


def test_logout_ends_only_that_session(service):
    service.create_user("alice@example.com", GOOD)
    first, second = service.login("alice@example.com", GOOD), service.login("alice@example.com", GOOD)

    service.logout(first.token)

    assert service.authenticate(first.token) is None
    assert service.authenticate(second.token) is not None
    service.logout("garbage")  # harmless


def test_garbage_tokens_never_authenticate(service):
    for value in (None, "", "short", "a" * 30 + "'; DROP TABLE users;--", 123, "x" * 500):
        assert service.authenticate(value) is None


def test_the_number_of_live_sessions_per_user_is_capped(service):
    service.create_user("alice@example.com", GOOD)
    tokens = [service.login("alice@example.com", GOOD).token for _ in range(MAX_SESSIONS_PER_USER + 3)]

    alive = [t for t in tokens if service.authenticate(t)]
    assert len(alive) == MAX_SESSIONS_PER_USER
    assert tokens[-1] in alive and tokens[0] not in alive  # the oldest went first


def test_a_cheaper_stored_hash_is_upgraded_on_login(users, clock):
    weak = AuthService(users, clock=clock, hash_cost=FAST)
    weak.create_user("alice@example.com", GOOD)
    strong = AuthService(users, clock=clock, hash_cost=(2048, 8, 1))

    strong.login("alice@example.com", GOOD)

    assert users.get_by_email("alice@example.com").password_hash.startswith("scrypt$2048$")
    assert strong.login("alice@example.com", GOOD).token


# --- changing and resetting passwords --------------------------------------------------------

def test_changing_the_password_ends_the_other_sessions_but_keeps_this_one(service):
    user = service.create_user("alice@example.com", GOOD)
    here, there = service.login("alice@example.com", GOOD), service.login("alice@example.com", GOOD)
    principal = Principal(user.user_id, user.email, user.role)

    service.change_password(principal, GOOD, OTHER, keep_token=here.token)

    assert service.authenticate(here.token) is not None
    assert service.authenticate(there.token) is None
    with pytest.raises(InvalidCredentials):
        service.login("alice@example.com", GOOD)
    assert service.login("alice@example.com", OTHER).token


def test_changing_the_password_needs_the_current_one_and_a_good_new_one(service):
    user = service.create_user("alice@example.com", GOOD)
    principal = Principal(user.user_id, user.email, user.role)

    with pytest.raises(InvalidCredentials):
        service.change_password(principal, "not it at all!", OTHER)
    with pytest.raises(InvalidInput) as weak:
        service.change_password(principal, GOOD, "short")
    assert weak.value.field == "new_password"


def test_reset_without_a_mailer_is_reported_not_faked(users, clock):
    bare = AuthService(users, clock=clock, hash_cost=FAST)
    bare.create_user("alice@example.com", GOOD)

    assert bare.has_mailer is False
    with pytest.raises(EmailNotConfigured):
        bare.request_password_reset("alice@example.com")


def test_reset_flow_works_once_and_ends_every_session(service, outbox):
    service.create_user("alice@example.com", GOOD)
    session = service.login("alice@example.com", GOOD)

    service.request_password_reset("alice@example.com")
    token = outbox.last_token()
    service.confirm_password_reset(token, OTHER)

    assert outbox.sent[0][0] == "alice@example.com"
    assert service.authenticate(session.token) is None
    assert service.login("alice@example.com", OTHER).token
    with pytest.raises(InvalidToken):  # single use
        service.confirm_password_reset(token, "yet another passphrase")


def test_reset_gives_no_hint_about_whether_the_account_exists(service, outbox):
    service.request_password_reset("nobody@example.com")  # no error, no mail
    assert outbox.sent == []
    service.create_user("alice@example.com", GOOD)
    service.request_password_reset("alice@example.com")
    assert len(outbox.sent) == 1


def test_reset_tokens_expire_and_overlapping_requests_do_not_cancel_each_other(service, outbox, clock):
    service.create_user("alice@example.com", GOOD)
    service.request_password_reset("alice@example.com")
    first = outbox.last_token()
    service.request_password_reset("alice@example.com")
    second = outbox.last_token()

    # both emails carry a working code (they could arrive in either order)
    service.confirm_password_reset(first, OTHER)
    with pytest.raises(InvalidToken):  # using one code ends the others
        service.confirm_password_reset(second, GOOD + "!")

    service.request_password_reset("alice@example.com")
    clock.advance(901)
    with pytest.raises(InvalidToken):
        service.confirm_password_reset(outbox.last_token(), GOOD + "!")


def test_only_the_newest_few_reset_codes_stay_valid(service, outbox, clock):
    service.create_user("alice@example.com", GOOD)
    codes = []
    for _ in range(4):
        service.request_password_reset("alice@example.com")
        codes.append(outbox.last_token())
        clock.advance(61)  # past the per-account cooldown, so each request makes a code

    with pytest.raises(InvalidToken):
        service.confirm_password_reset(codes[0], OTHER)
    service.confirm_password_reset(codes[3], OTHER)


def test_a_weak_new_password_does_not_use_up_the_reset_token(service, outbox):
    service.create_user("alice@example.com", GOOD)
    service.request_password_reset("alice@example.com")
    token = outbox.last_token()

    with pytest.raises(InvalidInput):
        service.confirm_password_reset(token, "short")
    service.confirm_password_reset(token, OTHER)  # the same token still works


def test_garbage_reset_tokens_are_refused(service):
    for value in (None, "", "short", "x" * 500, 5):
        with pytest.raises(InvalidToken):
            service.confirm_password_reset(value, OTHER)


def test_a_failing_mailer_is_not_revealed_and_does_not_leak_the_token(users, clock, caplog):
    broken = AuthService(users, clock=clock, hash_cost=FAST, mailer=Outbox(fail=True))
    broken.create_user("alice@example.com", GOOD)

    with caplog.at_level("DEBUG"):
        broken.request_password_reset("alice@example.com")  # no exception for the caller

    assert "provider down" not in caplog.text and "Reset code" not in caplog.text


def test_a_disabled_account_gets_no_reset_mail(service, users, outbox):
    user = service.create_user("alice@example.com", GOOD)
    service.create_user("boss@example.com", GOOD, role="admin")
    users.update_user(user.user_id, None, False)

    service.request_password_reset("alice@example.com")

    assert outbox.sent == []


# --- administration ------------------------------------------------------------------------

def test_the_last_active_admin_cannot_be_removed_demoted_or_disabled(service, users):
    admin = service.create_user("boss@example.com", GOOD, role="admin")

    for action in (lambda: users.update_user(admin.user_id, "user", None),
                   lambda: users.update_user(admin.user_id, None, False),
                   lambda: users.delete_user(admin.user_id)):
        with pytest.raises(LastAdmin):
            action()
    assert users.get_by_id(admin.user_id).role == "admin" and users.get_by_id(admin.user_id).is_active

    second = service.create_user("deputy@example.com", GOOD, role="admin")
    users.update_user(admin.user_id, "user", None)  # fine now: another admin remains
    with pytest.raises(LastAdmin):
        users.update_user(second.user_id, "user", None)


def test_disabling_an_account_ends_its_sessions_at_once(service, users):
    service.create_user("boss@example.com", GOOD, role="admin")
    user = service.create_user("alice@example.com", GOOD)
    session = service.login("alice@example.com", GOOD)

    users.update_user(user.user_id, None, False)

    assert service.authenticate(session.token) is None
    with pytest.raises(InvalidCredentials):
        service.login("alice@example.com", GOOD)


def test_a_role_change_takes_effect_on_the_next_check(service, users):
    service.create_user("boss@example.com", GOOD, role="admin")
    user = service.create_user("alice@example.com", GOOD)
    session = service.login("alice@example.com", GOOD)
    assert service.authenticate(session.token).is_admin is False

    users.update_user(user.user_id, "admin", None)

    assert service.authenticate(session.token).is_admin is True


def test_unknown_accounts_are_reported(service, users):
    for action in (lambda: users.update_user(aid(9), "user", None), lambda: users.delete_user(aid(9)),
                   lambda: service.set_password_directly(aid(9), GOOD)):
        with pytest.raises(UserNotFound):
            action()
    with pytest.raises(InvalidInput):
        service.update_user(aid(9), "root", None)


def test_metrics_are_counts_only_and_never_contain_secrets(service, users, clock):
    admin = service.create_user("boss@example.com", GOOD, role="admin")
    service.create_user("alice@example.com", GOOD)
    session = service.login("alice@example.com", GOOD)
    with pytest.raises(InvalidCredentials):
        service.login("alice@example.com", "wrong password!")
    service.record_usage("analysis_created", admin.user_id, 1234)

    data = service.metrics()

    assert data["users"]["total"] == 2 and data["users"]["admins"] == 1
    assert data["sessions"]["active"] == 1
    assert data["events_last_24h"]["login_ok"] == 1 and data["events_last_24h"]["login_failed"] == 1
    assert data["events_last_24h"]["analysis_created"] == 1
    flat = repr(data)
    for secret in (GOOD, session.token, hash_token(session.token), "scrypt$", "alice@", "boss@"):
        assert secret not in flat


def test_usage_events_are_pruned_after_their_retention(users, clock):
    users.record_event("login_ok", None, 0, int(clock() * 1000))
    users.record_event("login_ok", None, 0, int(clock() * 1000) + 91 * 86_400_000)

    assert users.metrics(int(clock() * 1000) + 91 * 86_400_000)["events_last_7d"] == {"login_ok": 1}


# --- what is on disk ---------------------------------------------------------------------

def test_the_database_never_holds_a_password_or_a_raw_token(service, repo, outbox):
    service.create_user("alice@example.com", GOOD)
    session = service.login("alice@example.com", GOOD)
    service.request_password_reset("alice@example.com")
    reset = outbox.last_token()

    conn = sqlite3.connect(repo.path)
    dump = "\n".join(conn.iterdump())
    conn.close()
    raw = repo.path.read_bytes()

    for secret in (GOOD, session.token, reset):
        assert secret not in dump
        assert secret.encode() not in raw
    assert hash_token(session.token) in dump  # only the hash is kept


# --- ownership in the analysis repository -------------------------------------------------------

def test_each_user_sees_only_their_own_analyses(repo, service):
    alice = service.create_user("alice@example.com", GOOD)
    bob = service.create_user("bob@example.com", GOOD)
    repo.save(make_record(aid(1), "a1"), owner_id=alice.user_id)
    repo.save(make_record(aid(2), "b1"), owner_id=bob.user_id)
    repo.save(make_record(aid(3), "legacy"))  # no owner: made before accounts

    assert [i.source for i in repo.list(10, 0, owner_id=alice.user_id).items] == ["a1"]
    assert repo.list(10, 0, owner_id=alice.user_id).total == 1
    assert repo.get(aid(1), owner_id=alice.user_id) is not None
    assert repo.get(aid(1), owner_id=bob.user_id) is None  # exactly like an unknown ID
    assert repo.get(aid(3), owner_id=alice.user_id) is None  # legacy rows belong to nobody
    assert repo.delete(aid(1), owner_id=bob.user_id) is False
    assert repo.get(aid(1), owner_id=alice.user_id) is not None  # bob's attempt changed nothing
    assert repo.delete(aid(1), owner_id=alice.user_id) is True


def test_saving_with_an_existing_id_never_replaces_another_users_analysis(repo, service):
    alice = service.create_user("alice@example.com", GOOD)
    bob = service.create_user("bob@example.com", GOOD)
    repo.save(make_record(aid(1), "alices"), owner_id=alice.user_id)

    with pytest.raises(Exception):
        repo.save(make_record(aid(1), "bobs"), owner_id=bob.user_id)

    assert repo.get(aid(1), owner_id=alice.user_id).report_markdown == "# alices"


def test_eviction_is_per_user_so_one_user_cannot_push_out_anothers_history(tmp_path):
    repo = SqliteAnalysisRepository(tmp_path / "e.db", max_items=2)
    users = SqliteUserRepository(repo)
    service = AuthService(users, hash_cost=FAST)
    alice = service.create_user("alice@example.com", GOOD)
    bob = service.create_user("bob@example.com", GOOD)
    repo.save(make_record(aid(1), "a"), owner_id=alice.user_id)
    for n in range(10, 15):
        repo.save(make_record(aid(n), f"b{n}"), owner_id=bob.user_id)

    assert repo.list(10, 0, owner_id=alice.user_id).total == 1
    assert repo.list(10, 0, owner_id=bob.user_id).total == 2


def test_deleting_a_user_deletes_their_analyses_findings_and_sessions(repo, service, users):
    service.create_user("boss@example.com", GOOD, role="admin")
    alice = service.create_user("alice@example.com", GOOD)
    session = service.login("alice@example.com", GOOD)
    repo.save(make_record(aid(1)), owner_id=alice.user_id)

    users.delete_user(alice.user_id)

    assert repo.get(aid(1)) is None
    assert service.authenticate(session.token) is None
    conn = sqlite3.connect(repo.path)
    assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0
    conn.close()


def test_old_analyses_can_be_adopted_by_an_account(repo, service, users):
    alice = service.create_user("alice@example.com", GOOD)
    repo.save(make_record(aid(1), "old"))

    assert users.adopt_unowned_analyses(alice.user_id) == 1
    assert repo.get(aid(1), owner_id=alice.user_id) is not None
    with pytest.raises(UserNotFound):
        users.adopt_unowned_analyses(aid(9))


def test_the_migration_keeps_existing_rows_and_adds_the_new_tables(tmp_path):
    path = tmp_path / "old.db"
    repo = SqliteAnalysisRepository(path)
    repo.save(make_record(aid(1), "kept"))
    conn = sqlite3.connect(path)
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    versions = [r[0] for r in conn.execute("SELECT version FROM schema_migrations ORDER BY version")]
    conn.close()

    assert {"users", "sessions", "password_resets", "usage_events"} <= tables
    assert versions == [1, 2, 3]
    assert SqliteAnalysisRepository(path).get(aid(1)).report_markdown == "# kept"  # reopen is safe


# --- the command line --------------------------------------------------------------------------

def run_cli(monkeypatch, capsys, db, *argv, stdin=""):
    from src.auth.__main__ import main
    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
    code = main(["--db", str(db), "--password-stdin", *argv])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_the_cli_creates_an_admin_lists_accounts_and_resets_a_password(monkeypatch, capsys, tmp_path):
    db = tmp_path / "cli.db"

    code, out, _ = run_cli(monkeypatch, capsys, db, "create-admin", "Boss@Example.com", stdin=GOOD + "\n")
    assert code == 0 and "boss@example.com" in out and GOOD not in out
    code, out, _ = run_cli(monkeypatch, capsys, db, "list")
    assert code == 0 and "admin" in out and "boss@example.com" in out
    assert "scrypt" not in out and GOOD not in out
    code, out, _ = run_cli(monkeypatch, capsys, db, "set-password", "boss@example.com", stdin=OTHER + "\n")
    assert code == 0 and OTHER not in out

    repo = SqliteAnalysisRepository(db)
    service = AuthService(SqliteUserRepository(repo), hash_cost=FAST)
    assert service.login("boss@example.com", OTHER).principal.role == "admin"


def test_the_cli_refuses_weak_passwords_duplicates_and_unknown_accounts(monkeypatch, capsys, tmp_path):
    db = tmp_path / "cli.db"

    code, _, err = run_cli(monkeypatch, capsys, db, "create-admin", "a@example.com", stdin="short\n")
    assert code == 1 and "at least" in err
    run_cli(monkeypatch, capsys, db, "create-admin", "a@example.com", stdin=GOOD + "\n")
    code, _, err = run_cli(monkeypatch, capsys, db, "create-user", "a@example.com", stdin=GOOD + "\n")
    assert code == 1 and "already exists" in err and "a@example.com" not in err
    code, _, err = run_cli(monkeypatch, capsys, db, "set-password", "nobody@example.com", stdin=GOOD + "\n")
    assert code == 1 and "No such account" in err


# --- review hardening: policy, atomicity, stale state, snapshots --------------------------------

def test_the_password_policy_judges_the_normalised_text():
    fullwidth = "\uff50\uff41\uff53\uff53\uff57\uff4f\uff52\uff44\uff11\uff12\uff13"  # "password123"

    assert passwords.password_problem(fullwidth) is not None
    assert passwords.password_problem(GOOD) is None
    assert passwords.password_problem("\uff41" * 12) is not None  # "aaaaaaaaaaaa": repetitive


def test_unpaired_surrogates_are_refused_not_a_server_error(service):
    for bad in ("\ud800" + "x" * 12, "x" * 12 + "\udc00"):
        assert passwords.password_problem(bad) is not None
        with pytest.raises(InvalidInput):
            service.create_user("alice@example.com", bad)
        assert not passwords.verify_password(bad, passwords.hash_password(GOOD, *FAST))
    with pytest.raises(InvalidInput):
        normalise_email("a\ud800b@example.com")
    service.create_user("alice@example.com", GOOD)
    with pytest.raises(InvalidCredentials):
        service.login("alice@example.com", "\ud800" * 12)


def test_a_rejected_new_password_leaves_the_reset_code_valid(service, outbox):
    service.create_user("alice@example.com", GOOD)
    service.request_password_reset("alice@example.com")
    code = outbox.last_token()

    with pytest.raises(InvalidInput):
        service.confirm_password_reset(code, "alice-is-my-name-1")  # contains the email's name
    service.confirm_password_reset(code, OTHER)  # the same code still works


def test_a_disabled_account_cannot_be_reset_and_keeps_its_old_password(service, users, outbox):
    user = service.create_user("alice@example.com", GOOD)
    service.request_password_reset("alice@example.com")
    code = outbox.last_token()
    users.update_user(user.user_id, None, False)

    with pytest.raises(InvalidToken):
        service.confirm_password_reset(code, OTHER)

    users.update_user(user.user_id, None, True)
    service.login("alice@example.com", GOOD)  # the old password was not replaced


def test_using_a_reset_code_and_setting_the_password_happen_in_one_transaction(service, users, outbox):
    """If the account is disabled after the code was checked, neither half of the step happens."""
    user = service.create_user("alice@example.com", GOOD)
    service.request_password_reset("alice@example.com")
    digest = hash_token(outbox.last_token())
    now_ms = service.now_ms()
    new_hash = passwords.hash_password(OTHER, *FAST)
    users.update_user(user.user_id, None, False)  # disabled between the check and the change

    assert users.consume_reset_and_set_password(digest, now_ms, new_hash, "2026-12-17T00:00:00Z") is None

    users.update_user(user.user_id, None, True)
    service.login("alice@example.com", GOOD)  # the password was not replaced
    with pytest.raises(InvalidCredentials):
        service.login("alice@example.com", OTHER)


def test_a_login_cannot_start_a_session_from_a_password_that_was_just_changed(service, users, repo):
    user = service.create_user("alice@example.com", GOOD)
    real = users.get_by_email

    def read_then_change(email):
        seen = real(email)
        service.set_password_directly(user.user_id, OTHER)  # commits after the login read the account
        return seen

    users.get_by_email = read_then_change
    with pytest.raises(InvalidCredentials):
        service.login("alice@example.com", GOOD)
    users.get_by_email = real

    conn = sqlite3.connect(repo.path if hasattr(repo, "path") else repo._path)
    assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0
    conn.close()
    service.login("alice@example.com", OTHER)


def test_a_login_cannot_start_a_session_for_an_account_disabled_meanwhile(service, users):
    user = service.create_user("alice@example.com", GOOD)
    real = users.get_by_email

    def read_then_disable(email):
        seen = real(email)
        users.update_user(user.user_id, None, False)
        return seen

    users.get_by_email = read_then_disable
    with pytest.raises(InvalidCredentials):
        service.login("alice@example.com", GOOD)


def test_a_slow_password_change_cannot_overwrite_a_newer_one(service, users):
    user = service.create_user("alice@example.com", GOOD)
    principal = Principal(user.user_id, user.email, user.role)
    real = users.get_by_id

    def read_then_reset(user_id):
        seen = real(user_id)
        users.get_by_id = real  # the interfering change itself must not be intercepted
        service.set_password_directly(user_id, OTHER)  # a reset commits after the read
        return seen

    users.get_by_id = read_then_reset
    with pytest.raises(InvalidCredentials):
        service.change_password(principal, GOOD, "a brand new passphrase")
    users.get_by_id = real

    service.login("alice@example.com", OTHER)  # the newer password stands
    with pytest.raises(InvalidCredentials):
        service.login("alice@example.com", "a brand new passphrase")


def test_no_reset_code_is_made_for_an_account_disabled_meanwhile(service, users, outbox):
    user = service.create_user("alice@example.com", GOOD)
    real = users.get_by_email

    def read_then_disable(email):
        seen = real(email)
        users.update_user(user.user_id, None, False)
        return seen

    users.get_by_email = read_then_disable
    service.request_password_reset("alice@example.com")

    assert outbox.sent == []


def test_reset_mail_is_handed_to_the_dispatcher_not_sent_inline(users, clock, outbox):
    jobs = []
    service = AuthService(users, clock=clock, hash_cost=FAST, mailer=outbox, dispatch=jobs.append)
    service.create_user("alice@example.com", GOOD)

    service.request_password_reset("alice@example.com")

    assert outbox.sent == [] and len(jobs) == 1  # the request has already finished its work
    jobs[0]()
    assert len(outbox.sent) == 1


def test_admin_numbers_ignore_expired_analyses(tmp_path, clock):
    repo = SqliteAnalysisRepository(tmp_path / "e.db", ttl_seconds=3600, clock=clock)
    users = SqliteUserRepository(repo)
    service = AuthService(users, clock=clock, hash_cost=FAST)
    alice = service.create_user("alice@example.com", GOOD)
    repo.save(make_record(aid(1)), owner_id=alice.user_id)
    assert service.metrics()["analyses"]["stored"] == 1
    assert service.list_users(10, 0)[0][0][1] == 1

    clock.advance(3601)  # expired but not yet purged: users can no longer fetch it

    assert service.metrics()["analyses"] == {"stored": 0, "stored_without_owner": 0,
                                             "stored_bytes_analysed": 0}
    assert service.list_users(10, 0)[0][0][1] == 0


def test_old_usage_events_are_removed_even_when_nothing_new_happens(tmp_path, clock):
    repo = SqliteAnalysisRepository(tmp_path / "ev.db", clock=clock)
    users = SqliteUserRepository(repo)
    service = AuthService(users, clock=clock, hash_cost=FAST)
    service.create_user("alice@example.com", GOOD)
    clock.advance(91 * 86400)

    service.metrics()  # no new event is recorded here

    conn = sqlite3.connect(tmp_path / "ev.db")
    assert conn.execute("SELECT COUNT(*) FROM usage_events").fetchone()[0] == 0
    conn.close()


def test_a_second_reset_request_within_the_cooldown_sends_nothing_and_looks_the_same(service, outbox, clock):
    from src.auth.service import RESET_COOLDOWN_SECONDS
    service.create_user("alice@example.com", GOOD)
    service.create_user("bob@example.com", GOOD)

    service.request_password_reset("alice@example.com")
    first = outbox.last_token()
    for _ in range(20):  # a flood, from any number of client addresses
        service.request_password_reset("alice@example.com")
        clock.advance(1)

    assert len(outbox.sent) == 1  # one email, not 21
    service.request_password_reset("bob@example.com")  # another account is not affected
    assert len(outbox.sent) == 2 and outbox.sent[-1][0] == "bob@example.com"
    clock.advance(RESET_COOLDOWN_SECONDS)
    service.request_password_reset("alice@example.com")
    assert len(outbox.sent) == 3 and outbox.last_token() != first  # allowed again after the cooldown
    service.confirm_password_reset(first, OTHER)  # the first code is still good


def test_the_cooldown_is_decided_atomically_by_the_repository(users, clock):
    user = users.create_user("u-1", "alice@example.com", "hash", "user", "2026-12-19T00:00:00+00:00")
    expires = 10_000_000

    assert users.create_reset("h1", user.user_id, expires, min_gap_ms=60_000) is True
    assert users.create_reset("h2", user.user_id, expires + 59_999, min_gap_ms=60_000) is False
    assert users.create_reset("h3", user.user_id, expires + 60_000, min_gap_ms=60_000) is True
    assert users.create_reset("h4", user.user_id, expires + 60_001) is True  # no gap asked: as before


def test_auth_cli_falls_back_to_the_standard_database_when_only_a_store_dir_is_set(tmp_path, monkeypatch, capsys):
    from src.auth import __main__ as cli

    db = tmp_path / "standard.db"
    monkeypatch.setattr(cli, "DEFAULT_DB_PATH", str(db))
    for name in ("BTLA_DB_PATH",):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("BTLA_STORE_DIR", str(tmp_path / "files"))

    assert cli.main(["list"]) == 0
    assert db.exists()
