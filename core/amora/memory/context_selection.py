"""Budgeted, source-faithful conversation continuity for verified private DMs.

Pure selection only: this code never creates a memory, relaxes privacy gates,
rewrites source utterances, or authorizes remote provider reuse.
"""
from __future__ import annotations

import re

from .recall_intent import normalize_recall, topic_terms


_SOCIAL_ONLY = re.compile(
    r"^(?:(?:oi+|ola+|opa+|eai+|iae+|iae|salve|hey|hello|"
    r"bom dia|boa tarde|boa noite|tudo bem|"
    r"sim|ss|nao|n|ok|okay|blz|beleza|certo|show|valeu|obrigado|obrigada|"
    r"continue|prossiga|pode continuar|entendi|aham|uhum|"
    r"kkkk+|ksksks+|haha+)[!?.\s]*)$"
)
_STOP = frozenset({
    "lembra", "lembrar", "recorda", "recordar", "acho", "penso",
    "diz", "disse", "falei", "falamos", "contei", "me", "te", "de",
    "estou", "estava", "estar", "sera", "vai", "ficou", "foi",
    "fazer", "faz", "faca", "sobre", "meu", "minha", "vc",
    "voce", "isso", "aqui", "hoje", "ontem", "amanha", "ontem",
    "tudo", "aquilo", "nesse", "nisso", "dela", "dele", "esse",
    "essa", "aquela", "aquele", "como", "quando", "qual", "quero",
    "mesmo", "realmente", "coisa", "parte", "agora", "entao",
    "tava", "tipo", "falando", "sobre", "ela", "ele", "gente",
})


def is_social_only(text: str) -> bool:
    normalized = " ".join(normalize_recall(text).strip(" !?.").split())
    return bool(_SOCIAL_ONLY.fullmatch(normalized))


def subject_terms(text: str) -> frozenset[str]:
    # Very small utterances and colloquial followups are anchored by their
    # most recent exchange, not by lexical matches to unrelated memories.
    if is_social_only(text):
        return frozenset()
    terms = topic_terms(text) - _STOP
    return frozenset(term for term in terms if len(term) >= 3)


def _standalone_social(text: str) -> bool:
    # Strip only direct address, not mentions of Amora inside a sentence.
    value = normalize_recall(text).strip()
    value = re.sub(r"^amora\s*[,!:]\s*|\s*,\s*amora[!?.,\s]*$", "", value)
    return is_social_only(value)


def select_memories(memories, text: str, *, on_demand: bool = False):
    """Project matched evidence; legacy callers retain the bounded fallback."""
    if (on_demand and _standalone_social(text)) or is_social_only(text):
        return []
    terms = subject_terms(text)
    if not terms:
        return [] if on_demand else list(memories[:2])
    scored = []
    for index, memory in enumerate(memories):
        overlap = len(terms & topic_terms(memory.content))
        if overlap:
            scored.append((-overlap, index, memory))
    if scored:
        scored.sort(key=lambda x: (x[0], x[1]))
        relevant = [item for _, _, item in scored[:5]]
        # One independent high-ranked contextual memory can help resolve
        # pronouns without turning ordinary responses into encyclopedic dumps.
        if not on_demand and len(relevant) < 3:
            secondary = next((m for m in memories if m not in relevant), None)
            if secondary is not None:
                relevant.append(secondary)
        return relevant[:5]
    return [] if on_demand else list(memories[:2])


def select_recent(recent: list[dict], text: str, *, on_demand: bool = False) -> tuple[list[dict], int]:
    """Keep latest causal dialogue and up to two older matched conversation turns.

    All inputs are already filtered by Core's identity, session, test and
    privacy gates. Preserve chronological order, without rewrites or invented
    quotations. No messages are searched outside the existing bounded corpus.
    """
    if not recent:
        return [], 0
    # Discord can persist many spoken segments for one reply. Reserve at most
    # its opening and its closing for the recent window; otherwise a single
    # long answer can evict every preceding exchange and its own user prompt.
    # Topic matching still sees the full already-authorized corpus below.
    all_recent = recent
    amora_segments: dict[str, list[int]] = {}
    for i, row in enumerate(all_recent):
        if row.get("speaker_id") == "ENTITY_AMORA" and row.get("turn_id"):
            amora_segments.setdefault(row["turn_id"], []).append(i)
    dropped = {i for items in amora_segments.values() for i in items[1:-1]}
    anchor_indexes = [i for i in range(len(all_recent)) if i not in dropped]
    short_social = on_demand and _standalone_social(text)
    anchor_count = 4 if short_social else (8 if is_social_only(text) else 10)
    anchor_indexes = anchor_indexes[-anchor_count:]
    keep = set(anchor_indexes)
    anchor_turns = {all_recent[i].get("turn_id") for i in anchor_indexes}
    terms = frozenset() if short_social else subject_terms(text)
    if terms:
        matched_turns = []
        for i in range(anchor_indexes[0]):
            value = all_recent[i]
            key = value.get("turn_id")
            if (value.get("speaker_id") and key and key not in anchor_turns
                    and terms & topic_terms(str(value.get("text") or "")) and key not in matched_turns):
                matched_turns.append(key)
        for turn_id in matched_turns[-2:]:
            indexes = [i for i in range(anchor_indexes[0])
                       if all_recent[i].get("turn_id") == turn_id and i not in dropped]
            # Prior turns preserve both participants without duplicating an
            # anchored answer or projecting unselected interior segments.
            keep.update(indexes[:4])
    selected = [record for index, record in enumerate(all_recent) if index in keep]
    return selected, len(keep) - len(anchor_indexes)


def measured_projection_chars(memories, recent) -> int:
    return sum(len(m.content) for m in memories) + sum(
        len(str(m.get("text") or "")) for m in recent
    )
