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
_TABLE = "/v1/table/campaigns"
_TABLE_REFERENCE = "/v1/table/reference"
_TABLE_CAMPAIGN = rf"{_TABLE}/{_ID}"
_TABLE_ACTORS = rf"{_TABLE_CAMPAIGN}/characters"
_ALLOWED = {
    "GET": rf"(?:{_CHARACTER}/decisions|{_TABLE}|{_TABLE_CAMPAIGN}(?:/export)?)",
    "POST": rf"(?:/v1/web/utterance|{_CAMPAIGN}/evidence|{_CHARACTER}/(?:recall|open|drafts/{_ID}/accept)|{_TABLE}|{_TABLE_REFERENCE}|{_TABLE_CAMPAIGN}/(?:characters|places|links|turn|scenes|turns/{_ID}/abandon))",
    "PUT": rf"(?:{_CHARACTER}/compact/{_ID}|{_TABLE_ACTORS}/{_ID}|{_TABLE_CAMPAIGN}/(?:active-scene|world))",
    "DELETE": rf"(?:{_CHARACTER}/compact/{_ID}|{_TABLE_CAMPAIGN})",
}
_WEB_FIELDS = {"text", "session_id", "continuity_campaign", "continuity_character", "remote_processing_allowed"}
_HEADERS = {"Cache-Control": "private, no-store"}


def pilot_path_allowed(method: str, path: str) -> bool:
    return method in _ALLOWED and re.fullmatch(_ALLOWED[method], path) is not None


def register_pilot_gateway(app, expected_token, clock, *, table_reference=None, public_recall=None):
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

    @app.get("/web/rpg-table", include_in_schema=False)
    async def table_entry():
        return RedirectResponse("/web/rpg-table.html", status_code=303, headers=_HEADERS)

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
        if path.startswith(_TABLE) and body and request.method in {"PUT", "POST"}:
            from amora.continuity.privacy import safe_metadata
            try:
                submitted = json.loads(body)
            except (ValueError, UnicodeError):
                return denied(422, "RPG_TABLE_INVALID_PAYLOAD")
            if not isinstance(submitted, dict):
                return denied(422, "RPG_TABLE_INVALID_PAYLOAD")
            if any(isinstance(submitted.get(field), str) and not safe_metadata(submitted[field])
                   for field in ("name", "history", "goal", "text", "tone")):
                return denied(422, "RPG_TABLE_PRIVATE_DATA_DENIED")
        if request.method == "POST" and path == _TABLE_REFERENCE:
            from amora.continuity.privacy import safe_metadata
            try:
                submitted = json.loads(body)
                topic = submitted["topic"].strip()
            except (ValueError, UnicodeError, TypeError, AttributeError, KeyError):
                return denied(422, "RPG_TABLE_INVALID_REFERENCE")
            if set(submitted) != {"topic"} or not 3 <= len(topic) <= 140 or not safe_metadata(topic):
                return denied(422, "RPG_TABLE_INVALID_REFERENCE")
            if public_recall is None:
                return denied(404, "RPG_TABLE_REFERENCE_UNAVAILABLE")
            if busy.locked():
                return denied(429, "RPG_PILOT_BUSY")
            async with busy:
                references, complete = await asyncio.to_thread(public_recall, topic)
            return JSONResponse({"references": references, "complete": complete}, headers=_HEADERS)
        if request.method == "POST" and re.fullmatch(_TABLE_ACTORS, path):
            try:
                posted = json.loads(body)
            except (ValueError, UnicodeError):
                return denied(422, "RPG_TABLE_INVALID_CHARACTER")
            if not isinstance(posted, dict) or "reference" in posted:
                return denied(422, "RPG_TABLE_INVALID_CHARACTER")
            template = posted.get("template")
            if isinstance(template, str) and template in {"amora", "king"} and table_reference:
                label, reference = table_reference(template)
                if not posted.get("name"):
                    posted["name"] = label
                posted["reference"] = reference
            body = json.dumps(posted).encode("utf-8")
        if busy.locked():
            return denied(429, "RPG_PILOT_BUSY")
        table_turn = request.method == "POST" and re.fullmatch(
            _TABLE_CAMPAIGN + r"/turn", path
        )
        # Narrator plus two sequential actors; retain the existing timeout for unrelated routes.
        timeout = 29 if table_turn else 20
        try:
            async with busy, httpx.AsyncClient(timeout=timeout, trust_env=False, follow_redirects=False) as client:
                result = await client.request(
                    request.method, f"http://127.0.0.1:{_PILOT_PORT}{path}",
                    content=body,
                    headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                )
        except httpx.TimeoutException:
            return denied(504, "RPG_TABLE_GATEWAY_TIMEOUT") if table_turn else denied(503, "RPG_PILOT_OFFLINE")
        except httpx.RequestError:
            return denied(503, "RPG_PILOT_OFFLINE")
        if "application/json" not in result.headers.get("content-type", "") or result.is_redirect:
            return denied(502, "RPG_PILOT_UNEXPECTED_RESPONSE")
        return Response(result.content, status_code=result.status_code, media_type="application/json", headers=_HEADERS)
