"""A bounded, local list of project names explicitly present in owner evidence.

No model, new facts, memory writes or disclosure of the source text. Generic
project descriptors (including "projetos antigos") are never fabricated names.
"""
from __future__ import annotations

import re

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


def owner_project_names(memory_store, cognitive_store, owner_id: str, *, exclude_turn=None):
    """Return source-backed names only, with a cap (never claim completeness).

    Historical query is filtered *before* paging to avoid the old global
    512-turn window. Stored evidence is a separate bounded read of direct
    owner assertions, not inferred summaries or arbitrary nearby memories.
    """
    if owner_id != _OWNER:
        return (), False
    names: dict[str, str] = {}

    def collect(text: str):
        for name in explicitly_named_projects(text):
            names.setdefault(normalize_recall(name), name)

    exhausted = False
    for page in range(_PAGES):
        rows = cognitive_store.owner_topic_source_rows(
            owner_id, limit=_PAGE, offset=page * _PAGE, project_only=True,
        )
        for row in rows:
            if str(row["turn_id"]) != str(exclude_turn):
                collect(row["raw_text"] or "")
            if len(names) >= _MAX_NAMES:
                return tuple(names.values())[:_MAX_NAMES], False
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
        # Linked memory must still have a live, verified source.
        turn = record.metadata.get("turn_id")
        if turn:
            original = cognitive_store.owner_turn_conversations(owner_id, [turn]).get(str(turn))
            if original is None:
                continue
            collect(original["user_text"])
        else:
            collect(record.content)
        if len(names) >= _MAX_NAMES:
            return tuple(names.values())[:_MAX_NAMES], False
    # The ranker is bounded even when it returns fewer than fifty candidates.
    # The returned flag refers only to whether the filtered history was exhausted.
    return tuple(names.values()), exhausted


def render_project_names(names: tuple[str, ...]) -> str:
    if not names:
        return ("Não consegui recuperar os nomes com segurança. "
                "Me dá uma pista, nem que seja um nome ou o tipo de projeto?")
    labels = ", ".join("Projeto " + name for name in names)
    return (f"Lembro de menções a estes nomes nas nossas conversas: {labels}. "
            "Posso ter deixado algum de fora; são os que consegui achar agora.")
