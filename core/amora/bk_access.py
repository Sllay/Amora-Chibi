"""Owner PIN convenience for a browser already enrolled with Master Dev."""

from contextlib import closing
import hashlib
import hmac
import re
import secrets
import sqlite3

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from amora.dev_auth import (
    BK_PREVIEW_COOKIE, bk_session_secret, configured_bk_login, mint_bk_preview,
)
from amora.operator_auth import issue_operator_token, operator_token_role
from amora.security import issue_browser_token

COOKIE = "__Secure-amora-bk-device"
PREFIX = "/v1/bk-access"
DEVICE_TTL = 30 * 24 * 60 * 60
ATTEMPT_LIMIT = 5
LOCK_SECONDS = 15 * 60


def _sign(root: bytes, purpose: bytes, payload: str) -> str:
    return hmac.new(root, purpose + b"\0" + payload.encode("ascii"), hashlib.sha256).hexdigest()


def _valid_device(cookie: str, root: bytes, now: int) -> bool:
    match = re.fullmatch(r"(\d{1,12}\.[a-f0-9]{64})\.([a-f0-9]{64})", cookie, flags=re.ASCII)
    return bool(match and now < int(match[1].split(".", 1)[0]) <= now + DEVICE_TTL
                and hmac.compare_digest(_sign(root, b"device", match[1]), match[2]))


def _attempt(path, now: int, valid_pin: bool) -> int:
    """One persistent attempt budget across trusted devices, workers and restarts."""
    with closing(sqlite3.connect(path, timeout=2, isolation_level="IMMEDIATE")) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS attempts (id INTEGER PRIMARY KEY, remaining INTEGER, reset INTEGER)")
        db.execute("INSERT OR IGNORE INTO attempts VALUES (1, ?, ?)", (ATTEMPT_LIMIT, now + LOCK_SECONDS))
        remaining, reset = db.execute("SELECT remaining, reset FROM attempts WHERE id=1").fetchone()
        if remaining <= 0 and now < reset:
            return 429
        if valid_pin:
            db.execute("DELETE FROM attempts WHERE id=1")
            return 200
        if now >= reset:
            remaining = ATTEMPT_LIMIT
        remaining -= 1
        db.execute("UPDATE attempts SET remaining=?, reset=? WHERE id=1", (remaining, now + LOCK_SECONDS))
        return 401


def register_bk_access(app, expected_token, clock, attempt_path):
    def reply(status, **body):
        return JSONResponse(body, status_code=status, headers={"Cache-Control": "no-store"})

    def own_post(request):
        # The outer security middleware verifies the origin against trusted origins.
        return bool(request.headers.get("origin") and not request.url.query
                    and request.headers.get("content-type", "").split(";")[0].strip() == "application/json")

    @app.post(PREFIX + "/enroll", include_in_schema=False)
    async def enroll(request: Request):
        if not own_post(request):
            return reply(403, detail="BK_ACCESS_ORIGIN_REQUIRED")
        auth = request.headers.get("authorization", "")
        admin = expected_token()
        if not auth.startswith("Bearer ") or operator_token_role(auth[7:], admin, clock, master_only=True) != "operator":
            return reply(403, detail="BK_ACCESS_MASTER_REQUIRED")
        configured = configured_bk_login(admin)
        if configured is None:
            return reply(404, detail="BK_ACCESS_NOT_CONFIGURED")
        root, _ = configured
        payload = f"{int(clock.now().timestamp()) + DEVICE_TTL}.{secrets.token_hex(32)}"
        response = reply(200, trusted=True)
        response.set_cookie(COOKIE, payload + "." + _sign(root, b"device", payload),
                            max_age=DEVICE_TTL, path=PREFIX, secure=True,
                            httponly=True, samesite="strict")
        return response

    @app.post(PREFIX + "/unlock", include_in_schema=False)
    async def unlock(request: Request):
        if not own_post(request):
            return reply(403, detail="BK_ACCESS_ORIGIN_REQUIRED")
        admin = expected_token()
        configured = configured_bk_login(admin)
        now = int(clock.now().timestamp())
        if configured is None or not _valid_device(request.cookies.get(COOKIE, ""), configured[0], now):
            return reply(403, detail="BK_ACCESS_DEVICE_REQUIRED")
        try:
            body = await request.json()
        except (ValueError, UnicodeError):
            return reply(422, detail="BK_ACCESS_INVALID_REQUEST")
        if not isinstance(body, dict) or set(body) != {"pin", "role"} or body["role"] not in ("web", "operator", "preview") or not isinstance(body["pin"], str):
            return reply(422, detail="BK_ACCESS_INVALID_REQUEST")
        supplied = body["pin"]
        valid_pin = hmac.compare_digest(supplied.encode("utf-8", "surrogatepass"), configured[1].encode())
        try:
            result = await run_in_threadpool(_attempt, attempt_path, now, valid_pin)
        except sqlite3.Error:
            return reply(503, detail="BK_ACCESS_UNAVAILABLE")
        if result != 200:
            response = reply(result, detail="BK_ACCESS_TRY_LATER" if result == 429 else "BK_ACCESS_WRONG_PIN")
            if result == 429:
                response.headers["Retry-After"] = str(LOCK_SECONDS)
            return response
        if body["role"] == "preview":
            if getattr(app.state, "visual_preview_status", None) != "ready":
                return reply(404, detail="BK_ACCESS_PREVIEW_UNAVAILABLE")
            response = reply(200, preview=True)
            response.set_cookie(BK_PREVIEW_COOKIE, mint_bk_preview(configured[0], now),
                                max_age=900, path="/avatar/v5", secure=True,
                                httponly=True, samesite="strict")
            return response
        key = bk_session_secret(admin)
        if not key:
            return reply(503, detail="BK_ACCESS_UNAVAILABLE")
        token = (issue_operator_token(key, clock) if body["role"] == "operator"
                 else issue_browser_token(key, clock, "web"))
        return reply(200, token=token)

    @app.post(PREFIX + "/forget", include_in_schema=False)
    async def forget(request: Request):
        if not own_post(request):
            return reply(403, detail="BK_ACCESS_ORIGIN_REQUIRED")
        response = reply(200, trusted=False)
        response.delete_cookie(COOKIE, path=PREFIX, secure=True, httponly=True, samesite="strict")
        response.delete_cookie(BK_PREVIEW_COOKIE, path="/avatar/v5", secure=True, httponly=True, samesite="strict")
        return response
