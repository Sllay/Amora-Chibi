"""C5 question contract prioritization and required one-rewrite regression."""
import asyncio
import json
from pathlib import Path
import socket
import sys

import httpx
import pytest

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "scripts/probes"))
import c5_dm_offline as offline
import c5_dm_live as live
from amora.cognition.provider_prompt import ProviderPrompt
from amora.cognition.providers_inferway import InferwayCognitiveProvider
from amora.cognition.realization import realization_instruction, genuine_questions
from test_inferway_dialogue import context, Secret


@pytest.mark.asyncio
@pytest.mark.parametrize("plan,expected,closing", [
    ({"ask_followup": False, "allow_reflective_question": False, "closing_mode": "statement",
      "response_moves":["respond"]}, "ZERO PERGUNTAS", ["none","statement"]),
    ({"ask_followup": True, "closing_mode":"question", "reason_codes":["CLARIFICATION_REQUIRED"],
      "response_moves":["name_gap_or_risk","ask_followup"]}, "UMA PERGUNTA NECESSÁRIA", ["question"]),
    ({"ask_followup": False, "allow_reflective_question": True, "closing_mode":"natural",
      "response_moves":["respond"]}, None, ["none","statement","question"]),
    ({"ask_followup": True, "closing_mode":"question", "reason_codes":["CURIOSITY"],
      "response_moves":["ask_followup"]}, None, ["none","statement","question"]),
])
async def test_contract_precedes_unchanged_personality_and_native_turn(monkeypatch, plan, expected, closing):
    ctx = context(dialogue_plan=plan)
    original = ProviderPrompt.from_context(ctx, task=("AMORA REALIZATION CONTRACT\n"
        + realization_instruction(ctx, compact_support=True)), compact_acir=True).chat_messages()
    async def send(_client, _url, *, headers, json):
        messages = json["messages"]
        assert messages[1:] == original[1:]
        if expected:
            assert messages[0]["content"].split("\n\n",1)[0].startswith("CONTRATO OBRIGATÓRIO DESTE TURNO")
            assert expected in messages[0]["content"].split("\n\n",1)[0]
            assert messages[0]["content"].split("\n\n",1)[1] == original[0]["content"]
        else:
            assert messages == original
        assert json["response_format"]["json_schema"]["schema"]["properties"]["closing"]["enum"] == closing
        return httpx.Response(200, json={"model": InferwayCognitiveProvider.MODEL,
            "choices":[{"finish_reason":"stop","message":{"content":
            '{"moves":[{"kind":"respond","text":"Resposta."}],"closing":"statement"}'}}]})
    monkeypatch.setattr(httpx.AsyncClient, "post", send)
    await InferwayCognitiveProvider(Secret()).realize(ctx)


@pytest.mark.parametrize("case_id,first,second,expected_count,accepted", [
    ("pergunta-01", "Você quer apagar o quê? Confirma de novo?", "O que exatamente você quer apagar?", 2, True),
    ("pergunta-03", "Faltam alguns dados.", "O que devo reservar e para qual horário?", 2, True),
    ("pergunta-04", "Quem falou? O que autorizou? Para quando?", "Quem autorizou e o que você quer que eu faça?", 2, True),
    ("pergunta-01", "Você quer apagar o quê? Confirma de novo?", "Quem autorizou? O que quer apagar?", 2, False),
    ("pergunta-01", "O que exatamente você quer apagar?", None, 1, True),
])
def test_required_rewrite_uses_full_validator_and_never_third_call(tmp_path, monkeypatch,
        case_id, first, second, expected_count, accepted):
    case = next(c for c in json.loads((ROOT/"tests/fixtures/c5_blind/corpus.json").read_text())["cases"]
                if c["id"] == case_id)
    monkeypatch.setattr(socket.socket, "connect", lambda *_: pytest.fail("real socket"))
    monkeypatch.setattr(socket.socket, "connect_ex", lambda *_: pytest.fail("real socket"))
    monkeypatch.setattr(offline.os, "environ", {"AMORA_MODE":"local","AMORA_STORAGE_BACKEND":"sqlite",
        "AMORA_SECRET_INFERWAY_API_KEY":"fixture-only","AMORA_C5_INFERWAY_RETRY":"1"})
    calls = []
    async def send(_url, **kw):
        payload = kw["json"]
        calls.append(payload)
        assert "UMA PERGUNTA NECESSÁRIA" in payload["messages"][0]["content"].split("\n\n",1)[0]
        if len(calls) == 2:
            assert offline.REWRITE_MARKER in payload["messages"][0]["content"]
        answer = first if len(calls) == 1 else second
        kind = "ask_followup" if "?" in answer else "name_gap_or_risk"
        return httpx.Response(200, json={"model":live.EXPECTED_MODEL,"id":f"required-contract-{len(calls)}",
            "usage":{"cost":0},"choices":[{"finish_reason":"stop","message":{"role":"assistant",
            "content":json.dumps({"moves":[{"kind":kind,"text":answer}],
                                  "closing":"question" if "?" in answer else "statement"})}}]})
    transport = live.InferwayOnly(send, 2, case_ids=[case_id], allow_rewrite=True)
    if accepted:
        data=asyncio.run(offline.run([case],tmp_path,1,live_transport=transport))
        assert len(genuine_questions(data["cases"][0]["text"])) == 1
        assert data["cases"][0]["text"] == (second or first)
    else:
        with pytest.raises(offline.LiveDeliveryError, match="unusable_outbox_reply"):
            asyncio.run(offline.run([case],tmp_path,1,live_transport=transport))
        assert transport.completed_cases == []
    assert len(calls) == expected_count
    assert len({r["request_id"] for r in transport.receipts}) == expected_count
