"""Post-queue revocation regressions across the deterministic recall paths."""
from datetime import timedelta
import pytest

from amora.events import PrivacyScope
from amora.memory import MemoryCandidate, MemoryKind, MemoryProvenance, ProvenanceKind
from amora.messaging import ChannelType, MessagingPlatform, OutboundStatus
from test_platform_messaging_step2 import _bind_bk, _message
from test_persistent_owner_recall import _dm, _memory, OWNER
from test_reply_jobs_candidate import lab, _record, _request
from test_memory_v2_timeline_run1 import insert_turn, SOURCE, ANSWER


def _claim(core, out):
    return out.id in {item.id for item in core.messaging_store.claim_outbound(
        platform=MessagingPlatform.DISCORD, account_scope="primary")}


def _assert_cancelled(core, out):
    assert core.messaging_store.get_outbound(out.id).status == OutboundStatus.CANCELLED
    assert not core.messaging_store.outbound_memory_send_allowed(out.id)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["nominal", "generic", "public"])
@pytest.mark.parametrize("when", ["before_claim", "after_claim", "never"])
async def test_explicit_recall_revalidates_local_memory_after_queue(lab, mode, when):
    core, _, _ = lab
    _bind_bk(core)
    record = _memory(core, "Meu projeto Boreal tem cinco mapas.", remote=False,
                     scope=PrivacyScope.PUBLIC if mode == "public" else PrivacyScope.PRIVATE)
    if mode == "public":
        incoming = _message(core, message_id="public-recall", actor_id=OWNER, channel_type=ChannelType.GROUP,
                            mention=True, text="Amora, lembra do projeto Boreal?")
    else:
        incoming = _dm(core, "legacy-recall", "O que você lembra de mim?" if mode == "generic"
                       else "Você lembra do projeto Boreal?")
    out = (await core.messaging.receive(incoming)).outbound[0]
    assert "Boreal" in out.text
    evidence = out.metadata["explicit_recall_evidence"]
    assert evidence["roots"] == [str(record.id)]
    assert evidence["public_only"] is (mode == "public")
    assert "cinco mapas" not in str(evidence)
    if when == "before_claim":
        assert core.memory.archive(record.id)
        assert not _claim(core, out)
    else:
        assert _claim(core, out)
        if when == "after_claim":
            assert core.memory.archive(record.id)
        assert core.messaging_store.outbound_memory_send_allowed(out.id) is (when == "never")
    if when != "never":
        _assert_cancelled(core, out)
    assert core.memory.get(record.id).content == record.content
    assert not core.memory.get(record.id).remote_processing_allowed


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["before_claim", "after_claim", "never"])
async def test_linked_memory_revocation_blocks_even_if_record_is_not_archived(lab, when):
    core, _, _ = lab
    _bind_bk(core)
    src = _request(marked=False, native="explicit-recall-linked", allowed=False)
    src.text = "Meu projeto Boreal tem cinco mapas."
    _record(core, src)
    record = core.memory.remember(MemoryCandidate(
        kind=MemoryKind.EPISODIC, content=src.text,
        provenance=MemoryProvenance(kind=ProvenanceKind.USER_ASSERTION,
                                    source="test", actor_id="PERSON_BK"),
        owner_entity_id="PERSON_BK", remote_processing_allowed=False,
        metadata={"turn_id": str(src.turn_id)}, entity_refs={"PERSON_BK":1.0},
        importance=1, novelty=1, future_consequence=1,
    )).memory
    assert record
    out = (await core.messaging.receive(_dm(core, "linked-memory-recall", "Você lembra do projeto Boreal?"))).outbound[0]
    assert "Boreal" in out.text
    evidence = out.metadata["explicit_recall_evidence"]
    assert evidence["memories"][0]["source"]["turn_id"] == str(src.turn_id)
    def revoke():
        core.messaging.reflections.invalidate_source(src.session_id, src.metadata["native_message_id_hash"], through_revision=1)
        assert core.memory.get(record.id).archived_at is None
    if when == "before_claim":
        revoke()
        assert not _claim(core, out)
    else:
        assert _claim(core, out)
        if when == "after_claim":
            revoke()
        assert core.messaging_store.outbound_memory_send_allowed(out.id) is (when == "never")
    if when != "never":
        _assert_cancelled(core, out)
        again = (await core.messaging.receive(_dm(core, "linked-recall-new", "Lembra do projeto Boreal?"))).outbound[0]
        assert "cinco mapas" not in again.text


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["before_claim", "after_claim", "never"])
@pytest.mark.parametrize("mode", ["episodic", "temporal"])
async def test_historical_recall_revalidates_exact_source_after_queue(lab, mode, when):
    core, _, _ = lab
    _bind_bk(core)
    if mode == "episodic":
        src = _request(marked=False, native="explicit-episode", allowed=False)
        src.text = "Meu projeto Boreal tem cinco mapas."
        _record(core, src)
        turn = src.turn_id
        question = "Você lembra do projeto Boreal?"
        expected = "MEMORY_RECALL_EPISODIC_FOUND"
    else:
        turn = insert_turn(core)
        question = "Lembra do projeto Orquídea que te falei dia 11/11/2026?"
        expected = "TEMPORAL_RECALL_FOUND"
    out = (await core.messaging.receive(_dm(core, "history-recall", question))).outbound[0]
    assert out.metadata["cognitive_reason_codes"] == [expected]
    ref = out.metadata["explicit_recall_evidence"]["history"][0]["source"]
    assert ref["turn_id"] == str(turn)
    if mode == "temporal":
        assert SOURCE in out.text and ANSWER in out.text
        assert "reply" in out.metadata["explicit_recall_evidence"]["history"][0]
    def revoke():
        core.messaging.reflections.invalidate_source(ref["session_id"], ref["native_hash"], through_revision=ref["revision"])
    if when == "before_claim":
        revoke()
        assert not _claim(core, out)
    else:
        assert _claim(core, out)
        if when == "after_claim":
            revoke()
        assert core.messaging_store.outbound_memory_send_allowed(out.id) is (when == "never")
    if when != "never":
        _assert_cancelled(core, out)


@pytest.mark.asyncio
async def test_derived_memory_requires_active_parent(lab):
    core, _, _ = lab
    _bind_bk(core)
    parent = _memory(core, "O meu projeto usa um mapa.", remote=False)
    record = core.memory.remember(MemoryCandidate(
        kind=MemoryKind.EPISODIC, content="Projeto Boreal tem cinco mapas.",
        provenance=MemoryProvenance(kind=ProvenanceKind.DERIVED, source="test",
                                    actor_id="PERSON_BK", derived_from=[parent.id]),
        owner_entity_id="PERSON_BK", remote_processing_allowed=False,
        entity_refs={"PERSON_BK":1.0}, importance=1, novelty=1, future_consequence=1,
    )).memory
    assert record
    out = (await core.messaging.receive(_dm(core, "derived-recall", "Você lembra do projeto Boreal?"))).outbound[0]
    assert out.metadata["explicit_recall_evidence"]["roots"] == [str(record.id)]
    assert {ref["id"] for ref in out.metadata["explicit_recall_evidence"]["memories"]} == {str(record.id), str(parent.id)}
    assert _claim(core, out)
    assert core.messaging_store.outbound_memory_send_allowed(out.id)
    assert core.memory.archive(parent.id)
    assert core.memory.get(record.id).archived_at is None
    assert not core.messaging_store.outbound_memory_send_allowed(out.id)
    _assert_cancelled(core, out)


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", ["missing", "missing_with_reason", "malformed_reason", "wrong_recipient", "wrong_destination", "wrong_text", "changed_scope"])
async def test_legacy_recall_fails_closed_when_authority_or_evidence_changes(lab, mutation):
    core, _, _ = lab
    _bind_bk(core)
    record = _memory(core, "Projeto Boreal tem cinco mapas.", scope=PrivacyScope.PUBLIC, remote=False)
    request = _message(core, message_id="public-catalog", actor_id=OWNER, channel_type=ChannelType.GROUP,
                       mention=True, text="Amora, lembra do projeto Boreal?")
    out = (await core.messaging.receive(request)).outbound[0]
    assert out.metadata["cognitive_reason_codes"] == ["MEMORY_RECALL_PUBLIC_FOUND"]
    if mutation == "missing":
        out.metadata.pop("explicit_recall_evidence")
    elif mutation == "missing_with_reason":
        out.metadata.pop("explicit_recall_evidence")
        out.metadata.pop("cognitive_reason_codes")
    elif mutation == "malformed_reason":
        out.metadata["cognitive_reason_codes"] = [{}]
    elif mutation == "wrong_recipient":
        out.target_entity_id = "ENTITY_CHATGPT"
    elif mutation == "wrong_destination":
        out.conversation_id = "different-channel"
    elif mutation == "wrong_text":
        out.text += " Conteúdo novo."
    elif mutation == "changed_scope":
        assert _claim(core, out)
        assert core.messaging_store.outbound_memory_send_allowed(out.id)
        record.privacy_scope = PrivacyScope.PRIVATE
        core.memory.store.put(record)
        assert not core.messaging_store.outbound_memory_send_allowed(out.id)
        _assert_cancelled(core, out)
    assert not core.messaging_store._selected_memories_deliverable(out, core.clock.now())


@pytest.mark.asyncio
async def test_group_disclosure_rechecks_grant_after_claim(lab):
    from test_owner_memory_disclosure import _group
    core, _, _ = lab
    _bind_bk(core)
    record = _memory(core, SOURCE, remote=False)
    out = (await core.messaging.receive(_group(core, "share-then-revoke"))).outbound[0]
    assert out.metadata["cognitive_reason_codes"] == ["MEMORY_DISCLOSURE_AUTHORIZED"]
    assert _claim(core, out)
    assert core.messaging_store.outbound_memory_send_allowed(out.id)
    assert core.memory.archive(record.id)
    assert not core.messaging_store.outbound_memory_send_allowed(out.id)
    _assert_cancelled(core, out)


@pytest.mark.asyncio
async def test_temporal_recall_rechecks_original_sent_reply_receipt(lab):
    from hashlib import sha256
    core, _, _ = lab
    _bind_bk(core)
    turn = insert_turn(core, status=OutboundStatus.QUEUED)
    claimed = core.messaging_store.claim_outbound(platform=MessagingPlatform.DISCORD, account_scope="primary")
    sent = next(item for item in claimed if item.metadata.get("cognitive_turn_id") == str(turn))
    external_id = "123456789012345678"
    assert core.messaging_store.ack_outbound(sent.id, sent=True, external_message_id=external_id)
    out = (await core.messaging.receive(_dm(core, "temporal-sent-deleted",
        "Lembra do projeto Orquídea que te falei dia 11/11/2026?"))).outbound[0]
    assert ANSWER in out.text
    assert _claim(core, out)
    assert core.messaging_store.outbound_memory_send_allowed(out.id)
    ref = out.metadata["explicit_recall_evidence"]["history"][0]
    assert ref["reply"]["id"] == str(sent.id)
    core.messaging.reflections.invalidate_source(
        ref["source"]["session_id"], sha256(external_id.encode()).hexdigest()[:20], through_revision=1)
    assert not core.messaging_store.outbound_memory_send_allowed(out.id)
    _assert_cancelled(core, out)
