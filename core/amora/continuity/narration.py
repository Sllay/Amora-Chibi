"""Model-assisted fiction. A model writes a draft; evidence and actions belong to Core."""
from __future__ import annotations

import asyncio
import json
import os
import re
from typing import Literal
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from pydantic import Field

from amora.cognition.fiction_scene import scene_intent
from amora.cognition.realization import RealizationFrame

from .causality import assess
from .models import Campaign, Character, Input, Line, Recall
from .privacy import safe_metadata, safe_text
from .selection import Selection, Selector, context_for, is_scoped_recall, prompt_for
from .semantic_voice import validate_voice
from .store import Conflict, Missing

_ALLOWED_PROVIDERS = {"inferway", "groq", "gemini", "numes"}
_HUMAN = re.compile(r"(?i)\b(?:king|person_bk|você|tu)\b")
_FIRST_PERSON = re.compile(r"(?i)\b(?:eu|meu|minha|meus|minhas|comigo)\b")


class Narration(Input):
    voice: Literal["participant", "narrator", "observer"]
    text: Line


class Inference(Input):
    target: UUID
    sources: list[UUID] = Field(min_length=2, max_length=4)



class FictionTurn:
    def __init__(self, store, play):
        self.store = store
        self.play = play
        self.selector = Selector(store)

    def _home(self, session):
        campaign = uuid5(NAMESPACE_URL, "amora-continuity-web:" + session)
        actor = uuid5(campaign, "ENTITY_AMORA")
        king = uuid5(campaign, "PERSON_BK")
        self.store.create_campaign(Campaign(id=campaign, title="Campanha Web", characters=[
            Character(id=actor, name="Amora"), Character(id=king, name="King", human_only=True),
        ]))
        return str(campaign), str(actor)

    def _shell(self, campaign, character):
        with self.store.connect() as conn:
            roster = self.store._roster(conn, campaign)
            self.store.viewer_guard(conn, campaign, character)
            if character not in roster or not safe_metadata(roster[character]):
                raise Missing("CHARACTER_NOT_FOUND")
            human = {row["id"]: row["name"] for row in conn.execute(
                "SELECT id,name FROM continuity_character WHERE campaign_id=? AND human_only=1", (campaign,)
            )}
            state = self.play._state(conn, campaign)
            voice = state["role"]
            if voice == "character" or character in human:
                voice = "observer"
            elif state["revision"] == 0:
                voice = "participant"
            previous = []
            for draft in conn.execute(
                "SELECT body FROM continuity_narration WHERE campaign_id=? AND actor_id=? "
                "ORDER BY next_id DESC LIMIT 2", (campaign, character)
            ):
                body = json.loads(draft["body"])
                if (body["voice"] == voice and self._current_sources(conn, campaign, body)
                        and (not body["inference"] or self._inference_current(conn, campaign, body))):
                    try:
                        validate_voice(body["text"], voice=voice, cast=roster.values(), old_lines=())
                    except ValueError:
                        continue
                    previous.append(body["text"])
            world = []
            if voice == "narrator":
                rows = conn.execute("SELECT id FROM continuity_event WHERE campaign_id=? AND scene=? "
                                    "AND world_visible=1 ORDER BY learned_at DESC,id DESC LIMIT 4",
                                    (campaign, state["scene"]))
                for row in rows:
                    event = self.store._event(conn, campaign, row["id"])
                    if self.store._authorized(conn, campaign, event, None, remote=True):
                        world.append({"id": event["id"], "kind": event["kind"], "text": event["text"][:240]})
            attitudes = self._attitudes(conn, campaign, character) if voice == "participant" else []
            roster = {id_: name for id_, name in roster.items() if safe_metadata(name)}
            return state, voice, previous, roster, human, world, attitudes

    def _current_sources(self, conn, campaign, body):
        actor = body["character"]
        inference = body.get("inference") or {}
        texts = [body["text"], inference.get("interpretation", ""), inference.get("next_action", "")]
        world_valid = all(
            (source := self.store._event(conn, campaign, id_)) is not None
            and self.store._authorized(conn, campaign, source, None, remote=True)
            for id_ in body.get("world_sources", [])
        )
        return world_valid and all(safe_text(text, campaign, viewer=actor) and safe_metadata(text)
                                   for text in texts) and all(
            (source := self.store._event(conn, campaign, id_)) is not None
            and self.store._authorized(conn, campaign, source, actor, remote=True)
            and safe_metadata(source["text"])
            for id_ in body["used_sources"]
        )

    @staticmethod
    def _proof(candidate, rows, actor, human, roster):
        source_ids = [str(id_) for id_ in candidate.sources]
        target = str(candidate.target)
        if (len(source_ids) != len(set(source_ids)) or not set(source_ids) <= {row["id"] for row in rows}
                or actor in human or target == actor):
            raise ValueError("INFERENCE_SCOPE")
        result = assess(rows, roster, target=target, allowed_sources=set(source_ids))
        if result.proof is None:
            raise ValueError("INFERENCE_SOURCE")
        return result.proof

    def _accept_frame(self, raw, query, campaign, actor, voice, rows, human, roster, history):
        frame = RealizationFrame.model_validate({key: value for key, value in raw.items() if key != "_usage"})
        if frame.self_choices:
            raise ValueError("FICTION_STATE_CHANGE")
        narration, inference = [], None
        repeated = [query, *history, *(row["text"] for row in rows)]
        forbidden = [name.casefold() for name in human.values() if name]
        for move in frame.moves:
            if move.kind == "narrate_scene":
                item = Narration.model_validate_json(move.text)
                text = item.text
                if (item.voice != voice or _HUMAN.search(text)
                        or any(re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", text.casefold())
                               for name in forbidden)
                        or not safe_text(text, campaign, viewer=actor) or not safe_metadata(text)
                        or query.strip().casefold() == text.casefold()
                        or bool(_FIRST_PERSON.search(text)) != (voice == "participant")):
                    raise ValueError("FICTION_POV_OR_AUTHORITY")
                validate_voice(text, voice=voice, cast=roster.values(), old_lines=[*repeated, *narration])
                narration.append(text)
            elif move.kind == "propose_inference" and inference is None and voice == "participant":
                inference = self._proof(Inference.model_validate_json(move.text), rows, actor, human, roster)
            else:
                raise ValueError("FICTION_MOVE_DENIED")
        if not narration:
            raise ValueError("FICTION_EMPTY")
        return "\n\n".join(narration), inference

    async def generate(self, query, session, campaign, character, *, remote_allowed):
        mode = scene_intent(query)
        if not campaign and mode is None:
            return None
        if campaign and mode is None and is_scoped_recall(query) and safe_metadata(query):
            selection = await asyncio.to_thread(
                self.selector.select, campaign, character, Recall(query=query), remote=False,
            )
            text, sources = selection.reply(campaign, character)
            return {"state": "fiction_local_recall", "recall_state": selection.state,
                    "text": text, "sources": sources}
        if (not safe_metadata(query) or not remote_allowed or os.getenv("AMORA_CONTINUITY_PROVIDER_V1") != "1"):
            return {"text": "Para narrar aqui, é preciso autorizar o processamento da cena.",
                    "state": "fiction_processing_blocked"}
        provider_name = os.getenv("AMORA_CONTINUITY_WEB_PROVIDER", "inferway").strip()
        provider = (self.store.core.cognition._providers.get(provider_name)
                    if provider_name in _ALLOWED_PROVIDERS else None)
        if provider is None or not provider.descriptor.available or not hasattr(provider, "realize"):
            return {"text": "O provedor configurado para esta cena está indisponível.", "state": "fiction_provider_unavailable"}
        if campaign is None and mode != "start":
            campaign = str(uuid5(NAMESPACE_URL, "amora-continuity-web:" + session))
            character = str(uuid5(UUID(campaign), "ENTITY_AMORA"))
        elif campaign is None:
            campaign, character = await asyncio.to_thread(self._home, session)
        try:
            state, voice, history, roster, human, world, attitudes = await asyncio.to_thread(self._shell, campaign, character)
        except Missing:
            if mode == "continue":
                return {"text": "Não encontrei uma cena anterior nesta perspectiva.", "state": "fiction_needs_scene"}
            raise
        if mode == "start":
            history = []
        if mode == "continue" and not history:
            return {"text": "Não encontrei uma cena anterior nesta perspectiva.", "state": "fiction_needs_scene"}
        selected = Selection("world_view", ())
        if voice != "narrator":
            selected = await asyncio.to_thread(
                self.selector.select, campaign, character, Recall(query="O que você lembra?"), remote=True,
            )
        context = context_for(query, character, selected, uuid4(), self.store.core.clock.now())
        context._continuity_evidence.update({
            "surface": "web_fiction", "mode": mode or "respond", "voice": voice, "compact_realization": True,
            "character_name": roster[character], "scene": state["scene"], "previous_drafts": history,
            "human_characters": list(human), "human_agency_reserved": True,
            "world_visible_to_narrator": world,
            "accepted_attitudes": attitudes,
        })
        context.dialogue_plan["response_moves"] = (["narrate_scene", "propose_inference"]
                                                    if voice == "participant" else ["narrate_scene"])
        try:
            prompt_for(context)
            async with asyncio.timeout(12):
                raw = await provider.realize(context)
            text, inference = self._accept_frame(
                raw, query, campaign, character, voice, selected.records, human, roster, history,
            )
        except Exception:
            return {"text": "A cena não passou na validação de perspectiva e fontes.",
                    "state": "fiction_output_rejected"}
        causal = selected.causal if voice == "participant" else None
        if inference is not None and (not causal.proof
                                      or inference["target"] != causal.proof["target"]
                                      or inference["relationship"] != causal.proof["relationship"]):
            inference = None
        if (inference is None and causal and causal.proof and causal.proof["target"] != character
                and re.search(r"(?i)reag|concl|confia|junt|lembr|decid", query)):
            inference = causal.proof
        body = {
            "id": str(context.turn_id), "campaign": campaign, "character": character,
            "voice": voice, "text": text, "inference": inference, "scene": state["scene"],
            "causal_status": causal.state if causal else "out_of_scope",
            "used_sources": list(dict.fromkeys([
                *(row["id"] for row in selected.records), *(id_ for row in attitudes for id_ in row["sources"]),
            ])),
            "world_sources": [row["id"] for row in world], "revision": state["revision"],
        }
        await asyncio.to_thread(self._save, campaign, state, body)
        return {**body, "state": "fiction_draft"}

    def _save(self, campaign, state, body):
        with self.store.connect(write=True) as conn:
            current = self.play._state(conn, campaign)
            if current != state or not self._current_sources(conn, campaign, body):
                raise Conflict("FICTION_SOURCE_OR_CONTROL_CHANGED")
            if body["inference"] and (current["controlled"] == body["character"]
                                      or not self._inference_current(conn, campaign, body)):
                raise Conflict("FICTION_INFERENCE_STALE_OR_DENIED")
            number = conn.execute("SELECT COALESCE(max(next_id),0) FROM continuity_narration WHERE campaign_id=?",
                                  (campaign,)).fetchone()[0] + 1
            conn.execute("INSERT INTO continuity_narration VALUES (?,?,?,?,?,?)", (
                campaign, body["id"], number, body["character"], body["scene"],
                json.dumps(body, ensure_ascii=False),
            ))

    def _inference_current(self, conn, campaign, body):
        if not body["inference"] or not self._current_sources(conn, campaign, body):
            return False
        actor = body["character"]
        inference = body["inference"]
        target, source_ids = inference["target"], set(inference["sources"])
        records = self.selector.authorized_records(conn, campaign, actor, subject=target, remote=True)
        roster = self.store._roster(conn, campaign)
        result = assess(records, roster, target=target, allowed_sources=source_ids)
        return result.proof is not None and result.proof["relationship"] == inference["relationship"]

    def accept(self, campaign, character, draft_id):
        """Operator accepts a proposed attitude; narration itself is never a fact."""
        with self.store.connect(write=True) as conn:
            self.store.viewer_guard(conn, campaign, character)
            row = conn.execute("SELECT body FROM continuity_narration WHERE campaign_id=? AND id=? AND actor_id=?",
                               (campaign, draft_id, character)).fetchone()
            if row is None:
                raise Missing("FICTION_DRAFT_NOT_FOUND")
            body = json.loads(row[0])
            state = self.play._state(conn, campaign)
            if (not self._inference_current(conn, campaign, body)
                    or state["revision"] != body["revision"] or state["controlled"] == character):
                raise Conflict("FICTION_INFERENCE_STALE_OR_DENIED")
            conn.execute("INSERT INTO continuity_inference VALUES (?,?,?) ON CONFLICT DO NOTHING",
                         (campaign, draft_id, self.store.core.clock.now().isoformat()))
            return body["inference"]

    def inferred_attitudes(self, campaign, character):
        with self.store.connect() as conn:
            self.store.viewer_guard(conn, campaign, character)
            if character not in self.store._roster(conn, campaign):
                raise Missing("CHARACTER_NOT_FOUND")
            return self._attitudes(conn, campaign, character)

    def _attitudes(self, conn, campaign, character):
        rows = conn.execute("SELECT n.body FROM continuity_inference i JOIN continuity_narration n "
                            "ON n.campaign_id=i.campaign_id AND n.id=i.draft_id "
                            "WHERE i.campaign_id=? AND n.actor_id=? ORDER BY n.next_id DESC LIMIT 32",
                            (campaign, character))
        seen = set()
        result = []
        for row in rows:
            body = json.loads(row[0])
            target = body["inference"]["target"]
            if target in seen:
                continue
            seen.add(target)
            if self._inference_current(conn, campaign, body):
                result.append(body["inference"])
                if len(result) == 4:
                    break
        return result
