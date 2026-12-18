"""Rate limiting for the sign-in, registration and password-reset endpoints.

The per-account lockout stops someone guessing one account's password, but it does nothing
against one client trying many accounts, creating accounts in bulk or hammering the reset
endpoints. :class:`RateLimitMiddleware` limits how often one client address may call those
endpoints: at most ``attempts`` calls per ``window_seconds`` for each of three groups
(sign-in, registration, password reset). Every call counts, successful or not.

An excess call is answered at once with ``429 rate_limited`` and ``Retry-After``; its body is
never read. Only ``POST`` to those four paths is limited, so everything else (and the CORS
preflight) is unaffected.

Honest limits, also documented in the API contract:

* **Per process, in memory.** Several server processes each keep their own counts, and a
  restart forgets them.
* **The client address is the TCP peer.** ``X-Forwarded-For`` is deliberately *not* trusted
  (anyone can send it). Behind a reverse proxy every client therefore shares the proxy's
  address and one limit; the proxy should do the limiting, or the operator should accept that.
* **Bounded memory.** At most ``max_keys`` clients and ``max_events`` recorded calls (in
  total, across clients) are kept; beyond either, the least recently seen clients are
  forgotten, so neither a flood of new addresses nor a large allowance can exhaust memory,
  but either can make the limiter forget an older client's count.

Plain ASGI with no framework dependency, like :mod:`src.web.limits`.
"""

import json
import logging
import math
import threading
import time
from collections import OrderedDict, deque
from typing import Any, Callable, Deque, Dict, Hashable, Optional

from src.contract import (
    AUTH_LOGIN_PATH,
    AUTH_REGISTER_PATH,
    AUTH_RESET_CONFIRM_PATH,
    AUTH_RESET_REQUEST_PATH,
    CODE_RATE_LIMITED,
    ERROR_STATUS,
    MESSAGE_RATE_LIMITED,
    error_body,
)

logger = logging.getLogger("btla.web")

DEFAULT_MAX_KEYS = 10_000
DEFAULT_MAX_EVENTS = 200_000  # call timestamps kept in total, whatever the allowance
LOG_EVERY_SECONDS = 60.0

# Which calls are limited, and which share one allowance (the two reset calls do).
LIMITED_GROUPS: Dict[str, str] = {
    AUTH_LOGIN_PATH: "login",
    AUTH_REGISTER_PATH: "register",
    AUTH_RESET_REQUEST_PATH: "reset",
    AUTH_RESET_CONFIRM_PATH: "reset",
}


class SlidingWindowLimiter:
    """At most ``attempts`` events per ``window_seconds`` for each key (thread-safe)."""

    def __init__(
        self,
        attempts: int,
        window_seconds: float,
        max_keys: int = DEFAULT_MAX_KEYS,
        clock: Callable[[], float] = time.monotonic,
        max_events: int = DEFAULT_MAX_EVENTS,
    ) -> None:
        if attempts < 1 or window_seconds <= 0 or max_keys < 1 or max_events < attempts:
            raise ValueError(
                "attempts, window_seconds and max_keys must be positive, and max_events at "
                "least attempts")
        self._attempts = attempts
        self._window = float(window_seconds)
        self._max_keys = max_keys
        self._max_events = max_events
        self._total = 0  # call timestamps held across all keys
        self._clock = clock
        self._events: "OrderedDict[Hashable, Deque[float]]" = OrderedDict()
        self._lock = threading.Lock()

    def check(self, key: Hashable) -> float:
        """Count one event for ``key``. Returns 0.0 if allowed, else the seconds to wait."""
        with self._lock:
            # Read the clock inside the lock, so timestamps are appended in time order even when
            # several threads call at once (the expiry loop below relies on that order).
            now = self._clock()
            events = self._events.get(key)
            if events is None:
                events = deque()
                self._events[key] = events
            else:
                self._events.move_to_end(key)
            while events and events[0] <= now - self._window:
                events.popleft()
                self._total -= 1
            if len(events) >= self._attempts:
                self._forget_surplus(key)
                return max(events[0] + self._window - now, 0.001)
            events.append(now)
            self._total += 1
            self._forget_surplus(key)
            return 0.0

    def _forget_surplus(self, keep: Hashable) -> None:
        """Drop the least recently seen clients while over a memory bound (never ``keep``)."""
        while len(self._events) > 1 and (
                len(self._events) > self._max_keys or self._total > self._max_events):
            oldest = next(iter(self._events))
            if oldest == keep:
                break
            self._total -= len(self._events.pop(oldest))

    def tracked_keys(self) -> int:
        with self._lock:
            return len(self._events)


class RateLimitMiddleware:
    def __init__(self, app: Callable, limiter: SlidingWindowLimiter) -> None:
        self.app = app
        self._limiter = limiter
        self._last_logged: Dict[str, float] = {}
        self._log_lock = threading.Lock()

    async def __call__(self, scope: Dict[str, Any], receive: Callable, send: Callable) -> None:
        if scope.get("type") != "http" or scope.get("method") != "POST":
            await self.app(scope, receive, send)
            return
        group = LIMITED_GROUPS.get(scope.get("path", ""))
        if group is None:
            await self.app(scope, receive, send)
            return
        client = scope.get("client")
        address = client[0] if client else "unknown"
        wait = self._limiter.check((group, address))
        if wait == 0.0:
            await self.app(scope, receive, send)
            return
        self._log(group)
        body = json.dumps(error_body(CODE_RATE_LIMITED, MESSAGE_RATE_LIMITED)).encode("utf-8")
        await send({
            "type": "http.response.start",
            "status": ERROR_STATUS[CODE_RATE_LIMITED],
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
                (b"retry-after", str(max(1, math.ceil(wait))).encode("ascii")),
                (b"cache-control", b"no-store"),
                (b"x-content-type-options", b"nosniff"),
            ],
        })
        await send({"type": "http.response.body", "body": body})

    def _log(self, group: str) -> None:
        """One line per group per minute, naming the group only (never the client address)."""
        now = time.monotonic()
        with self._log_lock:
            due = now - self._last_logged.get(group, -LOG_EVERY_SECONDS) >= LOG_EVERY_SECONDS
            if due:
                self._last_logged[group] = now
        if due:
            logger.warning("Rate limit reached for %s requests; further calls are refused", group)
