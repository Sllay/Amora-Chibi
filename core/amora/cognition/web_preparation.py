"""Bounded preparation for ordinary Web text. This module grants no access."""
from __future__ import annotations

from dataclasses import dataclass
import re

from amora.memory.models import MemoryQuery
from amora.memory.recall_intent import normalize_memory_request, normalize_recall, parse_recall_intent
from amora.memory.versioned_fact import parse_named_fact
from amora.messaging.disclosure import audience_text_allowed, public_text_allowed

from .fiction_scene import scene_intent

_NAME = r"[A-ZÀ-ÖØ-Þ][a-zà-öø-ÿA-ZÀ-ÖØ-Þ-]{1,30}(?: [A-ZÀ-ÖØ-Þ][a-zà-öø-ÿA-ZÀ-ÖØ-Þ-]{1,30}){0,2}"
_PERSON = r"amiga|amigo|colega|irmã|irmão|vizinha|vizinho|filha|filho"
_KINDS = {"cachorra": "dog", "cachorro": "dog", "cadela": "dog", "jogo": "game", "game": "game",
          **{noun: "person" for noun in _PERSON.split("|")}}
_POSSESSIVE = r"(?:[oa] )?(?:minha|meu)"
_NAME_RECALL = re.compile(
    rf"(?i:^(?:amora\s*[,!:]\s*)?(?:o que )?(?:você |voce |vc |tu )?"
    rf"(?:se )?(?:lembra|recorda) d(?:e|a|o) )(?P<name>{_NAME}|(?i:[a-zà-öø-ÿ][a-zà-öø-ÿ-]{{1,30}}))"
    rf"(?i:(?: que (?:é|e) (?:{_POSSESSIVE}) (?P<noun>{'|'.join(_KINDS)}))?[ ?!.]*$)"
)
_VAGUE_PERSON = re.compile(
    r"^(?:(?:e )?daquel[ae] pessoa\s*,?\s*o que voce lembra|"
    r"(?:e )?aquel[ae] pessoa(?:\s*,?\s*o que voce lembra)?)"
    r"(?:\?+ puxa da sua lembranca)?$"
)
_VAGUE_DECISION = re.compile(r"^(?:voce )?(?:se )?lembra do que (?:a gente decidiu|nos decidimos|decidimos)$")
_PERSON_ANCHOR = re.compile(rf"(?i:^(?:minha|meu) (?:{_PERSON}) se chama )(?P<name>{_NAME})[.!]?$")
_DECISION = re.compile(rf"(?i:^a decisão de )(?P<name>{_NAME})(?i: é )[^\n]+$")
_OWNER_PREFIX = "Relato de PERSON_BK: "


@dataclass(frozen=True)
class RecallPreparation:
    mode: str
    subject: str = ""
    kind: str = ""
    version_key: str = ""


def ordinary_web_scene_intent(text: str) -> str | None:
    mode = scene_intent(text)
    if mode == "continue" and not re.search(r"\b(?:cena|historia|rp|role\s*play)\b", normalize_recall(text)):
        return None
    return mode


def recall_preparation(text: str) -> RecallPreparation | None:
    normalized = normalize_memory_request(text) or ""
    if _VAGUE_PERSON.fullmatch(normalized):
        return RecallPreparation("person", kind="person")
    if _VAGUE_DECISION.fullmatch(normalized):
        return RecallPreparation("decision")
    intent = parse_recall_intent(text)
    if intent and (intent.generic or intent.project_catalog):
        return None
    match = _NAME_RECALL.fullmatch(text.strip())
    if match:
        name = normalize_recall(match["name"])
        if name not in {"alguem", "algo", "aquilo", "isso", "mim", "nada", "nos"}:
            return RecallPreparation("named", name, _KINDS.get((match["noun"] or "").casefold(), ""))
    return None


def _anchor(preparation, request, messages, allowed):
    # The Web session label is caller supplied. Only turns previously marked
    # by the local operator route and attributed to the same person can bind it.
    if (request._web_text_authority != "local_operator" or not request.session_id or len(messages) >= 96):
        return None
    observed = next((row for row in messages if row.turn_id == request.turn_id
                     and row.speaker_id == request.speaker_id and row.status.value == "received"), None)
    if observed is None:
        return None
    anchors = set()
    pattern = _PERSON_ANCHOR if preparation.mode == "person" else _DECISION
    for row in messages:
        if (row.started_at >= observed.started_at or row.session_id != request.session_id
                or row.speaker_id != request.speaker_id or row.addressee_id != request.target_id
                or row.status.value != "received" or not row.metadata.get("web_recall_anchor")
                or row.metadata.get("test_mode") or row.metadata.get("fictional_output")
                or not allowed(row)):
            continue
        text = row.raw_text.strip()
        candidate = pattern.fullmatch(text)
        if candidate and public_text_allowed(text) and audience_text_allowed(text):
            key = parse_named_fact(text) if preparation.mode == "decision" else ""
            if preparation.mode != "decision" or key:
                anchors.add((normalize_recall(candidate["name"]), key))
    if len(anchors) != 1:
        return None
    name, key = anchors.pop()
    return RecallPreparation(preparation.mode, name, preparation.kind, key)


def _kind(text: str, subject: str) -> str:
    name = re.escape(subject)
    normalized_kinds = {normalize_recall(label): kind for label, kind in _KINDS.items()}
    noun = "(?P<noun>" + "|".join(normalized_kinds) + ")"
    match = re.match(
        rf"^{name} (?:e o nome d[ao] |e (?:o |a )?)(?:meu|minha) {noun}\b",
        normalize_recall(text),
    )
    if match:
        return normalized_kinds[match["noun"]]
    match = re.match(
        rf"(?i:^(?:meu|minha) (?P<relation>{_PERSON}) (?:se chama )?)(?P<name>{_NAME})(?=$|[.!?, ])",
        text,
    )
    if match and normalize_recall(match["name"]) == subject:
        return "person"
    return ""


def prepare_recall(preparation, request, messages, memory, *, allowed_memory, allowed_message):
    minimal = {"intent": "clarify_recall", "ask_for": {
        "decision": "subject_or_date", "person": "person_hint", "named": "referent_hint",
    }[preparation.mode]}
    target = preparation if preparation.subject else _anchor(preparation, request, messages, allowed_message)
    if not target:
        return minimal
    hits = memory.store.rank(MemoryQuery(
        text=target.subject, limit=8, require_topic_match=True,
        projection_recipient_id=request.speaker_id, projection_remote_only=True,
    ))
    candidates = []
    for hit in hits:
        row = hit.memory
        if (row.owner_entity_id != request.speaker_id or not allowed_memory(row)
                or row.provenance.source not in {"cognition:explicit_owner_request", "cognition:verified_owner_fact"}
                or row.provenance.kind.value != "user_assertion" or row.provenance.actor_id != request.speaker_id
                or row.provenance.derived_from or row.archived_at is not None
                or not row.content.startswith(_OWNER_PREFIX)):
            continue
        text = row.content.removeprefix(_OWNER_PREFIX)
        if (len(text) > 420 or any(mark in text for mark in ('"', '“', '”', '«', '»', '?', ';', '\n'))
                or re.search(r"[.!]\s|\b(?:talvez|ou|seria)\b", normalize_recall(text))
                or not public_text_allowed(text) or not audience_text_allowed(text)):
            continue
        if target.version_key:
            if row.metadata.get("versioned_fact_key") == target.version_key and parse_named_fact(text) == target.version_key:
                candidates.append(("decision", text))
            continue
        kind = _kind(text, target.subject)
        if not target.kind or target.kind == kind:
            candidates.append((kind, text))
    if not target.kind and not target.version_key:
        kinds = sorted({kind for kind, _ in candidates if kind})
        if len(kinds) > 1:
            return {**minimal, "authorized_distinguishers": kinds}
    unique = list(dict.fromkeys((kind, text) for kind, text in candidates if kind))
    if len(unique) == 1 and all(kind for kind, _ in candidates) and len(hits) < 8:
        kind, text = unique[0]
        result = {"intent": "use_scoped_recall", "referent_type": kind,
                  "owner_report": {"author": "current_speaker", "origin": "user_assertion", "text": text}}
        if kind == "decision":
            result["temporal_scope"] = "current"
        return result
    return minimal
