"""A bounded, local list of project names explicitly present in owner evidence.

No model, new facts, memory writes or disclosure of the source text. Generic
project descriptors (including "projetos antigos") are never fabricated names.
"""
from __future__ import annotations

import re
import json
from datetime import datetime
from hashlib import sha256
from uuid import UUID

from amora.events import PrivacyScope
from amora.memory.models import MemoryQuery, ProvenanceKind
from amora.memory.recall_intent import normalize_recall, parse_recall_intent
from amora.messaging.disclosure import audience_text_allowed, public_text_allowed

_OWNER = "PERSON_BK"
_PAGE = 64
_PAGES = 8
_MAX_NAMES = 12
_NAME_WORD = r"[A-ZÀ-ÖØ-Þ][A-Za-zÀ-ÖØ-öø-ÿ0-9_-]{0,31}"
_PROJECT_NAME = re.compile(
    r'(?i:\bprojeto\s+)(?:(?P<explicit>(?i:chamad[oa]|denominad[oa]|de nome))\s+)?'
    r'(?:"(?P<quoted>[^"\n]{1,64})"|“(?P<curly>[^”\n]{1,64})”|'
    r'(?P<title>' + _NAME_WORD + r'(?:[ ]' + _NAME_WORD + r'){0,3})|'
    r'(?(explicit)(?P<label>[\w-]{1,32})(?=\b)|(?!)))'
)
_SENTENCE = re.compile(r"[^.!?\n]+[.!?]?")
_UNCERTAIN_OR_REPORTED = re.compile(
    r"\b(?:talvez|hipotetico|ficticio|seria|fosse|nem existe|nao existe|"
    r"nao era|nao e|nao se chama|ele disse|ela disse|alguem disse|"
    r"ele falou|ela falou|outro projeto)\b"
)
_GENERIC = {"antigo", "antigos", "anterior", "anteriores", "novo", "novos", "atual", "proximo",
            "meu", "nosso", "projeto", "projetos", "de", "do", "da",
            "segredo", "secreto", "privado", "publico", "desconhecido", "x"}


def explicitly_named_projects(text: str) -> tuple[str, ...]:
    """Conservative extraction of the literal project label from an assertion."""
    if not text or parse_recall_intent(text):
        return ()
    names: dict[str, str] = {}
    for sentence in _SENTENCE.findall(text):
        if sentence.rstrip().endswith("?") or _UNCERTAIN_OR_REPORTED.search(normalize_recall(sentence)):
            continue
        for match in _PROJECT_NAME.finditer(sentence):
            title = (match["quoted"] or match["curly"] or match["title"] or match["label"]).strip()
            normalized = normalize_recall(title)
            if (not title or not re.fullmatch(r"[\w -]{1,64}", title)
                    or normalized in _GENERIC
                    or normalized.split()[0] in _GENERIC
                    or not public_text_allowed(title) or not audience_text_allowed(title)):
                continue
            names.setdefault(normalized, title)
    return tuple(names.values())


PROJECT_RECALL_SOURCES = "project_recall_sources"
PROJECT_RECALL_FOUND = "MEMORY_RECALL_PROJECT_NAMES_FOUND"


def _digest(text: str) -> str:
    return sha256(text.encode("utf-8")).hexdigest()


def _source_reference(row):
    """Bind a label to an exact, revocable owner DM revision, not just a turn."""
    if (row["speaker_id"] != _OWNER or row["addressee_id"] != "ENTITY_AMORA"
            or row["privacy_scope"] not in {"PERSONAL", "PRIVATE"}
            or row["status"] != "received" or not row["session_id"]
            or row["dedupe_key"] != "cognitive-input:" + str(row["turn_id"])):
        return None
    meta = json.loads(row["metadata_json"] or "{}")
    native = meta.get("native_message_id_hash")
    revision = meta.get("transport_revision", 1)
    if (meta.get("surface") != "platform_messaging" or meta.get("platform") != "discord"
            or meta.get("channel_type") != "dm" or meta.get("test_mode")
            or meta.get("observed_only") or not isinstance(native, str) or not native
            or type(revision) is not int or revision < 1):
        return None
    text = (row["raw_text"] or row["normalized_text"] or "").strip()
    if not text:
        return None
    return {"turn_id": str(row["turn_id"]), "session_id": row["session_id"],
            "native_hash": native, "revision": revision, "content_sha256": _digest(text)}


def _memory_ref(record):
    return {"id": str(record.id), "content_sha256": _digest(record.content)}


def owner_project_evidence(memory_store, cognitive_store, owner_id: str, *, exclude_turn=None):
    """Return names, private evidence refs, and bounded-history exhaustion.

    Each selected label retains its exact supporting revision or direct memory.
    Only the chosen evidence is referenced; duplicate mentions never replace it.
    """
    if owner_id != _OWNER:
        return (), [], False
    names: dict[str, tuple[str, dict]] = {}

    def collect(text: str, evidence: dict):
        for name in explicitly_named_projects(text):
            names.setdefault(normalize_recall(name), (
                name, {**evidence, "label_sha256": _digest(name)}))

    def result(exhausted):
        pairs = list(names.values())[:_MAX_NAMES]
        return tuple(name for name, _ in pairs), [ref for _, ref in pairs], exhausted

    exhausted = False
    for page in range(_PAGES):
        rows = cognitive_store.owner_topic_source_rows(
            owner_id, limit=_PAGE, offset=page * _PAGE, project_only=True,
        )
        for row in rows:
            ref = _source_reference(row)
            if ref is not None and str(row["turn_id"]) != str(exclude_turn):
                collect(row["raw_text"] or "", {"source": ref})
            if len(names) >= _MAX_NAMES:
                return result(False)
        if len(rows) < _PAGE:
            exhausted = True
            break
    # rank() is read-only. Do not call search()/recall(), which record access.
    hits = memory_store.rank(MemoryQuery(
        text="projeto", entity_ids={owner_id}, limit=50,
        projection_recipient_id=owner_id,
    ))
    for hit in hits:
        record = hit.memory
        if (record.owner_entity_id != owner_id
                or record.privacy_scope not in {PrivacyScope.PERSONAL, PrivacyScope.PRIVATE,
                                                 PrivacyScope.SOCIAL, PrivacyScope.PUBLIC}
                or record.provenance.kind != ProvenanceKind.USER_ASSERTION
                or record.provenance.actor_id != owner_id or record.provenance.derived_from
                or record.archived_at is not None
                or record.retrievability <= .02
                or (record.valid_from and record.valid_from > memory_store.clock.now())
                or (record.valid_until and record.valid_until < memory_store.clock.now())):
            continue
        evidence = {"memory": _memory_ref(record)}
        turn = record.metadata.get("turn_id")
        if turn:
            try:
                turn = str(UUID(str(turn)))
            except (ValueError, TypeError, AttributeError):
                continue
            if turn == str(exclude_turn):
                continue
            # Same verified source filter as owner_turn_conversations, without
            # fetching unrelated outbound replies.
            rows = cognitive_store._owner_turn_source_rows(owner_id, (turn,))
            if len(rows) != 1:
                continue
            row = rows[0]
            ref = _source_reference(row)
            if ref is None:
                continue
            evidence["source"] = ref
            collect((row["raw_text"] or row["normalized_text"] or "").strip(), evidence)
        else:
            collect(record.content, evidence)
        if len(names) >= _MAX_NAMES:
            return result(False)
    return result(exhausted)


def owner_project_names(memory_store, cognitive_store, owner_id: str, *, exclude_turn=None):
    names, _, exhausted = owner_project_evidence(
        memory_store, cognitive_store, owner_id, exclude_turn=exclude_turn)
    return names, exhausted


def project_recall_delivery_allowed(conn, message, now, *, postgres: bool) -> bool:
    """Revalidate exact evidence in the outbox transaction; never require remote consent.

    The worker repeats this check immediately before each publication. Missing,
    modified, archived, revoked, or malformed provenance fails closed.
    """
    metadata = message.metadata
    refs = metadata.get(PROJECT_RECALL_SOURCES)
    reasons = metadata.get("cognitive_reason_codes", [])
    found = isinstance(reasons, list) and PROJECT_RECALL_FOUND in reasons
    if not found and PROJECT_RECALL_SOURCES not in metadata:
        return True
    if (not found or message.target_entity_id != _OWNER or message.platform.value != "discord"
            or not isinstance(refs, list) or not 1 <= len(refs) <= _MAX_NAMES
            or type(metadata.get("memory_recall_project_count")) is not int
            or len(refs) != metadata["memory_recall_project_count"]):
        return False
    names = []
    try:
        for ref in refs:
            if not isinstance(ref, dict) or not set(ref) <= {"source", "memory", "label_sha256"}:
                return False
            source, memory = ref.get("source"), ref.get("memory")
            if not source and not memory:
                return False
            text = None
            if memory is not None:
                if not isinstance(memory, dict) or set(memory) != {"id", "content_sha256"}:
                    return False
                mid = str(UUID(memory["id"]))
                sql = "PG_MEMORY_GET" if postgres else "SELECT * FROM memory_records WHERE id=?"
                row = conn.execute(sql, (mid,)).fetchone()
                if (row is None or row["owner_entity_id"] != _OWNER or row["actor_id"] != _OWNER
                        or row["provenance_kind"] != "user_assertion"
                        or json.loads(row["derived_from_json"] or "[]")
                        or row["privacy_scope"] not in {"PERSONAL", "PRIVATE", "SOCIAL", "PUBLIC"}
                        or row["archived_at"] is not None or row["retrievability"] <= .02
                        or (row["valid_from"] and datetime.fromisoformat(row["valid_from"]) > now)
                        or (row["valid_until"] and datetime.fromisoformat(row["valid_until"]) < now)
                        or _digest(row["content"]) != memory["content_sha256"]):
                    return False
                linked = json.loads(row["metadata_json"] or "{}").get("turn_id")
                if (linked and (not isinstance(source, dict) or str(linked) != source.get("turn_id"))
                        or not linked and source is not None):
                    return False
                text = row["content"]
            if source is not None:
                if not isinstance(source, dict):
                    return False
                turn = str(UUID(source["turn_id"]))
                row = conn.execute("SELECT * FROM conversation_messages WHERE dedupe_key = ?",
                                   ("cognitive-input:" + turn,)).fetchone()
                if row is None or _source_reference(row) != source:
                    return False
                if conn.execute(
                    "SELECT 1 FROM memory_reflection_invalidations WHERE session_id=? "
                    "AND native_message_hash=? AND invalidated_through>=?",
                    (source["session_id"], source["native_hash"], source["revision"]),
                ).fetchone() is not None:
                    return False
                text = (row["raw_text"] or row["normalized_text"] or "").strip()
            matches = [name for name in explicitly_named_projects(text)
                       if _digest(name) == ref.get("label_sha256")]
            if len(matches) != 1:
                return False
            names.append(matches[0])
    except (ValueError, TypeError, KeyError, AttributeError):
        return False
    return (len({normalize_recall(name) for name in names}) == len(names)
            and render_project_names(tuple(names)) == message.text)


def render_project_names(names: tuple[str, ...]) -> str:
    if not names:
        return ("Não consegui recuperar os nomes com segurança. "
                "Me dá uma pista, nem que seja um nome ou o tipo de projeto?")
    labels = ", ".join("Projeto " + name for name in names)
    return (f"Lembro de menções a estes nomes nas nossas conversas: {labels}. "
            "Posso ter deixado algum de fora; são os que consegui achar agora.")
