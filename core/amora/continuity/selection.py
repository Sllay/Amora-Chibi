"""Bounded recall over already-authorized campaign evidence."""
from dataclasses import dataclass
import json
import re
import unicodedata

from amora.cognition.context_budget import estimate_payload
from amora.cognition.models import CognitiveContext
from amora.cognition.provider_prompt import ProviderPrompt
from amora.events import PrivacyScope
from .causality import KINDS, Assessment, assess, natural_answer, normalize
from .privacy import safe_metadata, safe_text

from .store import Missing

EVIDENCE_CHARS = 3600
SYSTEM_CHARS = 18_000
STOP_WORDS = frozenset("que qual uma umas uns dos das dos para com voce amora isso aquilo lembra lembranca sobre aconteceu depois onde quem como naquela naquele conte antes agora essa esse pode lembra lembrava".split())
_ACTION_QUERY = re.compile(
    r"(?:(?:voce )?lembra(?: de)? )?o que (?:(?:[ao] )?(?P<name>[a-z][a-z -]{0,95}?) fez|aconteceu)"
    r"(?: (?:na|nesta|nessa) cena(?: (?P<scene>[a-z0-9][a-z0-9 -]{0,95}))?)? *[?]?"
)
_LEADING_SCENE = re.compile(
    r"(?:e )?(?:na|nesta|nessa|no|neste|nesse) (?:cena )?"
    r"(?P<scene>[a-z0-9][a-z0-9 -]{0,95}), *(?P<query>.+)"
)
_SOURCE_LABELS = {"observation": "Observação", "report": "Relato", "correction": "Correção"}


def words(text):
    normalized = "".join(char for char in unicodedata.normalize("NFKD", text.casefold())
                         if not unicodedata.combining(char))
    return {word for word in re.findall(r"\w+", normalized) if len(word) >= 3 and word not in STOP_WORDS}


def policy(text, campaign):
    return safe_text(text, campaign)


def action_query(query):
    text = normalize(query)
    leading = _LEADING_SCENE.fullmatch(text)
    action = _ACTION_QUERY.fullmatch(leading["query"] if leading else text)
    if not action:
        return None
    scene = action["scene"]
    if leading:
        if scene and scene != leading["scene"]:
            return None
        scene = leading["scene"]
    return action["name"], scene


def is_scoped_recall(query):
    return action_query(query) is not None or normalize(query).rstrip(" ?") == "o que voce lembra"


def _quote(row):
    return f"{_SOURCE_LABELS[row['kind']]} na cena {row['scene']}: “{row['text']}”"


@dataclass(frozen=True)
class Selection:
    state: str
    records: tuple[dict, ...]
    reasons: tuple[str, ...] = ()
    causal: Assessment = Assessment("insufficient")
    action_reply: str | None = None

    def catalog(self):
        return [{**{key: row[key] for key in ("id", "kind", "subject", "scene", "happened_at", "learned_at", "parents", "effect")},
                 "selection_reason": reason} for row, reason in zip(self.records, self.reasons, strict=True)]

    def reply(self, campaign, character):
        if self.action_reply is not None:
            text, sources = self.action_reply, [row["id"] for row in self.records]
        elif self.causal.qualified_sources:
            sources = list(self.causal.qualified_sources)
            records = {row["id"]: row for row in self.records}
            text = "\n".join(_quote(records[id_]) for id_ in sources[1:])
            text += "\nEssas fontes deixam a leitura em aberto. Há outra cena que ajude a esclarecer?"
        else:
            text = natural_answer(self.causal)
            sources = self.causal.proof["sources"] if self.causal.proof else []
        if not safe_text(text, campaign, viewer=character):
            return "Não encontrei evidência disponível para este ponto de vista.", []
        return text, sources


def _select_action(query, roster, records):
    name, scene = query
    rows = [row for row in records if row["kind"] in KINDS
            and (not name or normalize(roster.get(row["subject"], "")) == name)
            and (not scene or normalize(row["scene"]) == scene)]
    if not rows:
        return Selection("insufficient_evidence", (), action_reply="Em qual cena devo procurar?")
    if len({row["subject"] for row in rows}) > 1:
        return Selection("ambiguous_subject", (), action_reply="Qual pessoa você quer retomar?")
    if len({normalize(row["scene"]) for row in rows}) > 1:
        return Selection("ambiguous_scene", (), action_reply="Qual cena você quer retomar?")

    def recency(row):
        return row["learned_at"], row["id"]

    strongest = max(rows, key=lambda row: (row["kind"] != "report", *recency(row)))
    recent = max(rows, key=recency)
    chosen = (strongest,) if strongest["id"] == recent["id"] else (strongest, recent)
    reply = "\n".join(map(_quote, chosen))
    return Selection("evidence", chosen, ("STRONGEST_EVIDENCE", "RECENT_EVIDENCE")[:len(chosen)],
                     action_reply=reply)


class Selector:
    def __init__(self, store):
        self.store = store

    def select(self, campaign, character, request, *, remote):
        with self.store.connect() as db:
            roster = self.store._roster(db, campaign)
            if character not in roster:
                raise Missing("CHARACTER_NOT_FOUND")
            self.store.viewer_guard(db, campaign, character)
            subject = str(request.subject) if request.subject else None
            factual = action_query(request.query)
            if factual:
                eligible = self.authorized_records(db, campaign, character, subject=subject,
                                                   before=request.before, remote=remote)
                visible_names = {id_: name for id_, name in roster.items() if safe_metadata(name)}
                return _select_action(factual, visible_names, eligible)
            terms = words(request.query)
            aliases = {id_: words(name) for id_, name in roster.items() if safe_metadata(name)}
            named = {id_ for id_, names in aliases.items() if names and names <= terms}
            if len(named) > 1 and not subject:
                # Two equal names are not two subjects in the provider prompt.
                if len({frozenset(aliases[id_]) for id_ in named}) != len(named):
                    return Selection("ambiguous_subject", ())
            candidates = {row["id"]: row for row in self.authorized_records(
                db, campaign, character, subject=subject, before=request.before, remote=remote,
            )}

        matches = []
        consequential = {row["subject"] for row in candidates.values() if row["effect"] != "none"}
        for row in candidates.values():
            if subject and row["subject"] != subject:
                continue
            if named and not subject and row["subject"] not in named:
                continue
            score = len(terms & words(row["text"])) + 2 * bool(row["subject"] in named)
            if score or subject or not terms:
                if not terms and row["subject"] in consequential:
                    score += 2 + (row["effect"] != "none")
                matches.append((score, row))
        causal = assess((row for _, row in matches), roster, target=subject)
        # Lexical evidence first, then current knowledge. Stable keys make
        # equal scores predictable without treating creation time as event time.
        matches.sort(key=lambda item: (item[0], item[1]["learned_at"], item[1]["id"]), reverse=True)
        selected = {}
        reasons = {}
        remaining = EVIDENCE_CHARS

        def take(row, reason):
            nonlocal remaining
            if row["id"] in selected:
                return
            cost = len(json.dumps(row, ensure_ascii=False))
            if len(selected) < 8 and cost <= remaining:
                selected[row["id"]] = row
                reasons[row["id"]] = reason
                remaining -= cost

        scenes = set()
        cited = causal.proof["sources"] if causal.proof else list(causal.qualified_sources)
        if cited:
            # A vague question can reach the old pair even when recent scenes
            # fill the context budget. A pair that does not fit is unavailable.
            for key in cited:
                take(candidates[key], "CAUSAL_SOURCE")
                scenes.add(candidates[key]["scene"])
            if not set(cited) <= selected.keys():
                return Selection("insufficient_evidence", ())
        for score, row in matches:
            if row["scene"] not in scenes and len(scenes) < 4:
                take(row, "TOPIC_SCENE" if score else "SCOPED_SCENE")
                scenes.add(row["scene"])
                frontier = row["parents"]
                for _ in range(2):
                    sources = [candidates[key] for key in frontier if key in candidates]
                    for source in sources:
                        take(source, "AUTHORIZED_SOURCE")
                    frontier = [parent for source in sources for parent in source["parents"]]
        for _, row in matches:
            take(row, "CONTEXT_RESERVE")
        return Selection("evidence" if selected else "insufficient_evidence", tuple(selected.values()),
                         tuple(reasons.values()), causal)

    def authorized_records(self, db, campaign, character, *, subject=None, before=None, remote):
        ids = self.store.evidence_ids(db, campaign, character, subject=subject,
                                      before=before.isoformat() if before else None)
        records = []
        for event_id in ids:
            row = self.store._event(db, campaign, event_id)
            if (self.store._authorized(db, campaign, row, character, remote=remote)
                    and (not remote or policy(row["text"], campaign))):
                records.append(row)
        return records

    def open(self, campaign, character, ids):
        with self.store.connect() as db:
            if character not in self.store._roster(db, campaign):
                raise Missing("CHARACTER_NOT_FOUND")
            self.store.viewer_guard(db, campaign, character)
            rows = [self.store._event(db, campaign, str(id_)) for id_ in dict.fromkeys(ids)]
            if any(row is None or not self.store._authorized(db, campaign, row, character) for row in rows):
                raise Missing("EVIDENCE_NOT_AVAILABLE")
            return rows


def context_for(query, character, selection, turn_id, now):
    context = CognitiveContext(
        turn_id=turn_id, created_at=now, speaker_id="PERSON_BK", target_id="ENTITY_AMORA",
        user_text=query, privacy_scope=PrivacyScope.PERSONAL, scene_visibility="private",
        remote_processing_allowed=True, token_budget=8000,
        dialogue_plan={"response_moves": ["answer_directly"]},
    )
    context._continuity_evidence = {
        "character": character,
        "state": selection.state,
        "evidence": [
            {key: row[key] for key in ("id", "kind", "scene", "subject", "text", "happened_at",
                                      "learned_at", "parents", "effect")}
            for row in selection.records
        ],
    }
    return context


def prompt_for(context):
    prompt = ProviderPrompt.from_context(context)
    messages = prompt.chat_messages()
    chars = sum(len(item["content"]) for item in messages)
    tokens = estimate_payload({"messages": messages})
    if chars > SYSTEM_CHARS or tokens > context.token_budget:
        raise ValueError("CONTINUITY_CONTEXT_BUDGET")
    return messages, {"chars": chars, "tokens_estimated": tokens}




class GroundedReply:
    """Validate the selector wire used by the independent laboratory export."""

    @staticmethod
    def source_ids(raw, records):
        from uuid import UUID
        from amora.cognition.realization import RealizationFrame

        frame = RealizationFrame.model_validate({key: value for key, value in raw.items() if key != "_usage"})
        if (frame.self_choices or len(frame.moves) != 1 or frame.moves[0].kind != "select_evidence"):
            raise ValueError("FICTION_GROUNDED_SHAPE")
        value = json.loads(frame.moves[0].text)
        if not isinstance(value, dict) or set(value) != {"sources"} or not isinstance(value["sources"], list):
            raise ValueError("FICTION_GROUNDED_FIELDS")
        keys = [str(UUID(id_)) for id_ in value["sources"]]
        available = {row["id"]: row for row in records}
        if len(keys) > 4 or len(keys) != len(set(keys)) or not set(keys) <= available.keys():
            raise ValueError("FICTION_GROUNDED_CITATIONS")
        return keys
