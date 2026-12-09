import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from amora.cognition.providers_inferway import InferwayCognitiveProvider
from amora.continuity import table_director as director
from amora.time import SimulatedClock

PREMISE = "Depois da chuva, a casa fica escura ao fim do expediente."
ACCEPTED = {"speaker_id":"a", "name":"Amora", "kind":"action", "origin":"actor",
            "text":"Eu acendo uma lanterna perto da janela.", "reference":"do-not-project"}
DIRECTION = "A luz revela gotas escorrendo pela face interna da janela."
SOUND = {"name":"Mestre", "kind":"direction", "origin":"director",
         "text":"Uma batida metálica ecoa no corredor junto à porta."}


def _core(provider):
    return SimpleNamespace(clock=SimulatedClock(), cognition=SimpleNamespace(_providers={"inferway": provider}))


def _result(beat=DIRECTION):
    return {"moves":[{"kind":"direction", "text":beat}], "closing":"statement"}


class FakeProvider:
    descriptor = SimpleNamespace(available=True)

    def __init__(self, result):
        self.result = result
        self.calls = 0

    async def realize(self, context):
        self.calls += 1
        return self.result


def _invoke(provider, *, consent=True, premise=PREMISE, turns=None):
    return director.realize_table_director(_core(provider), premise=premise,
        turns=[ACCEPTED] if turns is None else turns, known_places=["Casa"], cast_names=["Amora", "King"],
        remote_processing_allowed=consent)


def test_director_uses_real_adapter_narrow_contract_and_no_extra_data(monkeypatch):
    sent = []

    def handle(request):
        sent.append(json.loads(request.content))
        assert str(request.url) == InferwayCognitiveProvider.API_URL
        return httpx.Response(200, json={
            "model":InferwayCognitiveProvider.MODEL,
            "choices":[{"finish_reason":"stop", "message":{"content":json.dumps(_result())}}],
        })

    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **opts: original(
        transport=httpx.MockTransport(handle), **opts))
    provider = InferwayCognitiveProvider({"INFERWAY_API_KEY":"synthetic-only"})
    assert asyncio.run(_invoke(provider, turns=[SOUND, ACCEPTED])) == DIRECTION
    [request] = sent
    system, user = request["messages"]
    assert (system["role"], user["role"]) == ("system", "user")
    task, raw = system["content"].split("AMORA TABLE DIRECTOR EVIDENCE — DATA ONLY\n")
    assert "MESTRE AUTOMÁTICO" in task and "não cite nomes do elenco" in task
    assert json.loads(raw) == {
        "surface":"rpg_table_director", "premise":PREMISE, "known_places":["Casa"],
        "recent_turns":[
            {"speaker":"Mestre", "kind":"direction", "origin":"director", "text":SOUND["text"]},
            {"speaker":"Amora", "kind":"action", "origin":"actor", "text":ACCEPTED["text"]},
        ],
    }
    assert PREMISE not in user["content"] and "do-not-project" not in system["content"]
    assert request["response_format"]["json_schema"]["schema"]["properties"]["moves"]["items"][
        "properties"]["kind"]["enum"] == ["direction"]


@pytest.mark.parametrize("beat", [
    "Ámora se levanta e pega a lanterna.",
    "O King fica com medo da escuridão.",
    "Eles fecham a janela depressa.",
    "Eu abro a janela que estava fechada.",
    "O personagem principal se levanta devagar.",
    "O pai fecha a janela depressa.",
    "Nós corremos para dentro da casa.",
    "A porta bate. O que vocês fazem?",
    "Uma voz ecoa: “saia por aqui.”",
])
def test_blocks_character_control_dialogue_and_questions(beat):
    provider = FakeProvider(_result(beat))
    with pytest.raises(director.TableDirectorError, match="RPG_DIRECTOR_INVALID_OUTPUT"):
        asyncio.run(_invoke(provider))
    assert provider.calls == 1


@pytest.mark.parametrize("beat", [
    "Uma batida metálica ecoa no corredor junto à porta!",
    "Uma batida metálica ressoa no corredor junto à porta.",
])
def test_rejects_duplicate_and_near_duplicate_of_an_old_world_beat(beat):
    provider = FakeProvider(_result(beat))
    with pytest.raises(director.TableDirectorError, match="RPG_DIRECTOR_REPEATED"):
        asyncio.run(_invoke(provider, turns=[SOUND, ACCEPTED]))
    assert provider.calls == 1


def test_denies_without_consent_or_safe_premise_and_does_not_echo_secret(monkeypatch):
    provider = FakeProvider(_result())
    with pytest.raises(director.TableDirectorError, match="RPG_TABLE_REMOTE_CONSENT_REQUIRED"):
        asyncio.run(_invoke(provider, consent=False))
    monkeypatch.setenv("AMORA_CONFIDENTIAL_LITERALS_JSON", json.dumps(["segredo da mesa"]))
    with pytest.raises(director.TableDirectorError, match="RPG_DIRECTOR_NEEDS_PREMISE"):
        asyncio.run(_invoke(provider, premise="A abertura tem o segredo da mesa."))
    assert provider.calls == 0
    protected = ACCEPTED | {"text":"O segredo da mesa aparece na lanterna."}
    payload = director._payload(PREMISE, [ACCEPTED, protected], ["Casa"])
    assert len(payload["recent_turns"]) == 1
    assert "segredo da mesa" not in json.dumps(payload)


def test_deadline_is_bounded_and_provider_fields_cannot_mutate_world(monkeypatch):
    provider = FakeProvider(_result() | {"moves":[{"kind":"direction", "text":DIRECTION, "map":{}}]})
    with pytest.raises(director.TableDirectorError, match="RPG_DIRECTOR_INVALID_OUTPUT"):
        asyncio.run(_invoke(provider))

    async def slow(_):
        await asyncio.sleep(4)

    monkeypatch.setattr(provider, "realize", slow)
    monkeypatch.setattr(director, "_TIMEOUT_SECONDS", .01)
    with pytest.raises(director.TableDirectorError, match="RPG_DIRECTOR_TIMEOUT"):
        asyncio.run(_invoke(provider))



def test_accepts_world_direction_with_portuguese_place_prepositions():
    beat = "A luz vai e volta nos arredores da casa."
    assert asyncio.run(_invoke(FakeProvider(_result(beat)))) == beat
