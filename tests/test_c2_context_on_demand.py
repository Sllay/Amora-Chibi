"""C2: ordinary Discord DMs project evidence only when the turn needs it."""
from amora.app import AmoraCore
from amora.cognition import CognitiveRequest
from amora.events import PrivacyScope
from amora.memory import MemoryCandidate, MemoryKind, MemoryProvenance, ProvenanceKind
from amora.time import SimulatedClock
from test_platform_messaging_step2 import _bind_bk
import pytest


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("AMORA_HOME", str(tmp_path / ".amora"))
    core = AmoraCore.bootstrap(clock=SimulatedClock())
    _bind_bk(core)
    ids = {}
    for name, content, remote in (
        ("relevant", "A maquete do farol tem cinco janelas verdes.", True),
        ("irrelevant", "O pomar histórico rende quarenta laranjas.", True),
        ("private", "A maquete do farol é confidencial e tem mapas reservados.", False),
    ):
        result = core.memory.remember(MemoryCandidate(
            kind=MemoryKind.EPISODIC, content=content, summary=content,
            provenance=MemoryProvenance(kind=ProvenanceKind.USER_ASSERTION,
                                        source="c2-fixture", actor_id="PERSON_BK", confidence=1),
            owner_entity_id="PERSON_BK", privacy_scope=PrivacyScope.PERSONAL,
            remote_processing_allowed=remote, importance=1, novelty=1,
            goal_relevance=1, future_consequence=1,
        ))
        assert result.memory is not None
        ids[name] = str(result.memory.id)
    request = CognitiveRequest(
        text="Oi", speaker_id="PERSON_BK", target_id="ENTITY_AMORA",
        session_id="c2-synthetic-dm", privacy_scope=PrivacyScope.PERSONAL,
        remote_processing_allowed=True,
        metadata={"surface": "platform_messaging", "platform": "discord", "channel_type": "dm"},
    )
    try:
        yield core.cognition.compiler, request, ids
    finally:
        core.close()


@pytest.mark.parametrize("text", ["Oi, Amora!", "Amora, tudo bem?", "Quero uma piada sobre pinguins."])
def test_independent_turn_has_no_unrelated_evidence(setup, text):
    compiler, request, _ = setup
    result = compiler.compile(request.model_copy(update={"text": text}))
    assert result.user_text == text
    assert result.memories == []


def test_named_topic_preserves_eligible_reference_and_excludes_unrelated_source(setup):
    compiler, request, ids = setup
    result = compiler.compile(request.model_copy(update={"text": "E a maquete do farol?"}))
    assert [memory.id for memory in result.memories] == [ids["relevant"]]


def test_addressed_greeting_uses_short_history_without_rewriting_sources():
    from amora.memory.context_selection import select_recent

    recent = [{"turn_id": str(i), "speaker_id": "PERSON_BK", "text": f"Turno {i}"} for i in range(14)]
    selected, older = select_recent(recent, "Oi, Amora!", on_demand=True)
    assert selected == recent[-4:]
    assert older == 0
