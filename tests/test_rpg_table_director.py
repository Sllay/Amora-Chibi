import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from amora.cognition.providers import ProviderError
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


def _invoke(provider, *, consent=True, premise=PREMISE, turns=None, cast_names=("Amora", "King"), world=None):
    return director.realize_table_director(_core(provider), premise=premise,
        turns=[ACCEPTED] if turns is None else turns, known_places=["Casa"], cast_names=cast_names,
        remote_processing_allowed=consent, world=world)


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
    "King se levanta vai ate o interruptor e acende a luz.",
    "O dono da casa vai até o interruptor.",
    "Sem hesitar, se levanta e vai até o interruptor.",
    "A chuva bate no telhado; em seguida aperta o interruptor.",
    "A luz se apaga. Dá um passo à frente e resolve abrir a janela.",
    "A luz se apaga. Em seguida estende a mão para o interruptor.",
    "Por fim, escolheu deixar a janela aberta.",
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
    assert provider.calls == 2


@pytest.mark.parametrize(("old", "beat", "kind"), [
    ("A lâmpada no corredor pisca duas vezes.", "No corredor as luzes oscilam duas vezes de novo.", "direction"),
    ("O marcador vermelho fica na segunda gaveta.", "Uma nota aponta que o marcador vermelho fica na segunda gaveta.", "dialogue"),
])
def test_recovers_old_rewording_and_player_echo_with_one_repair(old, beat, kind):
    class Provider(FakeProvider):
        async def realize(self, context):
            self.calls += 1
            evidence = context._continuity_evidence
            assert old not in json.dumps(evidence, ensure_ascii=False)
            if self.calls == 1:
                return _result(beat)
            assert evidence["retry_reason"] == "RPG_DIRECTOR_REPEATED"
            task, data = director.provider_prompt_sections(evidence)
            assert "Nova tentativa" in task and beat not in data and "retry_reason" not in data
            return _result(DIRECTION)

    previous = SOUND | {"kind": kind, "text": old}
    assert asyncio.run(_invoke(Provider(None), turns=[previous, *([ACCEPTED] * 10)])) == DIRECTION


@pytest.mark.parametrize(("premise", "world", "accepts"), [
    (PREMISE, {}, False),
    (PREMISE, {"tone": "Fantasia cômica", "rules": ["Fantasmas podem atravessar paredes."]}, True),
    ("Hoje é uma cena comum, sem sobrenatural.", {"tone": "Fantasia"}, False),
    ("Uma aparição foi estabelecida na cena.", {}, True),
    (PREMISE, {"rules": ["Não existem fantasmas neste mundo."]}, False),
])
def test_supernatural_requires_owner_grounding(premise, world, accepts):
    beat = "Um fantasma atravessa a parede do corredor em pleno dia."
    ai_guess = SOUND | {"text": "Um fantasma aparece atrás da porta."}
    provider = FakeProvider(_result(beat))
    if accepts:
        assert asyncio.run(_invoke(provider, premise=premise, turns=[ai_guess], world=world)) == beat
        assert provider.calls == 1
    else:
        with pytest.raises(director.TableDirectorError, match="RPG_DIRECTOR_TONE_MISMATCH"):
            asyncio.run(_invoke(provider, premise=premise, turns=[ai_guess], world=world))
        assert provider.calls == 2


def test_director_keeps_real_reversal_in_same_room():
    old = SOUND | {"text": "A luz do corredor se apaga perto da despensa."}
    restored = "A luz do corredor se acende perto da despensa."
    assert asyncio.run(_invoke(FakeProvider(_result(restored)), turns=[old])) == restored


@pytest.mark.parametrize(("tone", "latest", "accepts"), [
    ("Drama cotidiano realista", "O grupo chega à mesa do piquenique.", False),
    (director.NEUTRAL_TONE, "Agora começa uma cena normal, no parque.", False),
    (director.NEUTRAL_TONE, "O grupo chega à mesa do piquenique.", True),
])
def test_owner_latest_explicit_style_outranks_older_horror(tone, latest, accepts):
    old_guide = SOUND | {"origin":"human", "text":"A primeira parte era uma história de terror com fantasmas."}
    apparition = "Um fantasma atravessa a parede do pavilhão."
    provider = FakeProvider(_result(apparition))
    if accepts:
        assert asyncio.run(_invoke(provider, premise=latest, turns=[old_guide], world={"tone": tone})) == apparition
    else:
        with pytest.raises(director.TableDirectorError, match="RPG_DIRECTOR_TONE_MISMATCH"):
            asyncio.run(_invoke(provider, premise=latest, turns=[old_guide], world={"tone": tone}))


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


def test_deadline_is_bounded_and_provider_fields_cannot_mutate_world(monkeypatch, caplog):
    provider = FakeProvider(_result() | {"moves":[{"kind":"direction", "text":DIRECTION, "map":{}}]})
    with pytest.raises(director.TableDirectorError, match="RPG_DIRECTOR_INVALID_OUTPUT"):
        asyncio.run(_invoke(provider))

    calls = 0

    async def slow(_):
        nonlocal calls
        calls += 1
        await asyncio.sleep(9)

    monkeypatch.setattr(provider, "realize", slow)
    monkeypatch.setattr(director, "_TIMEOUT_SECONDS", .01)
    with pytest.raises(director.TableDirectorError, match="RPG_DIRECTOR_TIMEOUT"):
        asyncio.run(_invoke(provider))
    assert calls == 1
    assert "RPG_DIRECTOR_TIMEOUT stage=local_deadline elapsed_ms=" in caplog.text


@pytest.mark.parametrize(("exception", "stage"), [
    (ProviderError("sentinela privativa", status_code=504), "provider_504"),
    (httpx.ReadTimeout("sentinela privativa"), "http_transport"),
])
def test_distinguishes_provider_timeout_without_logging_payload(monkeypatch, caplog, exception, stage):
    provider = FakeProvider(None)
    calls = 0

    async def fail(_):
        nonlocal calls
        calls += 1
        raise exception

    monkeypatch.setattr(provider, "realize", fail)
    with pytest.raises(director.TableDirectorError, match="^RPG_DIRECTOR_TIMEOUT$"):
        asyncio.run(_invoke(provider))
    assert calls == 1
    assert f"RPG_DIRECTOR_TIMEOUT stage={stage} elapsed_ms=" in caplog.text
    assert "sentinela privativa" not in caplog.text
    assert PREMISE not in caplog.text


@pytest.mark.parametrize("alias", ["BK", "B.K.", "BadKing", "Bad-King", "Kíng", "Ki\u200bng"])
def test_blocks_owner_alias_even_with_renamed_card(alias):
    provider = FakeProvider(_result(f"{alias} foi até o interruptor e acendeu a luz."))
    with pytest.raises(director.TableDirectorError, match="RPG_DIRECTOR_INVALID_OUTPUT"):
        asyncio.run(_invoke(provider, cast_names=("Amora", "Visitante de Cinza")))


def test_accepts_world_direction_with_portuguese_place_prepositions():
    beat = "A luz vai e volta nos arredores da casa."
    assert asyncio.run(_invoke(FakeProvider(_result(beat)))) == beat



@pytest.mark.parametrize("beat", [
    "O interruptor estala e a luz acende no corredor.",
    "O vento vira e abre a janela um palmo.",
    "A fumaça se levanta devagar nos cantos da sala.",
    "Junto à mesa, a lanterna pisca duas vezes.",
])
def test_preserves_observable_physical_developments(beat):
    assert asyncio.run(_invoke(FakeProvider(_result(beat)))) == beat
