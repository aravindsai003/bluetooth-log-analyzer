"""The HTTP side of accounts: ``/api/auth/*`` and ``/api/admin/*``.

Thin, like the rest of the web layer: validation of the JSON shape here, every decision in
``src.auth.service``. Who is calling is decided by the gate in front (``auth_gate``); the
administrator check is repeated here, on the role the gate just read from the database, so
admin endpoints do not depend on the gate being the only guard.
"""

import logging
import re
from typing import Any, Dict, Optional

from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from src.auth import passwords
from src.auth.models import (
    public_user,
    AuthError,
    EmailNotConfigured,
    EmailTaken,
    InvalidCredentials,
    InvalidInput,
    InvalidToken,
    LastAdmin,
    Principal,
    ROLE_USER,
    User,
    UserNotFound,
)
from src.auth.service import AuthService
from src.config import Settings
from src.contract import (
    ADMIN_METRICS_PATH,
    ADMIN_USER_PATH,
    ADMIN_USERS_PATH,
    AUTH_CHANGE_PASSWORD_PATH,
    AUTH_CONFIG_PATH,
    AUTH_LOGIN_PATH,
    AUTH_LOGOUT_PATH,
    AUTH_ME_PATH,
    AUTH_REGISTER_PATH,
    AUTH_RESET_CONFIRM_PATH,
    AUTH_RESET_REQUEST_PATH,
    CODE_CONFLICT,
    CODE_EMAIL_NOT_CONFIGURED,
    CODE_FORBIDDEN,
    CODE_INVALID_CREDENTIALS,
    CODE_INVALID_REQUEST,
    CODE_INVALID_TOKEN,
    CODE_NOT_FOUND,
    ERROR_STATUS,
    MESSAGE_CONFLICT_EMAIL,
    MESSAGE_CONFLICT_LAST_ADMIN,
    MESSAGE_EMAIL_NOT_CONFIGURED,
    MESSAGE_FORBIDDEN_ADMIN,
    MESSAGE_FORBIDDEN_REGISTRATION,
    MESSAGE_INVALID_CREDENTIALS,
    MESSAGE_INVALID_TOKEN,
    MESSAGE_USER_NOT_FOUND,
    PaginationError,
    error_body,
    parse_pagination,
)

logger = logging.getLogger("btla.web.auth")

_JSON_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
_USER_ID = re.compile(r"^[0-9a-f]{32}\Z")


def _json(status: int, body: Dict[str, Any], headers: Optional[Dict[str, str]] = None) -> JSONResponse:
    merged = dict(_JSON_HEADERS)
    merged.update(headers or {})
    return JSONResponse(body, status_code=status, headers=merged)


def _error(code: str, message: str, details: Optional[Dict[str, Any]] = None) -> JSONResponse:
    return _json(ERROR_STATUS[code], error_body(code, message, details))


def auth_error_response(exc: AuthError) -> JSONResponse:
    """Map a domain error to the contract's envelope. Messages never echo client input."""
    if isinstance(exc, InvalidCredentials):
        return _error(CODE_INVALID_CREDENTIALS, MESSAGE_INVALID_CREDENTIALS)
    if isinstance(exc, InvalidInput):
        return _error(CODE_INVALID_REQUEST, exc.message, {"field": exc.field})
    if isinstance(exc, EmailTaken):
        return _error(CODE_CONFLICT, MESSAGE_CONFLICT_EMAIL, {"reason": "email_taken"})
    if isinstance(exc, LastAdmin):
        return _error(CODE_CONFLICT, MESSAGE_CONFLICT_LAST_ADMIN, {"reason": "last_admin"})
    if isinstance(exc, UserNotFound):
        return _error(CODE_NOT_FOUND, MESSAGE_USER_NOT_FOUND)
    if isinstance(exc, InvalidToken):
        return _error(CODE_INVALID_TOKEN, MESSAGE_INVALID_TOKEN)
    if isinstance(exc, EmailNotConfigured):
        return _error(CODE_EMAIL_NOT_CONFIGURED, MESSAGE_EMAIL_NOT_CONFIGURED)
    return _error(CODE_INVALID_REQUEST, "The request could not be understood.")


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)


class LoginBody(_Body):
    email: str = Field(max_length=320)
    password: str = Field(max_length=512)


class RegisterBody(_Body):
    email: str = Field(max_length=320)
    password: str = Field(max_length=512)


class ChangePasswordBody(_Body):
    current_password: str = Field(max_length=512)
    new_password: str = Field(max_length=512)


class ResetRequestBody(_Body):
    email: str = Field(max_length=320)


class ResetConfirmBody(_Body):
    token: str = Field(max_length=256)
    new_password: str = Field(max_length=512)


class CreateUserBody(_Body):
    email: str = Field(max_length=320)
    password: str = Field(max_length=512)
    role: str = Field(default=ROLE_USER, max_length=16)


class UpdateUserBody(_Body):
    role: Optional[str] = Field(default=None, max_length=16)
    is_active: Optional[bool] = None


def _principal(request: Request) -> Optional[Principal]:
    return getattr(request.state, "principal", None)


def _admin_or_error(request: Request):
    """(principal, None) for an administrator, otherwise (None, the error response)."""
    principal = _principal(request)
    if principal is None:  # cannot happen behind the gate; refuse rather than assume
        return None, _error(CODE_FORBIDDEN, MESSAGE_FORBIDDEN_ADMIN, {"reason": "admin_required"})
    if not principal.is_admin:
        return None, _error(CODE_FORBIDDEN, MESSAGE_FORBIDDEN_ADMIN, {"reason": "admin_required"})
    return principal, None


def register_auth_routes(app: FastAPI, settings: Settings, auth: Optional[AuthService]) -> None:
    """Mount the public config endpoint always, and the account endpoints when accounts are on."""

    @app.get(AUTH_CONFIG_PATH)
    def auth_config() -> JSONResponse:
        on = auth is not None
        return _json(200, {
            "auth_mode": settings.auth_mode if on else "off",
            "registration": settings.registration if on else "closed",
            "password_min_length": passwords.MIN_PASSWORD_LENGTH,
            "password_max_length": passwords.MAX_PASSWORD_LENGTH,
            "password_reset_available": bool(on and auth.has_mailer),
        })

    if auth is None:
        return

    # --- public ------------------------------------------------------------------------------
    @app.post(AUTH_LOGIN_PATH)
    def login(body: LoginBody) -> JSONResponse:
        try:
            result = auth.login(body.email, body.password)
        except AuthError as exc:
            return auth_error_response(exc)
        return _json(200, {
            "token": result.token,
            "token_type": "Bearer",
            "expires_at": result.expires_at,
            "user": {"user_id": result.principal.user_id, "email": result.principal.email,
                     "role": result.principal.role},
        })

    @app.post(AUTH_REGISTER_PATH, status_code=201)
    def register(body: RegisterBody) -> JSONResponse:
        if settings.registration != "open":
            return _error(CODE_FORBIDDEN, MESSAGE_FORBIDDEN_REGISTRATION,
                          {"reason": "registration_closed"})
        try:
            user = auth.create_user(body.email, body.password, ROLE_USER)
        except AuthError as exc:
            return auth_error_response(exc)
        return _json(201, {"user": public_user(user)})

    @app.post(AUTH_RESET_REQUEST_PATH, status_code=202)
    def reset_request(body: ResetRequestBody) -> JSONResponse:
        try:
            auth.request_password_reset(body.email)
        except AuthError as exc:
            return auth_error_response(exc)
        return _json(202, {"status": "accepted"})

    @app.post(AUTH_RESET_CONFIRM_PATH, status_code=204, response_class=Response)
    def reset_confirm(body: ResetConfirmBody) -> Response:
        try:
            auth.confirm_password_reset(body.token, body.new_password)
        except AuthError as exc:
            return auth_error_response(exc)
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    # --- signed in ---------------------------------------------------------------------------
    @app.get(AUTH_ME_PATH)
    def me(request: Request) -> JSONResponse:
        principal = _principal(request)
        return _json(200, {"user": {"user_id": principal.user_id, "email": principal.email,
                                    "role": principal.role}})

    @app.post(AUTH_LOGOUT_PATH, status_code=204, response_class=Response)
    def logout(request: Request) -> Response:
        auth.logout(getattr(request.state, "token", None))
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    @app.post(AUTH_CHANGE_PASSWORD_PATH, status_code=204, response_class=Response)
    def change_password(request: Request, body: ChangePasswordBody) -> Response:
        try:
            auth.change_password(_principal(request), body.current_password, body.new_password,
                                 keep_token=getattr(request.state, "token", None))
        except InvalidCredentials:
            # The caller is signed in: a wrong *current* password is bad input, not a failed login.
            return _error(CODE_INVALID_REQUEST, "The current password is wrong.",
                          {"field": "current_password"})
        except AuthError as exc:
            return auth_error_response(exc)
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    # --- administrators only -------------------------------------------------------------------
    @app.get(ADMIN_USERS_PATH)
    def admin_list_users(
        request: Request, limit: Optional[str] = Query(None), offset: Optional[str] = Query(None)
    ) -> JSONResponse:
        _, refused = _admin_or_error(request)
        if refused is not None:
            return refused
        try:
            limit_value, offset_value = parse_pagination(limit, offset)
        except PaginationError as exc:
            return _error(CODE_INVALID_REQUEST, str(exc), {"field": exc.field})
        rows, total = auth.list_users(limit_value, offset_value)
        now_ms = auth.now_ms()
        items = []
        for user, stored in rows:
            item = public_user(user)
            item["analyses_stored"] = stored
            item["locked"] = user.locked_until_ms > now_ms
            items.append(item)
        return _json(200, {"items": items, "total": total, "limit": limit_value,
                           "offset": offset_value})

    @app.post(ADMIN_USERS_PATH, status_code=201)
    def admin_create_user(request: Request, body: CreateUserBody) -> JSONResponse:
        _, refused = _admin_or_error(request)
        if refused is not None:
            return refused
        try:
            user = auth.create_user(body.email, body.password, body.role)
        except AuthError as exc:
            return auth_error_response(exc)
        return _json(201, {"user": public_user(user)})

    @app.patch(ADMIN_USER_PATH)
    def admin_update_user(request: Request, user_id: str, body: UpdateUserBody) -> JSONResponse:
        _, refused = _admin_or_error(request)
        if refused is not None:
            return refused
        if not _USER_ID.match(user_id):
            return _error(CODE_NOT_FOUND, MESSAGE_USER_NOT_FOUND)
        try:
            user = auth.update_user(user_id, body.role, body.is_active)
        except AuthError as exc:
            return auth_error_response(exc)
        return _json(200, {"user": public_user(user)})

    @app.delete(ADMIN_USER_PATH, status_code=204, response_class=Response)
    def admin_delete_user(request: Request, user_id: str) -> Response:
        _, refused = _admin_or_error(request)
        if refused is not None:
            return refused
        if not _USER_ID.match(user_id):
            return _error(CODE_NOT_FOUND, MESSAGE_USER_NOT_FOUND)
        try:
            auth.delete_user(user_id)
        except AuthError as exc:
            return auth_error_response(exc)
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    @app.get(ADMIN_METRICS_PATH)
    def admin_metrics(request: Request) -> JSONResponse:
        _, refused = _admin_or_error(request)
        if refused is not None:
            return refused
        return _json(200, auth.metrics())
