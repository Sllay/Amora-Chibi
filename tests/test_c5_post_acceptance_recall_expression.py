"""Directed synthetic regression for the real-DM recall/expression defects."""
from datetime import timedelta
import socket
from uuid import uuid4
import pytest

from amora.cognition.dialogue import DialogueOrchestrator
from amora.cognition.provider_prompt import ProviderPrompt
from amora.cognition.realization import realization_instruction
from amora.cognition.models import ContextMemory
from amora.memory.recall_intent import parse_recall_intent
from amora.memory.project_catalog import explicitly_named_projects, owner_project_names
from amora.events import PrivacyScope
from amora.messaging import ChannelType
from test_c2_dialogue_delivery import _context
from test_persistent_owner_recall import _memory, _dm
from test_platform_messaging_step2 import _bind_bk, _message
from test_reply_jobs_candidate import lab, _record, _request


@pytest.mark.parametrize("text", [
    "Você lembra dos nomes dos projetos antigos?",
    "Quais eram os nomes dos meus projetos antigos?",
    "Lembra dos nossos projetos anteriores?",
    "Quais são os projetos que eu te falei?",
])
def test_project_catalog_is_a_narrow_distinct_intent(text):
    i = parse_recall_intent(text)
    assert i and i.project_catalog and not i.generic


@pytest.mark.parametrize("text", [
    "Você lembra do meu projeto Boreal?",
    "O que você lembra de mim?",
    "Meu projeto Boreal usa um mapa.",
    "Não quero que você lembre dos nomes dos projetos.",
])
def test_other_intents_not_catalog(text):
    i = parse_recall_intent(text)
    assert i is None or not i.project_catalog


@pytest.mark.parametrize("text,names", [
    ("Meu projeto Boreal tem um mapa.", ("Boreal",)),
    ("O projeto chamado orion tem um mapa.", ("orion",)),
    ('O projeto chamado "Vento Azul" tem uma cidade.', ("Vento Azul",)),
    ("Projeto Boreal. Projeto Vento Azul.", ("Boreal", "Vento Azul")),
    ("O projeto atual tem três fases.", ()),
    ("Talvez o projeto Fantasia seja legal.", ()),
    ("Ele disse que o projeto Abacate não existe.", ()),
    ("Você lembra do projeto Fantasma?", ()),
])
def test_literal_project_name_not_invented(text, names):
    assert explicitly_named_projects(text) == names


@pytest.mark.asyncio
async def test_owner_catalog_searches_filtered_old_sources_without_private_leak_or_provider(lab, monkeypatch):
    core, clock, _ = lab
    _bind_bk(core)
    def no_network(*args, **kwargs):
        pytest.fail("external call in local recall")
    monkeypatch.setattr(core.cognition, "respond", no_network)
    # Old genuine source, before hundreds of unrelated turns.
    first = _request(marked=False, native="old-project-source-001")
    first.text = "Meu projeto Boreal será um jogo."
    _record(core, first)
    for i in range(520):
        clock.advance(timedelta(seconds=1))
        req = _request(marked=False, native=f"irrelevant-{i:016d}")
        req.text = "Hoje está chovendo."
        _record(core, req)
    clock.advance(timedelta(seconds=1))
    for idx, text, test, speaker, privacy in [
        (1, "Projeto Vento Azul tem uma cidade.", False, "PERSON_BK", PrivacyScope.PERSONAL),
        (2, "Projeto Sigiloso existe.", True, "PERSON_BK", PrivacyScope.PERSONAL),
        (3, "Projeto GrupoAlheio existe.", False, "ENTITY_CHATGPT", PrivacyScope.PERSONAL),
        (4, "Projeto Credencial existe.", False, "PERSON_BK", PrivacyScope.SECRET),
        (5, "Você lembra do projeto Inventado?", False, "PERSON_BK", PrivacyScope.PERSONAL),
    ]:
        req = _request(marked=False, native=f"catalog-source-{idx:05d}", test=test)
        req.text, req.speaker_id, req.privacy_scope = text, speaker, privacy
        _record(core, req)
    revoked = _request(marked=False, native="revoked-project-00001")
    revoked.text = "Meu projeto Revogado tinha um mapa."
    _record(core, revoked)
    core.messaging.reflections.invalidate_source(
        revoked.session_id, revoked.metadata["native_message_id_hash"], through_revision=1)
    owner_record = _memory(core, 'Meu projeto chamado "Fornalha" é um protótipo.')
    _memory(core, "Meu projeto Intruso é um protótipo.", owner="ENTITY_CHATGPT")
    names, _ = owner_project_names(core.memory.store, core.cognition.store, "PERSON_BK")
    assert set(names) == {"Boreal", "Vento Azul", "Fornalha"}
    assert owner_project_names(core.memory.store, core.cognition.store, "ENTITY_CHATGPT") == ((), False)
    assert core.memory.get(owner_record.id).access_count == 0
    assert core.cognition.store.owner_topic_source_rows(
        "PERSON_BK", remote=True, session=first.session_id, before=clock.now(),
        project_only=True,
    ) == []
    event = _dm(core, "catalog-query", "Você lembra dos nomes dos projetos antigos?")
    result = await core.messaging.receive(event)
    msg = result.outbound[0]
    assert msg.metadata["provider"] == "local_control"
    assert msg.metadata["cognitive_reason_codes"] == ["MEMORY_RECALL_PROJECT_NAMES_FOUND"]
    assert msg.metadata["memory_recall_search_complete"] is False
    assert msg.metadata["memory_recall_project_count"] == 3
    assert all(name in msg.text for name in ("Boreal", "Vento Azul", "Fornalha"))
    assert all(name not in msg.text for name in ("Sigiloso", "GrupoAlheio", "Credencial", "Inventado", "Intruso", "Revogado"))
    assert "nomes dos projetos antigos" not in msg.text and "busca limitada" not in msg.text
    # Same request in a shared context never scans or publishes private project names.
    group = _message(core, message_id="catalog-group", actor_id="111111111111111111",
                     channel_type=ChannelType.GROUP, mention=True,
                     text="Amora, lembra dos nomes dos projetos antigos?")
    response = (await core.messaging.receive(group)).outbound[0]
    assert response.metadata["cognitive_reason_codes"] == ["MEMORY_RECALL_SHARED_SCOPE_RESTRICTED"]
    assert "Boreal" not in response.text and "Fornalha" not in response.text


@pytest.mark.parametrize("profile", ["core-v1", "amora-v3"])
def test_familial_care_projection_preserves_literal_evidence_and_profile(profile):
    from amora.cognition.expressive_profile import profile_text
    # Entirely fictional, no actual conversation is imported.
    source = "Na chuva, uma filha recebeu um abraço tranquilizador do pai e descansou."
    context = _context("Lembra daquela noite de chuva?", drives={"curiosity": .6}).model_copy(
        update={"expression_profile": profile,
                "memories": [ContextMemory(id=str(uuid4()), kind="episodic", content=source,
                                            score=.9, confidence=.9, privacy_scope="PERSONAL")]})
    plan = DialogueOrchestrator().plan(context)
    assert plan.father_present and "warm" in plan.tone_tags
    assert "flirty" not in plan.tone_tags and "longing" not in plan.tone_tags
    assert plan.heat <= 2
    ctx = context.model_copy(update={"dialogue_plan": plan.model_dump(mode="json")})
    task = realization_instruction(ctx)
    assert "Fidelidade factual na expressão" in task
    assert "Não transforme carinho familiar" in task
    assert "relação atual diferente não reescreve" in task
    prompt = ProviderPrompt.from_context(ctx, task=task).chat_messages()[0]["content"]
    assert profile_text(profile) in prompt
    assert source in prompt
    assert ctx.memories[0].content == source



def test_new_friendship_does_not_reinterpret_historical_family_care():
    historical_fact = "No passado eram pai e filha; ele a acolheu durante uma tempestade."
    context = _context("Lembra daquela tempestade?").model_copy(update={
        "relationships": [{"source": "PERSON_BK", "target": "ENTITY_AMORA",
                           "relation_type": "friend_of", "confidence": 1.0}],
        "memories": [ContextMemory(id=str(uuid4()), kind="episodic", content=historical_fact,
                                    score=.9, confidence=.9, privacy_scope="PERSONAL")],
    })
    plan = DialogueOrchestrator().plan(context)
    assert not plan.father_present
    assert "flirty" not in plan.tone_tags
    context = context.model_copy(update={"dialogue_plan": plan.model_dump(mode="json")})
    assert "relação atual diferente não reescreve" in realization_instruction(context)
    assert context.memories[0].content == historical_fact


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["before_claim", "after_claim", "never"])
async def test_project_recall_revalidates_exact_history_revision(lab, monkeypatch, when):
    from amora.messaging import MessagingPlatform, OutboundStatus
    core, _, _ = lab
    _bind_bk(core)
    monkeypatch.setattr(core.cognition, "respond", lambda *a, **k: pytest.fail("local recall only"))
    src = _request(marked=False, native="history-revocation", allowed=False)
    src.text = "Meu projeto Boreal será um jogo."
    _record(core, src)
    output = (await core.messaging.receive(_dm(core, "history-recall", "Você lembra dos nomes dos projetos antigos?"))).outbound[0]
    assert "Boreal" in output.text
    assert len(output.metadata["project_recall_sources"]) == 1
    assert output.metadata["project_recall_sources"][0]["source"]["revision"] == 1
    assert src.text not in str(output.metadata["project_recall_sources"])
    def revoke():
        core.messaging.reflections.invalidate_source(
            src.session_id, src.metadata["native_message_id_hash"], through_revision=1)
    if when == "before_claim":
        revoke()
    claims = core.messaging_store.claim_outbound(platform=MessagingPlatform.DISCORD, account_scope="primary")
    if when == "before_claim":
        assert output.id not in [item.id for item in claims]
    else:
        assert output.id in [item.id for item in claims]
        if when == "after_claim":
            revoke()
        assert core.messaging_store.outbound_memory_send_allowed(output.id) is (when == "never")
    if when != "never":
        assert core.messaging_store.get_outbound(output.id).status == OutboundStatus.CANCELLED
        assert not core.messaging_store.outbound_memory_send_allowed(output.id)
        assert "Boreal" not in owner_project_names(core.memory.store, core.cognition.store, "PERSON_BK")[0]
        # The old evidence is retained, but only a later, independent revision can be recalled.
        old = core.cognition.store.get_message_by_dedupe(f"cognitive-input:{src.turn_id}")
        assert old.raw_text == src.text
        new = _request(marked=False, native="history-revocation", revision=2, allowed=False)
        new.text = "Meu projeto Aurora será um jogo."
        _record(core, new)
        retry = (await core.messaging.receive(_dm(core, "new-recall", "Você lembra dos nomes dos projetos antigos?"))).outbound[0]
        assert "Aurora" in retry.text and "Boreal" not in retry.text
        assert retry.id in [item.id for item in core.messaging_store.claim_outbound(
            platform=MessagingPlatform.DISCORD, account_scope="primary")]
        assert core.messaging_store.outbound_memory_send_allowed(retry.id)


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["before_claim", "after_claim", "never"])
async def test_project_recall_revalidates_direct_local_memory(lab, when):
    from amora.messaging import MessagingPlatform, OutboundStatus
    core, _, _ = lab
    _bind_bk(core)
    record = _memory(core, "Meu projeto Fornalha é um jogo.", remote=False)
    out = (await core.messaging.receive(_dm(core, "memory-recall", "Quais eram os nomes dos meus projetos antigos?"))).outbound[0]
    assert "Fornalha" in out.text
    assert out.metadata["project_recall_sources"][0]["memory"]["id"] == str(record.id)
    if when == "before_claim":
        assert core.memory.archive(record.id)
    claims = core.messaging_store.claim_outbound(platform=MessagingPlatform.DISCORD, account_scope="primary")
    if when == "before_claim":
        assert out.id not in [item.id for item in claims]
    else:
        assert out.id in [item.id for item in claims]
        if when == "after_claim":
            assert core.memory.archive(record.id)
        assert core.messaging_store.outbound_memory_send_allowed(out.id) is (when == "never")
    if when != "never":
        assert core.messaging_store.get_outbound(out.id).status == OutboundStatus.CANCELLED
    assert core.memory.get(record.id).content == record.content


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", ["missing_refs", "wrong_owner", "wrong_revision", "wrong_text", "missing_label"])
async def test_project_recall_delivery_fails_closed_on_bad_evidence(lab, mutation):
    core, _, _ = lab
    _bind_bk(core)
    src = _request(marked=False, native="malformed-reference")
    src.text = "Meu projeto Boreal será um jogo."
    _record(core, src)
    out = (await core.messaging.receive(_dm(core, "bad-ref-recall", "Você lembra dos nomes dos projetos antigos?"))).outbound[0]
    if mutation == "missing_refs":
        out.metadata.pop("project_recall_sources")
    elif mutation == "wrong_owner":
        out.target_entity_id = "ENTITY_CHATGPT"
    elif mutation == "wrong_revision":
        out.metadata["project_recall_sources"][0]["source"]["revision"] += 1
    elif mutation == "wrong_text":
        out.text += " Projeto Inventado."
    elif mutation == "missing_label":
        out.metadata["project_recall_sources"][0].pop("label_sha256")
    assert not core.messaging_store._selected_memories_deliverable(out, core.clock.now())


@pytest.mark.asyncio
async def test_project_recall_memory_with_link_revalidates_both_evidences(lab):
    from amora.messaging import MessagingPlatform
    from amora.memory import MemoryCandidate, MemoryKind, MemoryProvenance, ProvenanceKind
    core, _, _ = lab
    _bind_bk(core)
    # Deliberately bypass the filtered history path to exercise the memory-link
    # fallback with its independent memory/archive and source-revision checks.
    src = _request(marked=False, native="linked-project-source", allowed=False)
    src.text = "Meu projeto Boreal será um jogo."
    _record(core, src)
    record = core.memory.remember(MemoryCandidate(
        kind=MemoryKind.EPISODIC, content=src.text,
        provenance=MemoryProvenance(kind=ProvenanceKind.USER_ASSERTION, source="test", actor_id="PERSON_BK"),
        owner_entity_id="PERSON_BK", remote_processing_allowed=False,
        metadata={"turn_id": str(src.turn_id)}, entity_refs={"PERSON_BK":1.0},
        importance=1, novelty=1, future_consequence=1,
    )).memory
    assert record
    original = core.cognition.store.owner_topic_source_rows
    core.cognition.store.owner_topic_source_rows = lambda *a, **k: []
    try:
        out = (await core.messaging.receive(_dm(core, "linked-recall", "Você lembra dos nomes dos projetos antigos?"))).outbound[0]
    finally:
        core.cognition.store.owner_topic_source_rows = original
    evidence = out.metadata["project_recall_sources"][0]
    assert evidence["memory"]["id"] == str(record.id)
    assert evidence["source"]["turn_id"] == str(src.turn_id)
    assert out.id in [item.id for item in core.messaging_store.claim_outbound(
        platform=MessagingPlatform.DISCORD, account_scope="primary")]
    assert core.messaging_store.outbound_memory_send_allowed(out.id)
    core.messaging.reflections.invalidate_source(src.session_id, src.metadata["native_message_id_hash"], through_revision=1)
    assert not core.messaging_store.outbound_memory_send_allowed(out.id)
