"""The JSON examples quoted in docs/api-contract.md.

Every example is produced by running the real code, never typed by hand:

* the analysis result and the error bodies come from the service layer,
* the health body comes from ``src.contract``.

``tests/test_contract.py`` fails if the document and these values differ.
If you change the engine on purpose, regenerate the document's examples with::

    python -m tests.contract_examples

and paste each printed block over the matching one in the document (each
block is introduced by an ``<!-- example:NAME -->`` comment).
"""

import json
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict

from src.auth.models import public_user
from src.auth.service import AuthService
from src.compare import compare_results
from src.config import DB_DEFAULT_TTL_SECONDS, Settings
from src.contract import (
    CODE_CONFLICT,
    CODE_EMAIL_NOT_CONFIGURED,
    CODE_INVALID_CREDENTIALS,
    CODE_INVALID_TOKEN,
    CODE_RATE_LIMITED,
    CODE_UNAUTHORIZED,
    MESSAGE_CONFLICT_EMAIL,
    MESSAGE_EMAIL_NOT_CONFIGURED,
    MESSAGE_INVALID_CREDENTIALS,
    MESSAGE_INVALID_TOKEN,
    MESSAGE_RATE_LIMITED,
    MESSAGE_UNAUTHORIZED,
    CODE_BUSY,
    CODE_STORAGE_FULL,
    CODE_REQUEST_TIMEOUT,
    CODE_FORBIDDEN,
    CODE_INTERNAL_ERROR,
    CODE_INVALID_REQUEST,
    CODE_METHOD_NOT_ALLOWED,
    CODE_MISSING_FILE,
    CODE_NOT_FOUND,
    MESSAGE_BUSY,
    MESSAGE_STORAGE_FULL,
    MESSAGE_TIMEOUT_IDLE,
    MESSAGE_FORBIDDEN_HOST,
    MESSAGE_INTERNAL_ERROR,
    MESSAGE_INVALID_LIMIT,
    MESSAGE_INVALID_REQUEST,
    MESSAGE_METHOD_NOT_ALLOWED,
    MESSAGE_MISSING_FILE,
    MESSAGE_NOT_FOUND,
    compare_report_link,
    error_body,
    health_body,
    list_body,
)
from src.detectors import DEFAULT_RULES
from src.service import UploadError, analyze_upload
from src.storage.base import ResultPage, listed_from_record
from src.storage.sqlite_repository import SqliteAnalysisRepository
from src.storage.sqlite_users import SqliteUserRepository

ROOT = Path(__file__).resolve().parent.parent
DOC_PATH = ROOT / "docs" / "api-contract.md"
EXAMPLE_ID = "0123456789abcdef0123456789abcdef"
EXAMPLE_TIME = datetime(2026, 12, 11, 5, 30, 0, tzinfo=timezone.utc)
EXAMPLE_LOG = ROOT / "sample_logs" / "dmesg_sample.log"
EARLIER_ID = "fedcba9876543210fedcba9876543210"
EARLIER_LOG = ROOT / "sample_logs" / "journal_json_sample.log"


def _upload_error(data: bytes) -> dict:
    try:
        analyze_upload(data, "example.log", Settings())
    except UploadError as error:
        return error_body(error.code, error.message, error.details)
    raise AssertionError("the example upload was unexpectedly accepted")


EXAMPLE_TOKEN = "q7Zk2mXv9RcLw3TnB8yHfJd5GaPs1UeOxN4iVhYt6Kc"  # illustrative: real ones differ
EXAMPLE_ADMIN_ID = "aaaaaaaabbbbccccddddeeeeeeeeeeee"
EXAMPLE_USER_ID = "11111111222233334444555555555555"


def _auth_examples(record, earlier) -> Dict[str, dict]:
    """Run the real account service on a throwaway database and quote what it produces.

    User IDs and the session token are random in real life, so they are replaced by fixed,
    obviously illustrative values; every other field is exactly what the service returns.
    """
    ticks = [EXAMPLE_TIME.timestamp()]

    def clock() -> float:
        ticks[0] += 1.0  # time moves on, so "newest first" has one possible order
        return ticks[0]

    with tempfile.TemporaryDirectory() as folder:
        store = SqliteAnalysisRepository(Path(folder) / "docs.db", clock=clock)
        service = AuthService(SqliteUserRepository(store), clock=clock, hash_cost=(1024, 8, 1))
        admin = service.create_user("admin@example.com", "correct horse battery", role="admin")
        alice = service.create_user("alice@example.com", "another long passphrase")
        login = service.login("alice@example.com", "another long passphrase")
        service.login("admin@example.com", "correct horse battery")
        store.save(record, owner_id=alice.user_id)
        store.save(earlier, owner_id=alice.user_id)
        for _ in range(2):
            service.record_usage("analysis_created", alice.user_id)
        try:
            service.login("alice@example.com", "wrong password here")
        except Exception:  # the failed attempt is what the metrics should count
            pass
        rows, total = service.list_users(50, 0)
        users = []
        for user, stored in rows:
            item = public_user(user)
            item["analyses_stored"] = stored
            item["locked"] = user.locked_until_ms > service.now_ms()
            users.append(item)
        metrics = service.metrics()
        who = {"user_id": login.principal.user_id, "email": login.principal.email,
               "role": login.principal.role}  # login and /me name the caller, nothing more

    def fix(obj):
        text = json.dumps(obj)
        for real, fake in ((admin.user_id, EXAMPLE_ADMIN_ID), (alice.user_id, EXAMPLE_USER_ID),
                           (login.token, EXAMPLE_TOKEN)):
            text = text.replace(real, fake)
        return json.loads(text)

    return {
        "auth-config": {"auth_mode": "required", "registration": "closed", "password_min_length": 10,
                        "password_max_length": 128, "password_reset_available": False},
        "login-response": fix({"token": login.token, "token_type": "Bearer",
                               "expires_at": login.expires_at, "user": who}),
        "me-response": fix({"user": who}),
        "admin-users-response": fix({"items": users, "total": total, "limit": 50, "offset": 0}),
        "admin-metrics-response": fix(metrics),
    }


COMPARE_BASELINE_ID = "c0ffee01c0ffee01c0ffee01c0ffee01"
COMPARE_CANDIDATE_ID = "c0ffee02c0ffee02c0ffee02c0ffee02"


def _compare_example(settings: Settings) -> dict:
    """A real comparison of the two synthetic sample logs (``sample_logs/compare_*.log``)."""
    ids = (COMPARE_BASELINE_ID, COMPARE_CANDIDATE_ID)
    results = [
        analyze_upload(
            (ROOT / "sample_logs" / name).read_bytes(), name, settings=settings,
            now=EXAMPLE_TIME - timedelta(hours=hours), analysis_id=analysis_id,
        ).result
        for name, analysis_id, hours in (
            ("compare_baseline.log", ids[0], 2), ("compare_candidate.log", ids[1], 1))
    ]
    comparison = compare_results(results[0], results[1], "Build 41", "Build 42", now=EXAMPLE_TIME)
    comparison["report"] = compare_report_link(
        ids[0], ids[1], comparison["baseline"]["label"], comparison["candidate"]["label"])
    return comparison


def example_objects() -> Dict[str, dict]:
    """Return ``{example name: JSON object}`` for every documented example."""
    settings = Settings()
    record = analyze_upload(
        EXAMPLE_LOG.read_bytes(),
        "dmesg_sample.log",
        settings=settings,
        now=EXAMPLE_TIME,
        analysis_id=EXAMPLE_ID,
    )
    earlier_time = EXAMPLE_TIME - timedelta(hours=26)
    earlier = analyze_upload(
        EARLIER_LOG.read_bytes(),
        "journal_json_sample.log",
        settings=settings,
        now=earlier_time,
        analysis_id=EARLIER_ID,
    )
    history = ResultPage(
        items=[  # newest first; kept 30 days, the retention default with a database
            listed_from_record(record, EXAMPLE_TIME.timestamp(), DB_DEFAULT_TTL_SECONDS),
            listed_from_record(earlier, earlier_time.timestamp(), DB_DEFAULT_TTL_SECONDS),
        ],
        total=2,
    )
    auth_examples = _auth_examples(record, earlier)
    return {
        **auth_examples,
        "compare-response": _compare_example(settings),
        "health": health_body(settings, len(DEFAULT_RULES)),
        "analyze-response": record.result,
        "list-response": list_body(history, limit=50, offset=0),
        "error-invalid-limit": error_body(
            CODE_INVALID_REQUEST, MESSAGE_INVALID_LIMIT, {"field": "limit"}
        ),
        "error-missing-file": error_body(CODE_MISSING_FILE, MESSAGE_MISSING_FILE),
        "error-empty-file": _upload_error(b""),
        "error-file-too-large": _upload_error(b"x" * (settings.max_upload_bytes + 1)),
        "error-unsupported-content": _upload_error(b"\x00\x01\x02 binary"),
        "error-invalid-request": error_body(CODE_INVALID_REQUEST, MESSAGE_INVALID_REQUEST),
        "error-not-found": error_body(CODE_NOT_FOUND, MESSAGE_NOT_FOUND),
        "error-method-not-allowed": error_body(
            CODE_METHOD_NOT_ALLOWED, MESSAGE_METHOD_NOT_ALLOWED
        ),
        "error-forbidden": error_body(CODE_FORBIDDEN, MESSAGE_FORBIDDEN_HOST, {"reason": "host"}),
        "error-internal": error_body(CODE_INTERNAL_ERROR, MESSAGE_INTERNAL_ERROR),
        "error-storage-full": error_body(
            CODE_STORAGE_FULL, MESSAGE_STORAGE_FULL["user"], {"scope": "user"}),
        "error-busy": error_body(CODE_BUSY, MESSAGE_BUSY, {"max_concurrent_uploads": 4}),
        "error-unauthorized": error_body(CODE_UNAUTHORIZED, MESSAGE_UNAUTHORIZED),
        "error-rate-limited": error_body(CODE_RATE_LIMITED, MESSAGE_RATE_LIMITED),
        "error-invalid-credentials": error_body(CODE_INVALID_CREDENTIALS, MESSAGE_INVALID_CREDENTIALS),
        "error-conflict": error_body(CODE_CONFLICT, MESSAGE_CONFLICT_EMAIL, {"reason": "email_taken"}),
        "error-invalid-token": error_body(CODE_INVALID_TOKEN, MESSAGE_INVALID_TOKEN),
        "error-email-not-configured": error_body(CODE_EMAIL_NOT_CONFIGURED, MESSAGE_EMAIL_NOT_CONFIGURED),
        "error-request-timeout": error_body(
            CODE_REQUEST_TIMEOUT,
            MESSAGE_TIMEOUT_IDLE.format(seconds=30),
            {"reason": "idle", "timeout_seconds": 30},
        ),
    }


def render_examples() -> Dict[str, str]:
    """Return the examples as pretty-printed JSON text, ready for the document."""
    return {
        name: json.dumps(obj, indent=2, ensure_ascii=False)
        for name, obj in example_objects().items()
    }


def rules_table() -> str:
    """Markdown table of the built-in rules (real data from the code)."""
    rows = ["| Rule id | Category | Severity | Title |", "|---|---|---|---|"]
    for rule in DEFAULT_RULES:
        rows.append(
            f"| `{rule.name}` | `{rule.category}` | {rule.severity.value} | {rule.title} |"
        )
    return "\n".join(rows)


if __name__ == "__main__":
    for example_name, text in render_examples().items():
        print(f"<!-- example:{example_name} -->")
        print("```json")
        print(text)
        print("```")
        print()
