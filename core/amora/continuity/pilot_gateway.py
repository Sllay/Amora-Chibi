"""The HTTPS entry to the opt-in RPG pilot. Local lab routes remain local."""
from __future__ import annotations

import asyncio
import json
import os
import re

import httpx
from fastapi import Request
from fastapi.responses import JSONResponse, RedirectResponse, Response

from amora.operator_auth import operator_token_role

_PILOT_PORT = 18765
_MAX_BODY = 16384
_ID = r"[0-9a-fA-F-]{36}"
_CAMPAIGN = rf"/v1/continuity/campaigns/{_ID}"
_CHARACTER = rf"{_CAMPAIGN}/characters/{_ID}"
_ALLOWED = {
    "GET": rf"{_CHARACTER}/decisions",
    "POST": rf"(?:/v1/web/utterance|{_CAMPAIGN}/evidence|{_CHARACTER}/(?:recall|open|drafts/{_ID}/accept))",
    "PUT": rf"{_CHARACTER}/compact/{_ID}",
    "DELETE": rf"{_CHARACTER}/compact/{_ID}",
}
_WEB_FIELDS = {"text", "session_id", "continuity_campaign", "continuity_character", "remote_processing_allowed"}
_HEADERS = {"Cache-Control": "private, no-store"}


def pilot_path_allowed(method: str, path: str) -> bool:
    return method in _ALLOWED and re.fullmatch(_ALLOWED[method], path) is not None


def register_pilot_gateway(app, expected_token, clock):
    """Registered on the main Core only, never on the loopback child."""
    token = os.getenv("AMORA_RPG_PILOT_INTERNAL_TOKEN", "")
    if os.getenv("AMORA_MODE") != "cloud" or len(token) < 40:
        return
    busy = asyncio.Lock()

    @app.get("/web/rpg-pilot", include_in_schema=False)
    async def pilot_entry():
        # The shell is public; all campaign operations require the existing
        # Core operator credential and use an isolated child datastore.
        return RedirectResponse("/web/continuity.html?pilot=1", status_code=303, headers=_HEADERS)

    @app.api_route("/v1/operator/rpg-pilot/{tail:path}", methods=list(_ALLOWED), include_in_schema=False)
    async def pilot_api(tail: str, request: Request):
        def denied(status, message):
            return JSONResponse({"detail": message}, status_code=status, headers=_HEADERS)

        bearer = request.headers.get("authorization", "")
        if (getattr(request.state, "security_role", None) != "operator"
                or not bearer.startswith("Bearer ")
                or operator_token_role(bearer[7:], expected_token(), clock, dev_only=True) != "operator"):
            return denied(403, "RPG_PILOT_OWNER_REQUIRED")
        path = "/" + tail
        if request.scope["query_string"] or not pilot_path_allowed(request.method, path):
            return denied(404, "RPG_PILOT_ROUTE_NOT_FOUND")
        body = await request.body()
        if len(body) > _MAX_BODY:
            return denied(413, "RPG_PILOT_REQUEST_TOO_LARGE")
        if path == "/v1/web/utterance":
            try:
                posted = json.loads(body)
            except (ValueError, UnicodeError):
                return denied(422, "RPG_PILOT_INVALID_TURN")
            if not isinstance(posted, dict) or posted.keys() - (_WEB_FIELDS | {"continuity_only"}):
                return denied(422, "RPG_PILOT_INVALID_TURN")
            # Never fall back to general chat or accept identity overrides.
            body = json.dumps(posted | {"continuity_only": True}).encode("utf-8")
        if busy.locked():
            return denied(429, "RPG_PILOT_BUSY")
        try:
            async with busy, httpx.AsyncClient(timeout=20, trust_env=False, follow_redirects=False) as client:
                result = await client.request(
                    request.method, f"http://127.0.0.1:{_PILOT_PORT}{path}",
                    content=body,
                    headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                )
        except httpx.RequestError:
            return denied(503, "RPG_PILOT_OFFLINE")
        if "application/json" not in result.headers.get("content-type", "") or result.is_redirect:
            return denied(502, "RPG_PILOT_UNEXPECTED_RESPONSE")
        return Response(result.content, status_code=result.status_code, media_type="application/json", headers=_HEADERS)
