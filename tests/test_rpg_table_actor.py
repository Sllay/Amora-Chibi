import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from amora.cognition.providers_inferway import InferwayCognitiveProvider
from amora.continuity import table_actor
from amora.continuity.table_actor import TableActorError, realize_table_actor
from amora.time import SimulatedClock


ACTOR = dict(id="npc-1", name="Nara", history="Cuida da estação.", goal="Achar a lanterna.",
             control="ai", location_id="casa", private_owner_profile="must-not-leak")
TURN = dict(id="turn-1", speaker_id=None, name="Mestre", kind="direction",
            text="Uma luz passa na janela.", hidden_text="must-not-leak")
PLACES = [{"id":"casa", "name":"Casa"}, {"id":"mata", "name":"Mata"}]
LINKS = [{"source":"casa", "target":"mata", "distance":"near"},
         {"source":"casa", "target":"forbidden", "distance":"far"}]


def invoke(core, *, actor=ACTOR, turns=None, continuing=False):
    return realize_table_actor(core, actor=actor, visible_turns=[TURN] if turns is None else turns,
                               known_places=PLACES, known_links=LINKS, cast_names=["Lia", "Iara"],
                               continuing=continuing)


def _core(provider):
    return SimpleNamespace(clock=SimulatedClock(),
                           cognition=SimpleNamespace(_providers={"inferway":provider}))


class FakeProvider:
    def __init__(self, raw, *, available=True):
        self.raw = raw
        self.descriptor = SimpleNamespace(available=available)
        self.calls = 0

    async def realize(self, context):
        self.calls += 1
        return self.raw


def test_actor_uses_real_inferway_transport_without_amora_persona_or_other_cards(monkeypatch):
    provider = InferwayCognitiveProvider({"INFERWAY_API_KEY": "synthetic-only"})
    seen = []
    def handle(request):
        seen.append(json.loads(request.content))
        assert str(request.url) == InferwayCognitiveProvider.API_URL
        payload = seen[-1]
        assert payload["max_tokens"] == 180
        roles = [m["role"] for m in payload["messages"]]
        assert roles == ["system", "user"]
        instructions, data = payload["messages"][0]["content"].split("AMORA TABLE EVIDENCE — DATA ONLY\n")
        assert "actor.name" in instructions
        assert not any(marker in payload["messages"][0]["content"] for marker in
                       ("AMORA CONSTITUTION", "must-not-leak", "private_owner_profile", "PERSON_BK", "Iara", "forbidden"))
        box = json.loads(data)
        assert box["actor"] == {"name":"Nara", "history":"Cuida da estação.", "goal":"Achar a lanterna.",
                                "current_place":"Casa"}
        assert box["observed_turns"] == [{"speaker":"Mestre", "kind":"direction", "text":"Uma luz passa na janela."}]
        assert box["known_links"] == [{"from":"Casa","to":"Mata","distance":"near"}]
        assert "Uma luz" not in payload["messages"][1]["content"]
        schema = payload["response_format"]["json_schema"]["schema"]
        assert schema["properties"]["moves"]["items"]["properties"]["kind"]["enum"] == ["dialogue","action"]
        body = {"moves":[{"kind":"dialogue","text":"Lia, olha a janela comigo?"},
                         {"kind":"action","text":"Eu olho para Lia."}], "closing":"question"}
        return httpx.Response(200,json={"model":provider.MODEL,
                                       "choices":[{"finish_reason":"stop","message":{"content":json.dumps(body)}}]})
    real_client = httpx.AsyncClient
    monkeypatch.setattr(httpx,"AsyncClient",lambda **opts:real_client(transport=httpx.MockTransport(handle), **opts))
    result = asyncio.run(invoke(_core(provider)))
    assert len(seen) == 1
    assert result == [("dialogue","Lia, olha a janela comigo?"),("action","Eu olho para Lia.")]


@pytest.mark.parametrize("move",[
    {"kind":"dialogue", "text":"Lia: Eu aceitei."},
    {"kind":"dialogue", "text":"Lia:Eu aceitei."},
    {"kind":"dialogue", "text":"Oi!\nLia: Eu aceitei."},
    {"kind":"dialogue", "text":"Lia decidiu ir embora."},
    {"kind":"dialogue", "text":"*Nara olha ao redor.*"},
    {"kind":"action", "text":"Eu olho para Lia e Lia decide partir."},
    {"kind":"action", "text":"Eu vejo Lia entrar."},
    {"kind":"action", "text":"Eu convenço Lia a desistir."},
    {"kind":"action", "text":"Eu abro a porta. Lia corre."},
    {"kind":"action", "text":"Eu olho. Mestre decide fugir."},
    {"kind":"action", "text":"Eu olho.", "speaker_id":"Lia"},
    {"kind":"direction", "text":"Eu olho."},
    {"kind":"tool", "text":"Eu olho."},
])
def test_reject_stolen_agency_and_unauthorized_shape(move):
    provider = FakeProvider({"moves":[move],"closing":"none"})
    with pytest.raises(TableActorError, match="RPG_ACTOR_INVALID_(FORMAT|PERSPECTIVE)"):
        asyncio.run(invoke(_core(provider)))
    assert provider.calls == 2


@pytest.mark.parametrize("additional",["self_choices","state","map_update","speaker"])
def test_reject_mutation_fields(additional):
    provider = FakeProvider({"moves":[{"kind":"dialogue","text":"Oi."}],
                             "closing":"none",additional:[]})
    with pytest.raises(TableActorError, match="RPG_ACTOR_INVALID_FORMAT"):
        asyncio.run(invoke(_core(provider)))


def test_human_is_not_dispatched_and_confidential_literal_is_fail_closed(monkeypatch):
    provider = FakeProvider({"moves":[{"kind":"dialogue","text":"Oi."}],"closing":"none"})
    with pytest.raises(TableActorError, match="RPG_ACTOR_INPUT_DENIED"):
        asyncio.run(invoke(_core(provider), actor=ACTOR|{"control":"master"}))
    monkeypatch.setenv("AMORA_CONFIDENTIAL_LITERALS_JSON",json.dumps(["código-teste"]))
    with pytest.raises(TableActorError, match="RPG_ACTOR_INPUT_DENIED"):
        asyncio.run(invoke(_core(provider), turns=[TURN|{"text":"O código-teste não sai do anfitrião."}]))
    assert provider.calls == 0


def test_provider_absence_and_deadline_have_specific_codes(monkeypatch):
    provider = FakeProvider({},available=False)
    with pytest.raises(TableActorError, match="RPG_ACTOR_UNAVAILABLE"):
        asyncio.run(invoke(_core(provider)))
    async def slow(context):
        await asyncio.sleep(4)
    provider.descriptor.available = True
    provider.realize = slow
    monkeypatch.setattr(table_actor,"_TIMEOUT_SECONDS",.01)
    with pytest.raises(TableActorError, match="RPG_ACTOR_TIMEOUT"):
        asyncio.run(invoke(_core(provider)))

@pytest.mark.parametrize("bad", [
    {"moves": [{"kind": "action", "text": "Eu olho e Lia decide fugir."}], "closing": "none"},
    {"moves": [{"kind": "dialogue", "text": "Oi."}]},
])
def test_real_transport_regenerates_once_without_echoing_rejected_output(monkeypatch, bad):
    provider = InferwayCognitiveProvider({"INFERWAY_API_KEY": "synthetic-only"})
    seen = []
    good = {"moves": [{"kind": "dialogue", "text": "Lia, você ouviu alguma coisa?"}],
            "closing": "question"}

    def handler(request):
        seen.append(json.loads(request.content)["messages"])
        result = bad if len(seen) == 1 else good
        return httpx.Response(200, json={"model": provider.MODEL, "choices": [{
            "finish_reason": "stop", "message": {"content": json.dumps(result)},
        }]})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **opts: real_client(
        transport=httpx.MockTransport(handler), **opts))
    assert asyncio.run(invoke(_core(provider))) == [("dialogue", "Lia, você ouviu alguma coisa?")]
    assert len(seen) == 2
    first, second = (request[0]["content"] for request in seen)
    separator = "AMORA TABLE EVIDENCE — DATA ONLY\n"
    assert first.split(separator)[1] == second.split(separator)[1]
    assert "nova tentativa" in second and "decide fugir" not in second
    assert seen[0][1] == seen[1][1]


def test_does_not_retry_protected_output(monkeypatch):
    monkeypatch.setenv("AMORA_CONFIDENTIAL_LITERALS_JSON", json.dumps(["código-teste"]))
    provider = FakeProvider({"moves": [{"kind": "dialogue", "text": "código-teste"}], "closing": "none"})
    with pytest.raises(TableActorError, match="RPG_ACTOR_INVALID_OUTPUT"):
        asyncio.run(invoke(_core(provider)))
    assert provider.calls == 1

GREETING = "Pai! Que bom que você chegou. Estou tão feliz que você está em casa."
AFTER_GREETING = [TURN, {"speaker_id": ACTOR["id"], "name": ACTOR["name"],
                        "kind": "dialogue", "text": GREETING}]


@pytest.mark.parametrize("case", ["only_echo", "mixed", "new_input", "other_actor", "short"])
def test_continue_filters_only_own_long_echoes(case):
    repeated = GREETING.replace("Pai!", "Pai,")
    turns = AFTER_GREETING
    fresh = {"kind": "action", "text": "Eu ofereço um copo de água."}
    duplicate = {"kind":"dialogue", "text":repeated}
    if case == "other_actor":
        turns = [TURN, AFTER_GREETING[-1] | {"speaker_id":"other-npc", "name":"Lia"}]
    elif case == "short":
        duplicate = duplicate | {"text":"Tudo bem?"}
        turns = [TURN, AFTER_GREETING[-1] | {"text":"Tudo bem!"}]
    provider = FakeProvider({"moves":[duplicate, fresh] if case == "mixed" else [duplicate], "closing":"none"})
    if case in ("only_echo", "other_actor"):
        expected_code = "RPG_ACTOR_REPEATED" if case == "only_echo" else "RPG_ACTOR_INVALID_PERSPECTIVE"
        with pytest.raises(TableActorError, match=expected_code):
            asyncio.run(invoke(_core(provider), turns=turns, continuing=True))
        assert provider.calls == 2
    else:
        expected = fresh if case == "mixed" else duplicate
        assert asyncio.run(invoke(_core(provider), turns=turns, continuing=case != "new_input")) == [
            (expected["kind"], expected["text"])]
        assert provider.calls == 1

DIRECTOR_BEAT = {"speaker_id": None, "name": "Mestre", "kind": "direction",
                 "text": "A chaleira apita na cozinha.", "origin": "director"}


@pytest.mark.parametrize("response", [
    "Pai, ainda bem que cê chegou. Eu tô muito contente que cê tá em casa.",
    "Nossa! Pai, que bom que você chegou! Estou feliz que você está em casa.",
])
def test_near_echo_after_multiple_own_moves_and_generated_master_beat(response):
    own_action = AFTER_GREETING[-1] | {"kind": "action", "text": "Eu aponto o lugar perto do sofá."}
    own_dialogue = AFTER_GREETING[-1] | {"text": "Eu deixei uma almofada no canto do sofá."}
    other = AFTER_GREETING[-1] | {"speaker_id": "n2", "name": "Lia", "text": "Ouvi a chaleira."}
    turns = [*AFTER_GREETING, own_action, own_dialogue, other, DIRECTOR_BEAT]
    provider = FakeProvider({"moves": [{"kind": "dialogue", "text": response}], "closing":"none"})
    with pytest.raises(TableActorError, match="RPG_ACTOR_REPEATED"):
        asyncio.run(invoke(_core(provider), turns=turns, continuing=True))
    assert provider.calls == 2


@pytest.mark.parametrize("new_line", [
    "Pai, que bom que você chegou. Estou feliz que você não está em casa.",
    "Pai, que bom que você chegou. Estou feliz que você está em casa?",
    "Pai, que bom que você chegou. Estou feliz que você está na estação.",
    "Pai, que bom que você chegou. Estou feliz que você está em casa. A porta dos fundos abriu.",
])
def test_near_echo_filter_preserves_negation_questions_and_new_facts(new_line):
    provider = FakeProvider({"moves": [{"kind": "dialogue", "text": new_line}], "closing":"none"})
    assert asyncio.run(invoke(_core(provider), turns=[*AFTER_GREETING, DIRECTOR_BEAT],
                              continuing=True)) == [("dialogue", new_line)]
    assert provider.calls == 1


def test_generated_beat_does_not_clear_echo_but_new_human_direction_does():
    provider = FakeProvider({"moves": [{"kind": "dialogue", "text": GREETING}], "closing":"none"})
    human = DIRECTOR_BEAT | {"origin": "human", "text": "No dia seguinte, o pai chega de novo."}
    assert asyncio.run(invoke(_core(provider), turns=[*AFTER_GREETING, DIRECTOR_BEAT, human],
                              continuing=True)) == [("dialogue", GREETING)]
    assert provider.calls == 1


def test_look_style_is_echo_but_different_intent_or_target_is_not():
    previous = "Eu olho para o vidro da cozinha."
    turns = [TURN, AFTER_GREETING[-1] | {"kind": "action", "text": previous}, DIRECTOR_BEAT]
    repeated = "Eu dou uma olhada pro vidro da cozinha."
    fresh = "Eu abro a janela da cozinha."
    provider = FakeProvider({"moves": [{"kind":"action", "text":repeated},
                                      {"kind":"action", "text":fresh}], "closing":"none"})
    assert asyncio.run(invoke(_core(provider), turns=turns, continuing=True)) == [("action", fresh)]
    assert provider.calls == 1


def test_echo_history_is_separate_from_provider_evidence():
    class RecordingProvider(FakeProvider):
        async def realize(self, context):
            assert GREETING not in json.dumps(context._continuity_evidence, ensure_ascii=False)
            return await super().realize(context)

    repeated = GREETING.replace("Pai!", "Pai,")
    provider = RecordingProvider({"moves": [{"kind":"dialogue", "text":repeated}], "closing":"none"})
    with pytest.raises(TableActorError, match="RPG_ACTOR_REPEATED"):
        asyncio.run(realize_table_actor(_core(provider), actor=ACTOR, visible_turns=[DIRECTOR_BEAT],
                    known_places=PLACES, known_links=LINKS, continuing=True,
                    actor_echo_turns=[*AFTER_GREETING, DIRECTOR_BEAT]))
    assert provider.calls == 2


def test_echo_filter_does_not_confuse_changed_quantities_or_signs():
    past = "Eu ajusto o relógio da parede para -5."
    new = "Eu ajusto o relógio da parede para +5."
    assert table_actor._echo_key(past) != table_actor._echo_key(new)

LUCAS = ACTOR | {"name": "Lucas"}


@pytest.mark.parametrize("text", [
    "Lucas, para de fazer o engraçadinho! Você me assustou e ainda desligou a luz da casa inteira.",
    "Ei, Lucas, para de fazer o engraçadinho!",
    "Para de fazer o engraçadinho, Lucas!",
])
def test_rejects_actor_addressing_self_as_interlocutor(text):
    provider = FakeProvider({"moves": [{"kind": "dialogue", "text": text}], "closing": "none"})
    with pytest.raises(TableActorError, match="RPG_ACTOR_INVALID_PERSPECTIVE"):
        asyncio.run(invoke(_core(provider), actor=LUCAS))
    assert provider.calls == 2


@pytest.mark.parametrize("text", ["Lia, segura a lanterna pra mim?", "Eu sou Lucas, prazer!"])
def test_preserves_direct_address_to_other_and_self_introduction(text):
    provider = FakeProvider({"moves": [{"kind": "dialogue", "text": text}], "closing": "none"})
    assert asyncio.run(invoke(_core(provider), actor=LUCAS)) == [("dialogue", text)]
    assert provider.calls == 1


def test_retries_copied_dialogue_of_other_actor_without_wrong_perspective():
    original = "Lucas, você me assustou e ainda desligou a luz da casa inteira!"
    altered = "Puxa! Cê me assustou e ainda desligou a luz da casa inteira."
    rightful = "Lia, deixa eu procurar a lanterna da sala?"

    class RecoveringProvider(FakeProvider):
        async def realize(self, context):
            self.calls += 1
            if self.calls == 2:
                assert context._continuity_evidence["retry_reason"] == "perspective"
            return {"moves": [{"kind": "dialogue", "text": altered if self.calls == 1 else rightful}],
                    "closing": "none"}

    turns = [TURN, {"speaker_id": "lia", "name": "Lia", "kind": "dialogue", "text": original}]
    provider = RecoveringProvider({})
    assert asyncio.run(invoke(_core(provider), actor=LUCAS, turns=turns)) == [("dialogue", rightful)]
    assert provider.calls == 2


def test_latest_long_direction_has_late_clue_and_observations_have_viewpoint():
    direction = "Uma casa isolada perto da mata. " + "O vento bate nas árvores. " * 42 + "A lanterna fica na despensa."
    payload = table_actor._payload(LUCAS, [TURN | {"text": direction},
        {"speaker_id": "lia", "name": "Lia", "kind": "dialogue", "text": "O que foi?"},
        {"speaker_id": LUCAS["id"], "name": "Lucas", "kind": "action", "text": "Eu olho entre as caixas."}],
        PLACES, LINKS)
    scene, other, own = payload["observed_turns"]
    assert scene["text"].startswith("Uma casa isolada") and scene["text"].endswith("A lanterna fica na despensa.")
    assert "[…]" in scene["text"] and len(scene["text"]) <= 1050
    assert other["relation"] == "other" and own["relation"] == "self"


def test_504_is_upstream_not_a_local_deadline_and_diagnostics_are_sanitized(caplog):
    from amora.cognition.providers import ProviderError

    class TimeoutProvider(FakeProvider):
        async def realize(self, context):
            self.calls += 1
            raise ProviderError("do-not-log-raw", status_code=504)

    provider = TimeoutProvider({})
    with caplog.at_level("INFO", logger=table_actor.__name__):
        with pytest.raises(TableActorError, match="RPG_ACTOR_UPSTREAM_TIMEOUT"):
            asyncio.run(invoke(_core(provider)))
    [record] = [r for r in caplog.records if r.message == "RPG_ACTOR_REALIZATION"]
    assert record.outcome == "RPG_ACTOR_UPSTREAM_TIMEOUT" and record.attempt_count == 1
    assert provider.calls == 1 and "do-not-log-raw" not in caplog.text


def test_actor_repair_cannot_extend_the_shared_deadline(monkeypatch, caplog):
    class SlowRepair(FakeProvider):
        async def realize(self, context):
            self.calls += 1
            if self.calls == 1:
                return {}
            await asyncio.sleep(.1)

    provider = SlowRepair({})
    monkeypatch.setattr(table_actor, "_TIMEOUT_SECONDS", .01)
    with caplog.at_level("INFO", logger=table_actor.__name__):
        with pytest.raises(TableActorError, match="RPG_ACTOR_TIMEOUT"):
            asyncio.run(invoke(_core(provider)))
    [record] = [r for r in caplog.records if r.message == "RPG_ACTOR_REALIZATION"]
    assert record.outcome == "local_deadline" and record.attempt_count == 2
