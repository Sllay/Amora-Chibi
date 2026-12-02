import httpx
import pytest

from amora.cognition.context_budget import ContextBudgetExceeded, fit_adaptive_dialogue
from amora.cognition.provider_account_audit import audit
from amora.cognition.providers_openrouter import _safe_error_category, _category_status
from test_cpgi_run02 import context


def test_qwen_free_envelope_cannot_send_observed_oversized_request():
    ctx = context()
    ctx.expression_profile = "amora-v3"
    ctx.token_budget = 20000
    original = ctx.model_copy(deep=True)
    def build(c):
        return {"model": "qwen/qwen3.8-27b", "max_tokens": 320,
                "evidence": "e" * 46000}
    with pytest.raises(ContextBudgetExceeded):
        fit_adaptive_dialogue(ctx, build, descriptor=None, provider="groq")
    assert ctx == original


def test_openrouter_safe_categories_never_echo_error_body():
    assert _safe_error_category({"error":{"type":"provider_overloaded","message":"PRIVATE"}}) == "provider_overloaded"
    assert _category_status("provider_overloaded") == 503
    assert _safe_error_category({"error":{"message":"PRIVATE","code":"PRIVATE"}}) == "unknown"


@pytest.mark.asyncio
async def test_read_only_audit_redacts_and_distinguishes_auth_from_availability():
    class Secrets:
        def get(self, name):
            return "fake-private-key"
    calls = []
    def handler(request):
        calls.append(request)
        assert request.method == "GET"
        assert "fake-private-key" not in str(request.url)
        if request.url.host == "api.groq.com":
            return httpx.Response(200, json={"data":[{"id":"qwen/qwen3.8-27b"}]})
        if request.url.host == "generativelanguage.googleapis.com":
            return httpx.Response(503, json={"error":{"message":"fake-private-key"}})
        if request.url.path.endswith("/key"):
            return httpx.Response(401, json={"error":"fake-private-key"})
        return httpx.Response(200, json={"data":[
            {"id":"synthetic/model:free","supported_parameters":["response_format"]},
            {"id":"synthetic/paid","supported_parameters":["response_format"]}]})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        rows = await audit(Secrets(), client=client, models={"groq":"qwen/qwen3.8-27b",
                            "gemini":"gemini-3.5-flash-lite","openrouter":"openrouter/free"})
    assert len(calls) == 4
    assert rows["groq"]["model_listed"]
    assert rows["gemini"]["status"] == "upstream_unavailable"
    assert rows["openrouter_key"]["status"] == "authentication_rejected"
    assert rows["openrouter_catalogue"]["free_structured_catalogue_count"] == 1
    assert "fake-private-key" not in str(rows)
