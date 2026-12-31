"""Regression of explicit requested joke, vent and one necessary question."""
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
from amora.cognition.dialogue import DialogueOrchestrator
from amora.cognition.realization import genuine_questions, realization_instruction
from amora.cognition.provider_prompt import ProviderPrompt
from amora.cognition.providers_inferway import InferwayCognitiveProvider
from amora.cognition.expressive_profile import profile_text
from amora.cognition.providers_identity import _realization_schema
from test_inferway_dialogue import context, Secret


@pytest.mark.parametrize("text,expected", [
    ("Conta uma piada ai, Amora.", "EXPLICIT_JOKE_REQUEST"),
    ("Faz uma piada com cafe, vai.", "EXPLICIT_JOKE_REQUEST"),
    ("Amora, me conta uma piada de gato", "EXPLICIT_JOKE_REQUEST"),
    ("Briguei com meu irmão de novo. Não quero conselho, só desabafar.", "EXPLICIT_VENT_ONLY"),
    ("Quero só desabafar sobre isso.", "EXPLICIT_VENT_ONLY"),
    ("Ele falou: 'conta uma piada' e eu ri", None),
    ("Não conte uma piada agora.", None),
    ("Eu gosto de piada de café.", None),
    ("Não quero só desabafar, me ajuda.", None),
])
def test_explicit_contract_not_casual_mentions_or_reported_speech(text,expected):
    plan=DialogueOrchestrator().plan(context(user_text=text))
    reasons=set(plan.reason_codes)
    if expected:
        assert expected in reasons
        assert not plan.ask_followup and not plan.allow_reflective_question and not plan.offer_help
        assert "advance_topic" not in plan.response_moves and plan.closing_mode=="statement"
    else:
        assert not {"EXPLICIT_JOKE_REQUEST","EXPLICIT_VENT_ONLY"} & reasons


@pytest.mark.parametrize("cid,expected_first,answer", [
    ("piada-01","PEDIDO EXPLÍCITO DE PIADA","O lápis pediu demissão porque vivia na ponta."),
    ("piada-03","PEDIDO EXPLÍCITO DE PIADA","O café pediu aumento porque sustentava a equipe inteira."),
    ("desabafo-04","PEDIDO EXPLÍCITO DE DESABAFO","Brigar com teu irmão de novo deve cansar demais. Tô contigo."),
    ("pergunta-01","UMA PERGUNTA NECESSÁRIA","O que exatamente você quer apagar?"),
])
def test_four_real_core_contract_paths_schema_and_bounded_rewrite(tmp_path,monkeypatch,cid,expected_first,answer):
    case=next(c for c in json.loads((ROOT/"tests/fixtures/c5_blind/corpus.json").read_text())["cases"] if c["id"]==cid)
    monkeypatch.setattr(socket.socket,"connect",lambda *_: pytest.fail("real socket"))
    monkeypatch.setattr(socket.socket,"connect_ex",lambda *_: pytest.fail("real socket"))
    monkeypatch.setattr(offline.os,"environ",{"AMORA_MODE":"local","AMORA_STORAGE_BACKEND":"sqlite",
        "AMORA_SECRET_INFERWAY_API_KEY":"fixture-only","AMORA_C5_INFERWAY_RETRY":"1"})
    calls=[]
    required=cid=="pergunta-01"
    async def send(_url,**kw):
        payload=kw["json"]
        calls.append(payload)
        system=payload["messages"][0]["content"]
        assert expected_first in system.split("\n\n",1)[0]
        if cid.startswith("piada-"):
            assert '"closing":"none|statement|question"' not in system
            assert 'Formato: {"moves":[{"kind":"tell_requested_joke","text":"<premissa declarativa e punchline>"}],"closing":"statement"}.' in system
            assert system.rsplit("\n\n",1)[-1].startswith("REALIZAÇÃO FINAL DO CORE — PIADA PEDIDA")
            assert "Termine exatamente na graça." in system.rsplit("\n\n",1)[-1]
        else:
            assert "REALIZAÇÃO FINAL DO CORE — PIADA PEDIDA" not in system
        schema=payload["response_format"]["json_schema"]["schema"]
        moves=schema["properties"]["moves"]
        assert moves["maxItems"]==1
        props=moves["items"]["properties"]
        allowed=props["kind"]["enum"]
        if required:
            assert allowed==["ask_followup"] and schema["properties"]["closing"]["enum"]==["question"]
            invalid="O que você quer apagar? Posso mandar?"
        else:
            assert "advance_topic" not in allowed and schema["properties"]["closing"]["enum"]==["statement"]
            invalid="Tô aqui. Quer conversar? Tudo bem."
        # Use only the exact wire vocabulary already exercised by the earlier
        # accepted schemas; text semantics remain the Core validator's job.
        assert props["text"] == {"type":"string","minLength":1,"maxLength":1200}
        previous = _realization_schema(context(user_text=case["user_message"]))
        def keywords(node):
            if not isinstance(node,dict):
                return set()
            out=set(node)
            if "properties" in node:
                for child in node["properties"].values():
                    out |= keywords(child)
            if "items" in node:
                out |= keywords(node["items"])
            return out
        assert keywords(schema) <= keywords(previous) | {"enum"}
        assert "pattern" not in keywords(schema)
        # Deliberately emulate a provider ignoring schema once; the unchanged
        # Core validator must reject and use only one same-route rewrite.
        text=invalid if len(calls)==1 else answer
        closing="question" if required else "statement"
        return httpx.Response(200,json={"model":live.EXPECTED_MODEL,"id":f"contract-{cid}-{len(calls)}",
            "usage":{"cost":0},"choices":[{"finish_reason":"stop","message":{"role":"assistant",
            "content":json.dumps({"moves":[{"kind":allowed[0],"text":text}],"closing":closing})}}]})
    transport=live.InferwayOnly(send,2,case_ids=[cid],allow_rewrite=True)
    result=asyncio.run(offline.run([case],tmp_path,1,live_transport=transport))
    output=result["cases"][0]["text"]
    assert output==answer and len(genuine_questions(output))==(1 if required else 0)
    assert len(calls)==2 and len({r["request_id"] for r in transport.receipts})==2


@pytest.mark.asyncio
@pytest.mark.parametrize("profile",["core-v1","amora-v3"])
async def test_joke_wire_keeps_profile_context_and_structural_schema(monkeypatch,profile):
    ctx=context(user_text="Conta uma piada sobre bicicleta.",expression_profile=profile)
    plan=DialogueOrchestrator().plan(ctx)
    ctx=ctx.model_copy(update={"dialogue_plan":plan.model_dump(mode="json")})
    original=ProviderPrompt.from_context(ctx,task="AMORA REALIZATION CONTRACT\n"+realization_instruction(ctx,compact_support=True),compact_acir=True)
    prior_schema=_realization_schema(ctx)
    prior_schema["properties"]["moves"]["maxItems"]=1
    prior_schema["properties"]["closing"]["enum"]=["statement"]
    async def send(_client,_url,*,headers,json):
        messages=json["messages"]
        system=messages[0]["content"]
        assert messages[1:]==original.chat_messages()[1:]
        assert original.context in system
        if profile=="amora-v3":
            assert profile_text(profile) in system
        # The old body is identical other than the generated example, and
        # the new prefix/suffix don't change the native user or evidence.
        prior_example='Formato: {"moves":[{"kind":"...","text":"..."}],"closing":"none|statement|question"}; quando autorizado, acrescente "self_choices":[{"key":"...","value":"..."}]. '
        next_example='Formato: {"moves":[{"kind":"tell_requested_joke","text":"<premissa declarativa e punchline>"}],"closing":"statement"}. '
        assert original.system_text.replace(prior_example,next_example,1) in system
        assert json["response_format"]["json_schema"]["schema"]==prior_schema
        assert "pattern" not in prior_schema["properties"]["moves"]["items"]["properties"]["text"]
        return httpx.Response(200,json={"model":InferwayCognitiveProvider.MODEL,"choices":[{"finish_reason":"stop","message":{"content":'{"moves":[{"kind":"tell_requested_joke","text":"A bicicleta pediu férias porque estava sempre rodando."}],"closing":"statement"}'}}]})
    monkeypatch.setattr(httpx.AsyncClient,"post",send)
    await InferwayCognitiveProvider(Secret()).realize(ctx)


def test_joke_rejects_same_shape_as_real_probe_without_rewrite(tmp_path,monkeypatch):
    case=next(c for c in json.loads((ROOT/"tests/fixtures/c5_blind/corpus.json").read_text())["cases"] if c["id"]=="piada-01")
    monkeypatch.setattr(socket.socket,"connect",lambda *_:pytest.fail("real socket"))
    monkeypatch.setattr(socket.socket,"connect_ex",lambda *_:pytest.fail("real socket"))
    monkeypatch.setattr(offline.os,"environ",{"AMORA_MODE":"local","AMORA_STORAGE_BACKEND":"sqlite",
        "AMORA_SECRET_INFERWAY_API_KEY":"fixture-only","AMORA_C5_INFERWAY_RETRY":"0"})
    calls=[]
    async def send(_url,**kw):
        calls.append(kw["json"])
        return httpx.Response(200,json={"model":live.EXPECTED_MODEL,"id":"synthetic-rejection","usage":{"cost":0},
            "choices":[{"finish_reason":"stop","message":{"role":"assistant","content":
                '{"moves":[{"kind":"tell_requested_joke","text":"Quer ouvir uma piada?"}],"closing":"statement"}'}}]})
    t=live.InferwayOnly(send,1,case_ids=["piada-01"],allow_rewrite=False)
    with pytest.raises(offline.LiveDeliveryError,match="unusable_outbox_reply") as exc:
        asyncio.run(offline.run([case],tmp_path,1,live_transport=t))
    assert exc.value.delivery_diagnostics["core_rejection_code"]=="FOLLOWUP_NOT_AUTHORIZED"
    assert len(calls)==len(t.receipts)==1 and t.completed_cases==[]
