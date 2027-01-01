"""Private web recall through the canonical memory service, without a provider."""
import re

from amora.cognition.context import ProviderPrivacyGate
from amora.memory.recall_intent import normalize_memory_request, parse_recall_intent, topic_terms
from amora.memory.temporal_recall import parse_temporal_recall
from amora.messaging.memory_expression import render_memory_reply

from .privacy import safe_metadata

_OWNER = "PERSON_BK"
_PERSON = re.compile(r"\b(?:amig[ao]|irm[ãa]o|irmã|colega|vizinh[ao]|filh[ao]|pessoa)\b", re.I)
_VAGUE = re.compile(
    r"^(?:e\s+aquel[ae]\s+pessoa(?:\s*,?\s*o que voce lembra)?|"
    r"(?:voce\s+)?lembra(?:\s+do que (?:a gente|nos) (?:decidiu|decidimos|conversou))?|"
    r"o que voce lembra)(?:\s*\?+\s*puxa da sua lembranca)?$"
)


def _allowed(memory_service, record, now):
    pending, seen = [record], set()
    while pending:
        source = pending.pop()
        if source.id in seen:
            continue
        seen.add(source.id)
        if (len(seen) > 64 or source.archived_at is not None or source.retrievability <= .02
                or (source.valid_until and source.valid_until < now)
                or (source.valid_from and source.valid_from > now)
                or not ProviderPrivacyGate.memory_allowed(source, remote=False, recipient_id=_OWNER)
                or not safe_metadata(source.content)):
            return False
        for relation in source.provenance.derived_from:
            parent = memory_service.get(relation)
            if parent is None:
                return False
            pending.append(parent)
    return True


def answer(core, query):
    now = core.clock.now()
    temporal = parse_temporal_recall(query, now)
    if temporal:
        start, end = temporal.utc_bounds()
        rows, complete = core.cognition.store.owner_day_conversations(
            _OWNER, start, end, terms=temporal.topic, limit=3,
        )
        items = []
        for row in rows:
            if not temporal.assistant_only and safe_metadata(row["user_text"]):
                items.append(f'Você disse: “{row["user_text"][:210]}”')
            reply = row["reply_text"]
            if reply and safe_metadata(reply):
                items.append(f'Eu respondi: “{reply[:240]}”')
        if items:
            return "No histórico de " + temporal.day_label + ":\n" + "\n".join(items)
        return ("Não encontrei uma lembrança confirmada para essa data."
                if complete else "A busca foi limitada. Qual assunto devo procurar?")
    intent = parse_recall_intent(query)
    normalized = normalize_memory_request(query) or ""
    vague = bool(_VAGUE.fullmatch(normalized))
    if not intent and not vague:
        return None
    if intent and intent.project_catalog:
        from amora.memory.project_catalog import owner_project_names, render_project_names
        names, _ = owner_project_names(core.memory.store, core.cognition.store, _OWNER)
        return render_project_names(names)
    if intent and not intent.generic and not topic_terms(intent.topic):
        return "Qual lembrança você quer que eu procure?"
    generic = vague or intent.generic
    records, complete = core.memory.store.recall_owner_records(
        _OWNER, "" if generic else intent.topic, generic=generic, public_only=False, limit=5,
    )
    records = [record for record in records if _allowed(core.memory, record, now)]
    if vague and "pessoa" in normalized:
        records = [record for record in records if record.kind.value == "relational"
                   or _PERSON.search(record.content)]
    if not records:
        return ("Não encontrei uma lembrança com segurança. Qual pessoa ou situação você tem em mente?"
                if complete else "A busca foi limitada. Pode me dar um nome ou assunto?")
    if vague and len(records) != 1:
        return "Tenho mais de uma lembrança possível. Você quer falar de qual pessoa ou situação?"
    if not generic and len(records) > 1 and not all(record.metadata.get("versioned_fact_key") for record in records):
        return "Encontrei mais de uma lembrança com esse nome ou assunto. Qual delas você quer?"
    excerpts = [(record, record.content[:360]) for record in records[:2]]
    return render_memory_reply(excerpts, generic=generic)
