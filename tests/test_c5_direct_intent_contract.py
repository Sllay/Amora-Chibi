"""Regression of explicit requested joke, vent and one necessary question."""
import asyncio
import json
from pathlib import Path
import re
import socket
import sys

import httpx
import pytest

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "scripts/probes"))
import c5_dm_offline as offline
import c5_dm_live as live
from amora.cognition.dialogue import DialogueOrchestrator
from amora.cognition.realization import genuine_questions
from test_inferway_dialogue import context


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
        assert expected_first in payload["messages"][0]["content"].split("\n\n",1)[0]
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
            assert re.fullmatch(props["text"]["pattern"],'Ela falou: “Você vem?” Foi só uma citação.')
        assert re.fullmatch(props["text"]["pattern"],answer)
        assert not re.fullmatch(props["text"]["pattern"],invalid)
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
