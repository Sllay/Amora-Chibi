"""Explicit one-shot, read-only credential/model catalogue audit.

python -m amora.cognition.provider_account_audit --live
Uses the same AMORA_SECRET_* environment names as Core. No prompts, no
generation, no raw response, no credentials or URLs containing keys in output.
A catalogue success is not proof of inference readiness or quota.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from urllib.parse import quote

import httpx


def _status(code):
    if code == 200:
        return "catalogue_reachable"
    if code == 401:
        return "authentication_rejected"
    if code == 403:
        return "permission_rejected"
    if code == 404:
        return "endpoint_or_model_not_found"
    if code == 429:
        return "rate_limited"
    if code == 402:
        return "billing_or_credit_required"
    if 500 <= code <= 599:
        return "upstream_unavailable"
    return "http_rejected"


async def audit(secrets, *, client, models):
    # Fixed HTTPS endpoints only, no redirects, one request per probe.
    specs = [
        ("groq", "GROQ_API_KEY", "https://api.groq.com/openai/v1/models"),
        ("gemini", "GEMINI_API_KEY", "https://generativelanguage.googleapis.com/v1beta/models/"
            + quote(models["gemini"].removeprefix("models/"), safe="")),
        ("openrouter_key", "OPENROUTER_API_KEY", "https://openrouter.ai/api/v1/key"),
        ("openrouter_catalogue", "OPENROUTER_API_KEY", "https://openrouter.ai/api/v1/models"),
    ]
    rows = {}
    for label, name, url in specs:
        key = secrets.get(name)
        if not key:
            rows[label] = {"status": "not_configured"}
            continue
        headers = ({"x-goog-api-key": key} if label == "gemini"
                   else {"Authorization": "Bearer " + key})
        try:
            response = await client.get(url, headers=headers, follow_redirects=False)
            row = {"status": _status(response.status_code), "http_status": response.status_code}
            if response.status_code == 200:
                root = response.json()
                if not isinstance(root, dict):
                    rows[label] = {"status": "invalid_catalogue", "http_status": 200}
                    continue
                if label == "groq":
                    data = root.get("data")
                    row["model_listed"] = (any(isinstance(m, dict) and m.get("id") == models["groq"]
                                              for m in data) if isinstance(data, list) else None)
                elif label == "gemini":
                    row["generation_method_listed"] = "generateContent" in (root.get("supportedGenerationMethods") or [])
                elif label == "openrouter_key":
                    data = root.get("data")
                    if isinstance(data, dict):
                        row["free_tier"] = data.get("is_free_tier") if type(data.get("is_free_tier")) is bool else None
                elif label == "openrouter_catalogue":
                    data = root.get("data")
                    if isinstance(data, list):
                        candidates = []
                        for entry in data:
                            if not isinstance(entry, dict):
                                continue
                            model_id = entry.get("id")
                            params = entry.get("supported_parameters") or []
                            if not isinstance(model_id, str) or not model_id.endswith(":free"):
                                continue
                            if not isinstance(params, list) or not ({"response_format", "structured_outputs"} & set(x for x in params if isinstance(x,str))):
                                continue
                            candidates.append(model_id)
                        row["free_structured_catalogue_count"] = len(set(candidates))
                        row["configured_model_listed"] = any(isinstance(m, dict) and m.get("id") == models["openrouter"] for m in data)
            rows[label] = row
        except httpx.TimeoutException:
            rows[label] = {"status": "transport_timeout"}
        except (httpx.HTTPError, ValueError, TypeError):
            rows[label] = {"status": "transport_or_catalogue_error"}
    return rows


class EnvironmentSecrets:
    def get(self, name):
        # Match SecretStore environment precedence. Do not silently test a
        # different bare key from the one Core loads.
        return os.environ.get("AMORA_SECRET_" + name)


async def run():
    models = {"groq": os.getenv("AMORA_GROQ_DIALOGUE_MODEL", "qwen/qwen3.8-27b"),
              "gemini": os.getenv("AMORA_GEMINI_COGNITION_MODEL", "gemini-3.5-flash-lite"),
              "openrouter": os.getenv("AMORA_OPENROUTER_DIALOGUE_MODEL", "openrouter/free")}
    async with httpx.AsyncClient(timeout=httpx.Timeout(20, connect=10), follow_redirects=False) as client:
        return await audit(EnvironmentSecrets(), client=client, models=models)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()
    if not args.live:
        parser.error("--live is required")
    print(json.dumps({"generation_performed": False, "results": asyncio.run(run())}, sort_keys=True))


if __name__ == "__main__":
    main()
