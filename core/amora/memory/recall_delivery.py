"""Exact, private source evidence for deterministic explicit recall delivery.

Local disclosure and remote processing consent remain separate. Revalidation
never calls a provider, modifies source records, or exposes their text.
"""
from __future__ import annotations

import json
from datetime import datetime
from hashlib import sha256
from uuid import UUID

from amora.messaging.session_identity import messaging_session_ref
from amora.messaging.disclosure import public_text_allowed, audience_text_allowed
from amora.memory.project_catalog import _source_reference, _digest

EVIDENCE = "explicit_recall_evidence"
FOUND = frozenset({
    "MEMORY_RECALL_PERSISTENT_FOUND", "MEMORY_RECALL_PUBLIC_FOUND",
    "MEMORY_RECALL_EPISODIC_FOUND", "TEMPORAL_RECALL_FOUND",
})
OWNER = "PERSON_BK"
SCOPES = {"PERSONAL", "PRIVATE", "SOCIAL", "PUBLIC"}
MAX_MEMORIES = 16
MAX_HISTORY = 6


def _snapshot_digest(content, summary, provenance, turn, owner, scope):
    payload = [content, summary, provenance, turn, owner, scope]
    return sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":")).encode()).hexdigest()


def _record_ref(record):
    provenance = record.provenance
    turn = record.metadata.get("turn_id")
    return {
        "id": str(record.id),
        "snapshot": _snapshot_digest(
            record.content, record.summary,
            [provenance.kind.value, provenance.source, provenance.actor_id,
             str(provenance.source_event_id) if provenance.source_event_id else None,
             provenance.session_id, sorted(str(x) for x in provenance.derived_from)],
            str(turn) if turn else None, record.owner_entity_id, record.privacy_scope.value),
        "turn": str(turn) if turn else None,
    }


def _row_ref(row):
    turn = json.loads(row["metadata_json"] or "{}").get("turn_id")
    return {
        "id": str(row["id"]),
        "snapshot": _snapshot_digest(
            row["content"], row["summary"],
            [row["provenance_kind"], row["provenance_source"], row["actor_id"],
             str(row["source_event_id"]) if row["source_event_id"] else None,
             row["session_id"], sorted(json.loads(row["derived_from_json"] or "[]"))],
            str(turn) if turn else None, row["owner_entity_id"], row["privacy_scope"]),
        "turn": str(turn) if turn else None,
    }


def history_source_reference(row):
    return _source_reference(row)


def sent_reply_reference(row):
    return {"id": str(row["id"]), "text_sha256": _digest(row["text"].strip())}


def make_recall_evidence(memory_store, cognitive_store, records, history, *,
                         text, session_id, public_only=False):
    """Bind the actual render inputs and transitive memory sources.

    A stale/missing link is not silently treated as direct evidence. Caller
    uses a neutral incomplete-recall response instead of queueing its text.
    """
    roots = [str(record.id) for record in records]
    refs = {}
    visiting = set()

    def collect(record):
        if (record.owner_entity_id != OWNER or record.archived_at
                or record.privacy_scope.value not in SCOPES
                or record.retrievability <= 0
                or public_only and record.privacy_scope.value != "PUBLIC"
                or record.valid_from and record.valid_from > memory_store.clock.now()
                or record.valid_until and record.valid_until < memory_store.clock.now()):
            return False
        ref = _record_ref(record)
        mid = ref["id"]
        if mid in visiting:
            return False
        if mid in refs:
            return True
        if len(refs) >= MAX_MEMORIES:
            return False
        visiting.add(mid)
        if ref["turn"]:
            try:
                turn = str(UUID(ref["turn"]))
            except (TypeError, ValueError):
                return False
            rows = cognitive_store._owner_turn_source_rows(OWNER, (turn,))
            if len(rows) != 1:
                return False
            ref["source"] = history_source_reference(rows[0])
            if ref["source"] is None:
                return False
        refs[mid] = ref
        for parent_id in record.provenance.derived_from:
            parent = memory_store.get(parent_id)
            if parent is None or not collect(parent):
                return False
        visiting.remove(mid)
        return True

    if not all(collect(record) for record in records):
        return None
    historical_refs = []
    for entry in history:
        ref = entry.get("delivery_evidence")
        if not isinstance(ref, dict) or not ref.get("source"):
            return None
        historical_refs.append(ref)
    if (not roots and not historical_refs or len(historical_refs) > MAX_HISTORY
            or public_only and historical_refs):
        return None
    return {"session_id": session_id, "public_only": public_only,
            "roots": roots, "memories": list(refs.values()), "history": historical_refs,
            "text_sha256": _digest(text)}


def _verify_source(conn, source):
    if not isinstance(source, dict):
        return False
    turn = str(UUID(source["turn_id"]))
    row = conn.execute("SELECT * FROM conversation_messages WHERE dedupe_key = ?",
                       ("cognitive-input:" + turn,)).fetchone()
    return (row is not None and _source_reference(row) == source
            and conn.execute(
                "SELECT 1 FROM memory_reflection_invalidations WHERE session_id=? "
                "AND native_message_hash=? AND invalidated_through>=?",
                (source["session_id"], source["native_hash"], source["revision"]),
            ).fetchone() is None)


def _verify_history(conn, ref):
    if not isinstance(ref, dict) or not _verify_source(conn, ref.get("source")):
        return False
    reply = ref.get("reply")
    if reply is None:
        return True
    source = ref["source"]
    row = conn.execute("SELECT * FROM messaging_outbound_queue WHERE id=?",
                       (str(UUID(reply["id"])),)).fetchone()
    if (row is None or row["status"] != "sent" or row["platform"] != "discord"
            or row["target_entity_id"] != OWNER or not row["text"]
            or sent_reply_reference(row) != reply
            or json.loads(row["metadata_json"] or "{}").get("cognitive_turn_id") != source["turn_id"]
            or messaging_session_ref("discord", row["account_scope"], row["conversation_id"]) != source["session_id"]):
        return False
    # If the original sent message has a transport receipt, a subsequent
    # deletion/edit invalidation also fences quotations of that bot message.
    external = row["external_message_id"]
    if external and conn.execute(
            "SELECT 1 FROM memory_reflection_invalidations WHERE session_id=? "
            "AND native_message_hash=? AND invalidated_through>=?",
            (source["session_id"], _digest(str(external))[:20], 1),
            ).fetchone() is not None:
        return False
    return True


def explicit_recall_delivery_allowed(conn, message, now, *, postgres: bool):
    meta = message.metadata
    reasons = meta.get("cognitive_reason_codes", [])
    matched = FOUND.intersection(reason for reason in reasons if isinstance(reason, str)) if isinstance(reasons, list) else set()
    legacy_marker = bool(meta.get("memory_recall_ids")) or (
        meta.get("generation_stage") == "temporal_recall" and bool(meta.get("memory_recall_count")))
    if not matched and EVIDENCE not in meta and not legacy_marker:
        return True
    evidence = meta.get(EVIDENCE)
    if len(matched) != 1 or not isinstance(evidence, dict):
        return False
    reason = next(iter(matched))
    public = reason == "MEMORY_RECALL_PUBLIC_FOUND"
    session = messaging_session_ref(message.platform.value, message.account_scope, message.conversation_id)
    if (message.platform.value != "discord" or message.target_entity_id != OWNER
            or evidence.get("session_id") != session or evidence.get("public_only") is not public
            or evidence.get("text_sha256") != _digest(message.text)
            or public and (not public_text_allowed(message.text)
                           or not audience_text_allowed(message.text, audience_id=session))):
        return False
    roots, memories, history = (evidence.get(key) for key in ("roots", "memories", "history"))
    if (not all(isinstance(value, list) for value in (roots, memories, history))
            or len(roots) > 5 or len(memories) > MAX_MEMORIES or len(history) > MAX_HISTORY
            or not roots and not history or public and history):
        return False
    if reason == "TEMPORAL_RECALL_FOUND":
        if roots or len(history) != meta.get("memory_recall_count"):
            return False
    elif (roots != meta.get("memory_recall_ids") or len(roots) != meta.get("memory_recall_count")
          or len(history) != meta.get("memory_recall_episode_count")
          or (reason == "MEMORY_RECALL_EPISODIC_FOUND" and (roots or not history))
          or (reason in {"MEMORY_RECALL_PERSISTENT_FOUND", "MEMORY_RECALL_PUBLIC_FOUND"} and not roots)):
        return False
    try:
        refs = {ref["id"]: ref for ref in memories}
        if len(refs) != len(memories) or len(set(roots)) != len(roots):
            return False
        verified, visiting = set(), set()
        sql = "PG_MEMORY_GET" if postgres else "SELECT * FROM memory_records WHERE id=?"

        def validate(mid):
            if mid in visiting or mid not in refs:
                return False
            if mid in verified:
                return True
            ref = refs[mid]
            row = conn.execute(sql, (str(UUID(mid)),)).fetchone()
            if (row is None or row["owner_entity_id"] != OWNER
                    or row["privacy_scope"] not in SCOPES
                    or public and row["privacy_scope"] != "PUBLIC"
                    or row["archived_at"] is not None or row["retrievability"] <= 0
                    or (row["valid_from"] and datetime.fromisoformat(row["valid_from"]) > now)
                    or (row["valid_until"] and datetime.fromisoformat(row["valid_until"]) < now)):
                return False
            current = _row_ref(row)
            if current != {key: ref.get(key) for key in ("id", "snapshot", "turn")}:
                return False
            source = ref.get("source")
            if current["turn"]:
                if not isinstance(source, dict) or source.get("turn_id") != current["turn"] or not _verify_source(conn, source):
                    return False
            elif source is not None:
                return False
            visiting.add(mid)
            if not all(validate(parent) for parent in json.loads(row["derived_from_json"] or "[]")):
                return False
            visiting.remove(mid)
            verified.add(mid)
            return True

        if not all(validate(mid) for mid in roots) or verified != set(refs):
            return False
        return all(_verify_history(conn, ref) for ref in history)
    except (ValueError, TypeError, KeyError, AttributeError):
        return False
