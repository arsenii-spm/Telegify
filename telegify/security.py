from __future__ import annotations

import hmac
import secrets
import threading
import time

from fastapi import HTTPException, Request
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.types import ASGIApp

UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


class LoginRateLimiter:
    def __init__(self, max_attempts: int = 5, window_seconds: int = 300) -> None:
        self.max_attempts = max_attempts
        self.window_seconds = window_seconds
        self._attempts: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def _prune(self, key: str, now: float) -> list[float]:
        attempts = [
            value for value in self._attempts.get(key, []) if now - value < self.window_seconds
        ]
        if attempts:
            self._attempts[key] = attempts
        else:
            self._attempts.pop(key, None)
        return attempts

    def retry_after(self, key: str) -> int:
        now = time.time()
        with self._lock:
            attempts = self._prune(key, now)
            if len(attempts) < self.max_attempts:
                return 0
            return max(1, int(self.window_seconds - (now - attempts[0])) + 1)

    def fail(self, key: str) -> None:
        now = time.time()
        with self._lock:
            if len(self._attempts) > 5000:
                self._attempts.clear()
            attempts = self._prune(key, now)
            attempts.append(now)
            self._attempts[key] = attempts

    def success(self, key: str) -> None:
        with self._lock:
            self._attempts.pop(key, None)


def ensure_csrf(request: Request) -> str:
    token = request.session.get("csrf")
    if not token:
        token = secrets.token_urlsafe(32)
        request.session["csrf"] = token
    return str(token)


def is_admin(request: Request) -> bool:
    return bool(request.session.get("admin"))


def require_admin(request: Request) -> None:
    if not is_admin(request):
        raise HTTPException(status_code=401, detail="Authentication required")


async def require_csrf(request: Request) -> None:
    if request.method not in UNSAFE_METHODS:
        return

    expected = request.session.get("csrf")
    supplied = request.headers.get("x-csrf-token", "")

    if not supplied:
        content_type = request.headers.get("content-type", "").lower()
        if "application/json" in content_type:
            try:
                body = await request.json()
            except Exception as exc:
                raise HTTPException(status_code=403, detail="Invalid JSON body") from exc
            if isinstance(body, dict):
                supplied = str(body.get("csrf_token") or "")
        elif "form" in content_type:
            try:
                form = await request.form()
            except Exception as exc:
                raise HTTPException(status_code=403, detail="Invalid form body") from exc
            supplied = str(form.get("csrf_token") or "")

    if not expected or not supplied:
        raise HTTPException(status_code=403, detail="CSRF token missing")
    if not hmac.compare_digest(str(expected), supplied):
        raise HTTPException(status_code=403, detail="CSRF token mismatch")


def password_matches(provided: str, expected: str) -> bool:
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    def __init__(self, app: ASGIApp) -> None:
        super().__init__(app)

    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)

        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; "
            "base-uri 'none'; "
            "object-src 'none'; "
            "frame-ancestors 'none'; "
            "form-action 'self'; "
            "img-src 'self' data: https:; "
            "style-src 'self'; "
            "script-src 'self'; "
            "connect-src 'self'; "
            "font-src 'self'; "
            "manifest-src 'self'; "
            "worker-src 'none'",
        )
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault(
            "Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()"
        )
        if request.url.scheme == "https":
            response.headers.setdefault(
                "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
            )
        if not request.url.path.startswith("/static/"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response
