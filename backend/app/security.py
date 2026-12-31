"""Dependency-free HTTP safety middleware for public hosting.

Adds security headers, disables API caching (stateless/no-persistence model),
caps request bodies, and enforces per-IP in-memory rate limits. For multi-worker
or multi-instance deployments, also add rate limiting at the reverse proxy /
platform edge.
"""
from __future__ import annotations

import os
import threading
import time
from collections import defaultdict, deque

from starlette.datastructures import MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
    "Cross-Origin-Opener-Policy": "same-origin",
}


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        return max(minimum, int(raw))
    except ValueError:
        return default


class DailyQuota:
    """Simple per-process UTC-day quota (resets on restart/redeploy)."""

    def __init__(self, limit: int):
        self.limit = max(0, int(limit))
        self._day = time.strftime("%Y-%m-%d", time.gmtime())
        self._count = 0
        self._lock = threading.Lock()

    def try_consume(self) -> bool:
        if self.limit <= 0:
            return True
        today = time.strftime("%Y-%m-%d", time.gmtime())
        with self._lock:
            if today != self._day:
                self._day = today
                self._count = 0
            if self._count >= self.limit:
                return False
            self._count += 1
            return True


class RateLimiter:
    """Sliding-window per-key limiter kept in process memory."""

    def __init__(self, window_seconds: float = 60.0):
        self.window_seconds = window_seconds
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()
        self._last_prune = time.monotonic()

    def check(self, key: str, limit: int) -> tuple[bool, float]:
        if limit <= 0:
            return True, 0.0
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            if now - self._last_prune > self.window_seconds:
                stale = [k for k, bucket in self._hits.items() if not bucket or bucket[-1] <= cutoff]
                for k in stale:
                    del self._hits[k]
                self._last_prune = now
            bucket = self._hits[key]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= limit:
                retry_after = max(0.0, bucket[0] + self.window_seconds - now)
                return False, retry_after
            bucket.append(now)
            return True, 0.0


class SecurityMiddleware:
    """Pure-ASGI middleware adding headers, body caps, and rate limiting."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        optimize_limit: int | None = None,
        extract_limit: int | None = None,
        api_limit: int | None = None,
        json_max_bytes: int | None = None,
        upload_max_bytes: int | None = None,
        csp_connect_src: str | None = None,
        rate_limit_enabled: bool | None = None,
    ):
        self.app = app
        if rate_limit_enabled is None:
            rate_limit_enabled = (os.getenv("RATE_LIMIT_ENABLED") or "1").strip().lower() not in {
                "0",
                "false",
                "no",
                "off",
            }
        self.rate_limit_enabled = rate_limit_enabled
        self.limiter = RateLimiter(60.0)
        self.limits = {
            "optimize": optimize_limit
            if optimize_limit is not None
            else _env_int("RATE_LIMIT_OPTIMIZE_PER_MINUTE", 30),
            "extract": extract_limit
            if extract_limit is not None
            else _env_int("RATE_LIMIT_EXTRACT_PER_MINUTE", 20),
            "api": api_limit if api_limit is not None else _env_int("RATE_LIMIT_API_PER_MINUTE", 300),
        }
        self.json_max_bytes = (
            json_max_bytes
            if json_max_bytes is not None
            else _env_int("MAX_JSON_BODY_BYTES", 2_000_000, minimum=1024)
        )
        self.upload_max_bytes = (
            upload_max_bytes
            if upload_max_bytes is not None
            else _env_int("MAX_UPLOAD_BODY_BYTES", 12_000_000, minimum=1024)
        )
        connect_src = (
            csp_connect_src
            if csp_connect_src is not None
            else (os.getenv("CSP_CONNECT_SRC") or "'self'")
        ).strip() or "'self'"
        self.security_headers = {
            **SECURITY_HEADERS,
            "Content-Security-Policy": (
                "default-src 'self'; "
                "script-src 'self'; "
                "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
                "font-src 'self' https://fonts.gstatic.com data:; "
                "img-src 'self' data: blob:; "
                f"connect-src {connect_src}; "
                "object-src 'none'; base-uri 'self'; frame-ancestors 'none'; form-action 'self'"
            ),
        }

    @staticmethod
    def _bucket(path: str) -> str | None:
        if path == "/api/optimize":
            return "optimize"
        if path == "/api/warehouse/extract":
            return "extract"
        if path.startswith("/api/"):
            return "api"
        return None

    @staticmethod
    def _content_length(scope: Scope) -> int:
        for key, value in scope.get("headers", []):
            if key.lower() == b"content-length":
                try:
                    return int(value)
                except (TypeError, ValueError):
                    return 0
        return 0

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        method = scope.get("method", "GET")

        async def send_with_headers(message: dict) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in self.security_headers.items():
                    if name not in headers:
                        headers[name] = value
                if path.startswith("/api/"):
                    headers["Cache-Control"] = "no-store"
            await send(message)

        if method != "OPTIONS":
            client = scope.get("client")
            host = client[0] if client else "unknown"
            bucket = self._bucket(path)
            if self.rate_limit_enabled and bucket is not None:
                allowed, retry_after = self.limiter.check(
                    f"{host}:{bucket}", self.limits[bucket]
                )
                if not allowed:
                    response = JSONResponse(
                        status_code=429,
                        content={"detail": "Too many requests. Please wait a moment and try again."},
                        headers={"Retry-After": str(max(1, int(retry_after + 0.999)))},
                    )
                    await response(scope, receive, send_with_headers)
                    return

            if method in {"POST", "PUT", "PATCH"}:
                is_upload = path in ("/api/warehouse/extract", "/api/warehouse/import")
                max_bytes = self.upload_max_bytes if is_upload else self.json_max_bytes
                if self._content_length(scope) > max_bytes:
                    response = JSONResponse(
                        status_code=413,
                        content={"detail": f"request body too large (max {max_bytes} bytes)"},
                    )
                    await response(scope, receive, send_with_headers)
                    return

        await self.app(scope, receive, send_with_headers)
