"""Regressions for pt-BR deictic roles across ACIR and provider boundaries."""
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from amora.cognition.models import CognitiveContext
from amora.cognition.prompt_frame import provider_constitution, turn_frame
from amora.identity import build_initial_registry
from amora.language import ACIRCompiler, PerspectiveFrame, PerspectiveResolver, PerspectiveStack
from amora.language.attribution import analyze_addressing, personal_choice_requested, normalized


def references(text, speaker="PERSON_BK", addressee="ENTITY_AMORA"):
    resolver = PerspectiveResolver(build_initial_registry())
    frame = PerspectiveStack(PerspectiveFrame(speaker_id=speaker, addressee_id=addressee))
    acir = ACIRCompiler(resolver).compile_utterance(text, frame)
    return [
        (normalized(text[entry["start"]:entry["end"]]), entry)
        for entry in acir.proposition.roles.get("references", [])
    ]


def reference(text, phrase, **kwargs):
    hits = [ref for value, ref in references(text, **kwargs) if value == normalized(phrase)]
    assert hits, (text, phrase, references(text, **kwargs))
    return hits[0]


@pytest.mark.parametrize("form", [
    "você", "voce", "VC", "vc", "tu", "cê", "ce", "ocê", "oce", "te", "ti", "contigo",
])
def test_colloquial_addressee_is_not_speaker(form):
    ref = reference(f"{form} chegou", form)
    assert (ref["status"], ref["entity_ids"]) == ("resolved", ["ENTITY_AMORA"])
    assert (ref["speaker_id"], ref["addressee_id"]) == ("PERSON_BK", "ENTITY_AMORA")


@pytest.mark.parametrize("form", ["eu", "me", "mim", "comigo"])
def test_first_person_remains_input_speaker(form):
    assert reference(f"{form} cheguei", form)["entity_ids"] == ["PERSON_BK"]


@pytest.mark.parametrize("text,phrase,owner", [
    ("A sua mae mim amar", "sua mae", "ENTITY_CHATGPT"),
    ("Sua mãe me ama", "Sua mãe", "ENTITY_CHATGPT"),
    ("A tua mãe me ama", "tua mãe", "ENTITY_CHATGPT"),
    ("Minha mãe falou", "Minha mãe", None),
    ("Sua mochila caiu", "Sua", "ENTITY_AMORA"),
    ("Minha mochila caiu", "Minha", "PERSON_BK"),
    ("Teus desenhos ficaram lindos", "Teus", "ENTITY_AMORA"),
    ("Meu desenho ficou lindo", "Meu", "PERSON_BK"),
    ("Sua mãe te ama", "te", "ENTITY_AMORA"),
])
def test_kinship_and_possessive_ownership(text, phrase, owner):
    item = reference(text, phrase)
    assert item["entity_ids"] == ([owner] if owner else [])


def test_i_you_reverse_only_when_speaker_reverses():
    text = "Eu te amo, tu me entende?"
    incoming = references(text)
    outgoing = references(text, speaker="ENTITY_AMORA", addressee="PERSON_BK")
    assert [(word, ref["entity_ids"]) for word, ref in incoming] == [
        ("eu", ["PERSON_BK"]), ("te", ["ENTITY_AMORA"]),
        ("tu", ["ENTITY_AMORA"]), ("me", ["PERSON_BK"]),
    ]
    assert [(word, ref["entity_ids"]) for word, ref in outgoing] == [
        ("eu", ["ENTITY_AMORA"]), ("te", ["PERSON_BK"]),
        ("tu", ["PERSON_BK"]), ("me", ["ENTITY_AMORA"]),
    ]


@pytest.mark.parametrize("form", ["vocês", "voces", "vcs", "cês", "ces"])
def test_plural_address_does_not_invent_one_person(form):
    ref = reference(f"{form} chegaram", form)
    assert ref["status"] == "unresolved"
    assert ref["entity_ids"] == []
    assert "SECOND_PERSON_PLURAL_GROUP_UNKNOWN" in ref["reason_codes"]


def test_conditional_se_is_not_colloquial_ce():
    refs = references("Se vc quiser, eu te ajudo")
    assert [(word, ref["entity_ids"]) for word, ref in refs] == [
        ("vc", ["ENTITY_AMORA"]), ("eu", ["PERSON_BK"]), ("te", ["ENTITY_AMORA"]),
    ]
    reflexive = reference("Você se machucou", "se")
    assert reflexive["status"] == "resolved"
    assert reflexive["entity_ids"] == ["ENTITY_AMORA"]
    third = reference("Ela se machucou", "se")
    assert third["status"] == "ambiguous" and not third["entity_ids"]


def test_third_person_sua_possession_is_ambiguous():
    item = reference("Ela perdeu sua carteira", "sua")
    assert item["status"] == "ambiguous" and not item["entity_ids"]


@pytest.mark.parametrize("phrase", [
    "Vc me perguntou se eu gosto disso?",
    "Tu falou comigo ontem.",
    "Cê fala sério?",
    "Você disse que me viu.",
    "Eu te falei ontem.",
])
def test_reporting_verbs_in_direct_speech_do_not_reassign_speaker(phrase):
    routed = analyze_addressing(phrase, "PERSON_BK", "ENTITY_AMORA")
    assert routed.reported is False
    assert routed.addressed_text == phrase
    first = references(phrase)[0][1]
    assert (first["speaker_id"], first["addressee_id"]) == ("PERSON_BK", "ENTITY_AMORA")


def test_named_reported_speech_does_not_inherit_outer_addressee():
    item = reference('Rui disse: "eu te amo"', "te")
    assert item["status"] == "unresolved"
    assert item["entity_ids"] == []
    assert item["addressee_id"] is None


def test_social_choice_recognizes_colloquial_pronouns():
    for text in ("Vc prefere qual?", "Cê acha que sim?", "Tu acha melhor?", "Oce prefere isso?"):
        assert personal_choice_requested(text)


def test_provider_declares_input_and_output_deictic_roles():
    context = CognitiveContext(
        turn_id=uuid4(), created_at=datetime.now(UTC),
        speaker_id="PERSON_BK", target_id="ENTITY_AMORA",
        user_text="sua mãe me ama",
    )
    frame = turn_frame(context)["current_turn"]["deictic_perspective"]
    assert frame["input_first_person"] == "PERSON_BK"
    assert frame["input_second_person"] == "ENTITY_AMORA"
    assert frame["response_first_person"] == "ENTITY_AMORA"
    assert frame["response_second_person"] == "PERSON_BK"
    assert "do not transfer possessive ownership unchanged" in (
        provider_constitution()["input_boundaries"]["deixis_rule"]
    )


def test_reflexive_with_single_adverb_and_indirect_conditional():
    assert reference("Tu não se machucou", "se")["entity_ids"] == ["ENTITY_AMORA"]
    assert reference("Vc já se viu", "se")["entity_ids"] == ["ENTITY_AMORA"]
    assert "se" not in [word for word, _ in references("Você perguntou se eu gosto disso")]


def test_actual_core_and_groq_trusted_frame_preserve_incoming_roles(tmp_path, monkeypatch):
    from amora.app import AmoraCore
    from amora.cognition import CognitiveRequest
    from amora.cognition.providers_identity import GroqCognitiveProvider
    from amora.events import PrivacyScope

    monkeypatch.setenv("AMORA_HOME", str(tmp_path / "amora"))
    monkeypatch.setenv("AMORA_SOCIAL_PRIMARY", "groq")
    core = AmoraCore.bootstrap()
    try:
        request = CognitiveRequest(
            text="Tu e tua mãe me entendem, cê viu?",
            speaker_id="PERSON_BK",
            target_id="ENTITY_AMORA",
            privacy_scope=PrivacyScope.PERSONAL,
            remote_processing_allowed=True,
            metadata={"test_mode": True},
        )
        context = core.cognition.compiler.compile(request)
        assert context.acir["speaker"] == "PERSON_BK"
        assert context.acir["addressee"] == "ENTITY_AMORA"
        roles = context.acir["proposition"]["roles"]["references"]
        spans = [request.text[ref["start"]:ref["end"]] for ref in roles]
        assert "Tu" in spans and "tua mãe" in spans and "me" in spans and "cê" in spans
        assert any(ref["entity_ids"] == ["ENTITY_CHATGPT"] for ref in roles)
        assert context.dialogue_plan["input_acir"] == context.acir

        provider = GroqCognitiveProvider(core.secrets)
        instructions = provider._realization_prompt(context).system_text
        assert '"response_first_person":"ENTITY_AMORA"' in instructions
        assert '"response_second_person":"PERSON_BK"' in instructions
        assert '"input_first_person":"PERSON_BK"' in instructions
    finally:
        core.close()


def test_aliases_cannot_overwrite_grammatical_eu_vc_or_family_scope():
    from amora.identity import Entity, EntityType
    from amora.language.text_references import extract_references

    registry = build_initial_registry()
    registry.add_entity(Entity(
        id="PERSON_ALIAS", canonical_name="Alias Testing",
        aliases={"eu", "vc", "mãe", "sua mãe"},
        entity_type=EntityType.PERSON,
    ))
    resolver = PerspectiveResolver(registry)
    perspective = PerspectiveStack(
        PerspectiveFrame(speaker_id="PERSON_BK", addressee_id="ENTITY_AMORA")
    )
    assert resolver.resolve("eu", perspective).entity_id == "PERSON_BK"
    assert resolver.resolve("vc", perspective).entity_id == "ENTITY_AMORA"
    assert resolver.resolve("sua mãe", perspective).entity_id == "ENTITY_CHATGPT"
    assert resolver.resolve("mãe", perspective).entity_ids == []

    text = "eu falei com vc e sua mãe"
    spans = extract_references(text, perspective, resolver)
    identities = {normalized(text[r["start"]:r["end"]]): r["entity_ids"] for r in spans}
    assert identities["eu"] == ["PERSON_BK"]
    assert identities["vc"] == ["ENTITY_AMORA"]
    assert identities["sua mae"] == ["ENTITY_CHATGPT"]
    assert identities.get("mae", []) != ["PERSON_ALIAS"]


QUOTED_SCENE = (
    'A Lia me disse: “Eu avisei o Rafa que você perdeu minha chave.” '
    'Aí o Rafa me falou: “Eu só devolvi a chave dela.” '
    'De quem era a chave, quem a Lia disse que perdeu e quem disse que devolveu?'
)


def test_quoted_you_is_narrator_even_if_the_quote_names_another_person():
    refs = references(QUOTED_SCENE)
    you = next(ref for word, ref in refs if word == "voce")
    assert (you["status"], you["entity_ids"], you["addressee_id"]) == (
        "resolved", ["PERSON_BK"], "PERSON_BK",
    )
    assert you["speaker_id"] is None  # no fictitious canonical Lia
    start, end = you["quoted_frame"]["speaker_name_span"]
    assert QUOTED_SCENE[start:end] == "Lia"
    start, end = you["quoted_frame"]["speech_span"]
    assert QUOTED_SCENE[start:end] == "Eu avisei o Rafa que você perdeu minha chave."
    assert all(ref["entity_ids"] == ["PERSON_BK"] for word, ref in refs if word == "me")
    quoted_eus = [ref for word, ref in refs if word == "eu"]
    assert [QUOTED_SCENE[slice(*ref["quoted_frame"]["speaker_name_span"])]
            for ref in quoted_eus] == ["Lia", "Rafa"]
    assert all(ref["status"] == "unresolved" and not ref["entity_ids"] for ref in quoted_eus)
    assert reference(QUOTED_SCENE, "dela")["status"] == "ambiguous"


@pytest.mark.parametrize("prefix,expected", [
    ("A Lia disse", None),
    ("A Lia falou pra mim", "PERSON_BK"),
    ("A Lia me falou na frente do Rafa", "PERSON_BK"),
])
def test_quoted_recipient_requires_evidence_in_reporting_clause(prefix, expected):
    you = reference(f'{prefix}: "você perdeu a chave"', "você")
    assert you["addressee_id"] == expected
    assert you["entity_ids"] == ([expected] if expected else [])


def test_provider_prompt_receives_quote_evidence_not_literal_in_instructions(tmp_path, monkeypatch):
    from amora.app import AmoraCore
    from amora.cognition import CognitiveRequest
    from amora.cognition.provider_prompt import ProviderPrompt
    from amora.events import PrivacyScope

    monkeypatch.setenv("AMORA_HOME", str(tmp_path / "amora"))
    core = AmoraCore.bootstrap()
    try:
        context = core.cognition.compiler.compile(CognitiveRequest(
            text=QUOTED_SCENE, speaker_id="PERSON_BK", target_id="ENTITY_AMORA",
            privacy_scope=PrivacyScope.PERSONAL, remote_processing_allowed=True,
            metadata={"test_mode": True},
        ))
        prompt = ProviderPrompt.from_context(context, compact_acir=True)
        from json import JSONDecoder, loads
        projected, _ = JSONDecoder().raw_decode(prompt.context.split(
            "AMORA TURN FRAME — TRUSTED CORE DATA\n", 1,
        )[1])
        roles = projected["current_turn"]["acir"]["proposition"]["roles"]
        assert roles["assertion_truth"] == "unverified_user_claim"
        you = next(ref for ref in roles["references"] if QUOTED_SCENE[ref["start"]:ref["end"]] == "você")
        assert you["quoted_frame"]["speaker_name_span"] == [2, 5]
        assert you["entity_ids"] == ["PERSON_BK"]
        assert QUOTED_SCENE not in prompt.system_text
        assert loads(prompt.dialogue[-1].content.split("\n", 1)[1])["literal_text"] == QUOTED_SCENE
    finally:
        core.close()
