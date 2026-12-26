"""The FastAPI application: a thin HTTP layer over the analysis engine.

All real decisions (validation, analysis, error codes, limits) live in
framework-free modules (``src.service``, ``src.contract``, ``src.web.errors``).
This file only wires them to HTTP. The engine works without it.
"""

import logging
from pathlib import Path
from typing import Any, Dict, Optional, Sequence, Union

from fastapi import FastAPI, File, Form, Query, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from src.auth.mailer import Mailer
from src.auth.smtp_mailer import SmtpMailer
from src.auth.models import Principal
from src.auth.service import (
    EVENT_ANALYSIS_CREATED,
    EVENT_ANALYSIS_DELETED,
    AuthService,
)
from src.compare import comparison_filename, compare_results, render_markdown
from src.config import ConfigError, Settings, load_configured_rules
from src.contract import (
    ANALYZE_PATH,
    API_VERSION,
    CODE_INVALID_REQUEST,
    CODE_NOT_FOUND,
    COMPARE_PATH,
    COMPARE_REPORT_PATH,
    ERROR_STATUS,
    HEALTH_PATH,
    LIST_PATH,
    MESSAGE_COMPARE_INVALID_ID,
    MESSAGE_COMPARE_MISSING,
    MESSAGE_COMPARE_NOT_FOUND,
    MESSAGE_COMPARE_SAME,
    MULTIPART_OVERHEAD_BYTES,
    REPORT_PATH,
    RESULT_PATH,
    PUBLIC_PATHS,
    PaginationError,
    compare_report_link,
    error_body,
    health_body,
    list_body,
    parse_pagination,
    parse_redact,
)
from src.detectors import DEFAULT_RULES, Rule
from src.service import UploadError, analyze_upload, is_valid_analysis_id
from src.storage.base import StorageFullError
from src.storage.sqlite_repository import SqliteAnalysisRepository
from src.storage.sqlite_users import SqliteUserRepository
from src.store import ResultStore, create_store
from src.web import errors
from src.web.admission import UploadAdmissionMiddleware
from src.web.auth_gate import AuthGateMiddleware
from src.web.auth_routes import register_auth_routes
from src.web.guard import CORS_EXPOSE_HEADERS, RequestGuardMiddleware
from src.web.limits import BodySizeLimitMiddleware
from src.web.maildispatch import MailDispatcher
from src.web.ratelimit import RateLimitMiddleware, SlidingWindowLimiter
from src.web.site import SiteMiddleware, SiteRules

logger = logging.getLogger("btla.web")


# Sent with every JSON response: results hold diagnostic data, so no caching.
_JSON_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


def _json(status: int, body: Dict[str, Any], headers: Optional[Dict[str, str]] = None) -> JSONResponse:
    merged = dict(_JSON_HEADERS)
    merged.update(headers or {})
    return JSONResponse(body, status_code=status, headers=merged)


def _error(response: "errors.Response", headers: Optional[Dict[str, str]] = None) -> JSONResponse:
    status, body = response
    return _json(status, body, headers)


def _keep_uploads_in_memory(limit: int) -> None:
    """Stop the multipart parser from writing uploads to temporary files.

    Starlette keeps an uploaded file in memory only up to 1 MiB and then spills
    it into an (unnamed) temporary file on disk. A log is analysed from memory
    anyway and is already capped at ``limit`` bytes, so the spill is raised to
    that limit: the raw upload then never touches the disk.
    """
    from starlette.datastructures import UploadFile as StarletteUploadFile
    from starlette.formparsers import MultiPartParser

    for owner in (MultiPartParser, StarletteUploadFile):
        current = getattr(owner, "spool_max_size", None)
        if current is not None:
            owner.spool_max_size = max(current, limit)


def create_app(
    settings: Optional[Settings] = None,
    store: Optional[ResultStore] = None,
    rules: Optional[Sequence[Rule]] = None,
    web_dir: Optional[Union[str, Path]] = None,
    mailer: Optional[Mailer] = None,
    auth_service: Optional[AuthService] = None,
    rate_limiter: Optional[SlidingWindowLimiter] = None,
    site_rules: Optional[SiteRules] = None,
) -> FastAPI:
    """Build the application.

    Args:
        settings: Limits and options; defaults to the environment (``BTLA_*``).
        store: Where results are kept; defaults to the store the settings ask
            for (in memory, or files with ``BTLA_STORE_DIR``).
        rate_limiter: Limits sign-in, registration and reset calls per client (accounts on only);
            defaults to one built from the settings. Tests pass one with their own clock.
        rules: Detection rules; defaults to the rules file named in the
            settings, or the built-in rules.
        web_dir: A folder with a built web app (an ``index.html``). When given,
            the same server also serves it at ``/``, so site and API share one
            origin. ``/api/...`` always wins. Default: API only.
        site_rules: Which paths under ``web_dir`` are public (see ``src.web.site``). Default: every
            file in the folder. The launcher passes ``PUBLIC_SITE_RULES``, so tests, notes and
            demo pages in the repository's ``web/`` folder are not served.
        mailer: Delivers password-reset emails (see ``src.auth.mailer``). Without one the
            reset endpoints answer ``501 email_not_configured``. Only used when accounts are on.
        auth_service: A ready-made accounts service (tests); by default one is built on the
            store's database when ``settings.auth_mode`` is ``required``.

    Raises:
        src.config.ConfigError: If an environment setting is invalid.
        src.detectors.RuleConfigError: If the rules file is invalid. The app
            refuses to start rather than silently analysing with other rules.
        ValueError: If ``web_dir`` is not a folder containing ``index.html``.
        src.config.ConfigError: Also if accounts are required but the store is not a SQLite database.
    """
    if web_dir is not None:
        web_dir = Path(web_dir)
        if not (web_dir / "index.html").is_file():
            raise ValueError(f"web_dir {str(web_dir)!r} is not a folder with an index.html")
    if settings is None:
        settings = Settings.from_env()
    if rules is None:
        rules = load_configured_rules(settings)
    rule_count = len(rules) if rules is not None else len(DEFAULT_RULES)
    if store is None:
        store = create_store(settings)
    if mailer is None and settings.smtp_host:
        mailer = SmtpMailer.from_settings(settings)  # BTLA_SMTP_* (credentials only from the environment)
    auth: Optional[AuthService] = None
    if settings.auth_required:
        if not isinstance(store, SqliteAnalysisRepository):
            raise ConfigError(
                "BTLA_AUTH_MODE=required needs the SQLite store (BTLA_DB_PATH): accounts and "
                "per-user history are kept there"
            )
        auth = auth_service or AuthService(
            SqliteUserRepository(store),
            session_ttl_seconds=settings.session_ttl_seconds,
            reset_ttl_seconds=settings.reset_ttl_seconds,
            max_failures=settings.login_max_failures,
            lockout_seconds=settings.login_lockout_seconds,
            mailer=mailer,
            dispatch=MailDispatcher(),
        )

    def owner_of(request: Request) -> Optional[str]:
        """The user whose analyses this request may touch; None only when accounts are off."""
        if auth is None:
            return None
        principal: Optional[Principal] = getattr(request.state, "principal", None)
        if principal is None:  # cannot happen behind the gate: refuse rather than show everything
            raise StarletteHTTPException(status_code=401)
        return principal.user_id

    def scoped(owner: Optional[str]) -> Dict[str, str]:
        """Keyword arguments that restrict a store call to one user (none when accounts are off)."""
        return {} if owner is None else {"owner_id": owner}
    _keep_uploads_in_memory(settings.max_upload_bytes + MULTIPART_OVERHEAD_BYTES)

    app = FastAPI(
        title="Bluetooth Log Analyzer API",
        version=API_VERSION,
        description="Upload a Bluetooth log, get structured findings and a Markdown report. "
        "See docs/api-contract.md.",
        redirect_slashes=False,  # /api/health/ is a 404, as documented
    )

    # --- error handling: always the contract's JSON envelope -----------------

    @app.exception_handler(StarletteHTTPException)
    async def _http_exception(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        headers = dict(getattr(exc, "headers", None) or {})  # keeps "Allow" on 405
        return _error(errors.http_status_response(exc.status_code), headers)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        return _error(errors.validation_response(exc.errors()))

    @app.exception_handler(Exception)
    async def _unexpected(request: Request, exc: Exception) -> JSONResponse:
        logger.error("Unhandled error on %s: %s", request.url.path, errors.describe_failure(exc))
        return _error(errors.internal_error_response())

    # --- endpoints -----------------------------------------------------------

    @app.get(HEALTH_PATH)
    def health() -> JSONResponse:
        return _json(200, health_body(settings, rule_count))

    @app.post(ANALYZE_PATH, status_code=201)
    def analyze(
        request: Request, file: UploadFile = File(...), redact: Optional[str] = Form(None)
    ) -> JSONResponse:
        owner = owner_of(request)
        try:
            redact_flag = parse_redact(redact)
        except ValueError as exc:
            file.file.close()
            return _error((
                ERROR_STATUS[CODE_INVALID_REQUEST],
                error_body(CODE_INVALID_REQUEST, str(exc), {"field": "redact"}),
            ))
        try:
            # The body limiter already capped the request; this read cap is a
            # second guard so the file can never be read without bound.
            data = file.file.read(settings.max_upload_bytes + MULTIPART_OVERHEAD_BYTES + 1)
            record = analyze_upload(
                data, file.filename, settings=settings, rules=rules, redact=redact_flag
            )
            store.save(record, **scoped(owner))
            if auth is not None:
                auth.record_usage(EVENT_ANALYSIS_CREATED, owner, len(data))
        except UploadError as exc:
            return _error(errors.upload_error_response(exc))
        except StorageFullError as exc:
            return _error(errors.storage_full_response(exc.scope))
        except Exception as exc:
            logger.error("Analysis failed: %s", errors.describe_failure(exc))
            return _error(errors.internal_error_response())
        finally:
            file.file.close()
        location = RESULT_PATH.format(analysis_id=record.analysis_id)
        return _json(201, record.result, {"Location": location})

    @app.get(LIST_PATH)
    def list_results(
        request: Request, limit: Optional[str] = Query(None), offset: Optional[str] = Query(None)
    ) -> JSONResponse:
        owner = owner_of(request)
        try:
            limit_value, offset_value = parse_pagination(limit, offset)
        except PaginationError as exc:
            return _error((
                ERROR_STATUS[CODE_INVALID_REQUEST],
                error_body(CODE_INVALID_REQUEST, str(exc), {"field": exc.field}),
            ))
        try:
            page = store.list(limit_value, offset_value, **scoped(owner))
        except Exception as exc:
            logger.error("Result listing failed: %s", errors.describe_failure(exc))
            return _error(errors.internal_error_response())
        return _json(200, list_body(page, limit_value, offset_value))

    @app.get(RESULT_PATH)
    def get_result(request: Request, analysis_id: str) -> JSONResponse:
        owner = owner_of(request)
        try:
            record = (
                store.get(analysis_id, **scoped(owner)) if is_valid_analysis_id(analysis_id) else None
            )
        except Exception as exc:
            logger.error("Result lookup failed: %s", errors.describe_failure(exc))
            return _error(errors.internal_error_response())
        if record is None:
            return _error(errors.not_found_response())
        return _json(200, record.result)

    def _load_pair(request: Request, baseline: Optional[str], candidate: Optional[str]):
        """Load the two analyses to compare: ``(baseline, candidate, None)`` or ``(None, None, error)``.

        Both must belong to the caller. Unknown, expired, deleted and other people's analyses all
        give the same not-found answer, as everywhere else.
        """
        owner = owner_of(request)
        records = []
        for field, value in (("baseline", baseline), ("candidate", candidate)):
            if not value:
                message = MESSAGE_COMPARE_MISSING.format(field=field)
            elif not is_valid_analysis_id(value):
                message = MESSAGE_COMPARE_INVALID_ID.format(field=field)
            else:
                records.append(value)
                continue
            return None, None, (
                ERROR_STATUS[CODE_INVALID_REQUEST],
                error_body(CODE_INVALID_REQUEST, message, {"field": field}),
            )
        if baseline == candidate:
            return None, None, (
                ERROR_STATUS[CODE_INVALID_REQUEST],
                error_body(CODE_INVALID_REQUEST, MESSAGE_COMPARE_SAME, {"field": "candidate"}),
            )
        found = []
        for field, analysis_id in zip(("baseline", "candidate"), records):
            try:
                record = store.get(analysis_id, **scoped(owner))
            except Exception as exc:
                logger.error("Comparison lookup failed: %s", errors.describe_failure(exc))
                return None, None, errors.internal_error_response()
            if record is None:
                return None, None, (
                    ERROR_STATUS[CODE_NOT_FOUND],
                    error_body(CODE_NOT_FOUND, MESSAGE_COMPARE_NOT_FOUND.format(field=field),
                               {"field": field}),
                )
            found.append(record)
        return found[0], found[1], None

    def _build_comparison(base, cand, baseline_label, candidate_label):
        comparison = compare_results(
            base.result, cand.result, baseline_label=baseline_label, candidate_label=candidate_label
        )
        filename = comparison_filename(base.analysis_id, cand.analysis_id)
        return comparison, filename

    @app.get(COMPARE_PATH)
    def get_comparison(
        request: Request,
        baseline: Optional[str] = Query(None),
        candidate: Optional[str] = Query(None),
        baseline_label: Optional[str] = Query(None),
        candidate_label: Optional[str] = Query(None),
    ) -> JSONResponse:
        base, cand, failure = _load_pair(request, baseline, candidate)
        if failure is not None:
            return _error(failure)
        try:
            comparison, filename = _build_comparison(base, cand, baseline_label, candidate_label)
        except Exception as exc:
            logger.error("Comparison failed: %s", errors.describe_failure(exc))
            return _error(errors.internal_error_response())
        comparison["report"] = compare_report_link(
            base.analysis_id, cand.analysis_id,
            comparison["baseline"]["label"], comparison["candidate"]["label"],
        )
        return _json(200, comparison)

    @app.get(COMPARE_REPORT_PATH)
    def get_comparison_report(
        request: Request,
        baseline: Optional[str] = Query(None),
        candidate: Optional[str] = Query(None),
        baseline_label: Optional[str] = Query(None),
        candidate_label: Optional[str] = Query(None),
    ) -> Response:
        base, cand, failure = _load_pair(request, baseline, candidate)
        if failure is not None:
            return _error(failure)
        try:
            comparison, filename = _build_comparison(base, cand, baseline_label, candidate_label)
            content = render_markdown(comparison)
        except Exception as exc:
            logger.error("Comparison report failed: %s", errors.describe_failure(exc))
            return _error(errors.internal_error_response())
        return Response(
            content=content,
            media_type="text/markdown; charset=utf-8",
            headers={
                "Content-Disposition": 'attachment; filename="{}"'.format(filename),
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @app.get(REPORT_PATH)
    def get_report(request: Request, analysis_id: str) -> Response:
        owner = owner_of(request)
        try:
            record = (
                store.get(analysis_id, **scoped(owner)) if is_valid_analysis_id(analysis_id) else None
            )
        except Exception as exc:
            logger.error("Report lookup failed: %s", errors.describe_failure(exc))
            return _error(errors.internal_error_response())
        if record is None:
            return _error(errors.not_found_response())
        return Response(
            content=record.report_markdown,
            media_type="text/markdown; charset=utf-8",
            headers={
                "Content-Disposition": 'attachment; filename="{}"'.format(record.report_filename),
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @app.delete(RESULT_PATH, status_code=204, response_class=Response)
    def delete_result(request: Request, analysis_id: str) -> Response:
        owner = owner_of(request)
        try:
            deleted = (
                store.delete(analysis_id, **scoped(owner))
                if is_valid_analysis_id(analysis_id) else False
            )
            if deleted and auth is not None:
                auth.record_usage(EVENT_ANALYSIS_DELETED, owner)
        except Exception as exc:
            logger.error("Result deletion failed: %s", errors.describe_failure(exc))
            return _error(errors.internal_error_response())
        if not deleted:
            return _error(errors.not_found_response())
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    register_auth_routes(app, settings, auth)

    # --- middleware (the last one added is the outermost) --------------------
    # Size limit first, CORS outside it, so even a 413 carries CORS headers.
    app.add_middleware(
        BodySizeLimitMiddleware,
        max_body_bytes=settings.max_upload_bytes + MULTIPART_OVERHEAD_BYTES,
        file_limit_bytes=settings.max_upload_bytes,
    )
    # Admission control sits inside CORS (a refusal is readable by the browser) and outside
    # the size limiter, so a surplus upload is refused before any of its body is read.
    app.add_middleware(
        UploadAdmissionMiddleware,
        max_concurrent=settings.max_concurrent_uploads,
        idle_timeout=settings.upload_idle_timeout_seconds,
        total_timeout=settings.upload_total_timeout_seconds,
    )
    # The account gate sits inside CORS (a 401 is readable by the browser) and outside admission
    # and the size limiter: an unauthenticated upload is refused before any body is read.
    if auth is not None:
        app.add_middleware(
            AuthGateMiddleware, authenticate=auth.authenticate, public_paths=PUBLIC_PATHS,
            admin_prefix="/api/admin/",
        )
        # Outside the gate and inside CORS: a 429 is readable by the browser, and a limited
        # sign-in or registration is refused before its body is read.
        app.add_middleware(
            RateLimitMiddleware,
            limiter=rate_limiter or SlidingWindowLimiter(
                settings.rate_limit_attempts, settings.rate_limit_window_seconds),
        )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.cors_origins),
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "Accept", "Authorization"],
        expose_headers=list(CORS_EXPOSE_HEADERS),
        allow_credentials=False,
    )
    if web_dir is not None:
        # /api/... goes straight to the API above, other paths to the files.
        app.add_middleware(SiteMiddleware, web_dir=web_dir, rules=site_rules)
    # Outermost: wrong Host or cross-site writes are refused before anything else runs.
    app.add_middleware(
        RequestGuardMiddleware,
        allowed_hosts=settings.allowed_hosts,
        allowed_origins=settings.cors_origins,
    )
    return app
