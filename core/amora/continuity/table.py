"""Owner-only loopback RPG table, ephemeral unless persistence is opted in.

No Discord or personal-memory writes. Scoped master-provided fiction is the only
remote model input. Optional persistence remains confined to the synthetic lab.
"""
from __future__ import annotations

import asyncio
import copy
import logging
from dataclasses import dataclass, field
import os
import time
from typing import Literal
from uuid import UUID, uuid4

from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from amora.memory.recall_intent import topic_terms

from . import table_world
from .privacy import safe_metadata
from .table_actor import TableActorError, realize_table_actor
from .table_director import TableDirectorError, realize_table_director
from .table_export import TableArchive, export_campaign
from .table_map import extract_relations, normalize_name


ROOT = "/v1/table/campaigns"
IDLE_SECONDS = 8 * 3600
# The per-role model budgets are 7.5s and 8.5s inside their adapters.
# These orchestration guards leave overhead while keeping a round below the 29s gateway limit.
DIRECTOR_STAGE_SECONDS = 8.0
ACTOR_STAGE_SECONDS = 9.0
DISTANCE = Literal["near", "far", "unknown"]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=False)


class CampaignIn(Input):
    name: str = Field(min_length=1, max_length=90)
    world_preset: Literal["cidade"] | None = None


class CharacterFields(Input):
    name: str = Field(default="", max_length=70)
    history: str = Field(default="", max_length=1300)
    goal: str = Field(default="", max_length=400)
    control: Literal["ai", "master"] = "ai"
    location_id: UUID | None = None
    scope: table_world.Scope = "global"
    scene_id: UUID | None = None


class CharacterIn(CharacterFields):
    template: table_world.Template | None = None
    # The owner gateway sanitizes and injects reference; callers cannot supply it.
    reference: str = Field(default="", max_length=600)


class PlaceIn(Input):
    name: str = Field(min_length=1, max_length=70)
    kind: table_world.PlaceKind | None = None


class LinkIn(Input):
    source: UUID
    target: UUID
    distance: DISTANCE = "unknown"


class TurnIn(Input):
    speaker_id: UUID | None = None
    text: str = Field(default="", max_length=1600)
    kind: Literal["dialogue", "action", "direction"] = "direction"
    remote_processing_allowed: bool = False
    auto: bool = False
    scene_director: bool = False
    request_id: UUID | None = None


@dataclass
class Campaign:
    id: str
    name: str
    last: float
    characters: dict
    places: dict
    links: dict
    transcript: list
    cursor: int = 0
    archive: TableArchive = field(default_factory=TableArchive)
    world: table_world.World = field(default_factory=table_world.World)

    requests: dict = field(default_factory=dict)
    checkpoint: object = field(default=None, repr=False, compare=False)

    def view(self):
        # An inactive scene must not lose its place in the UI when another
        # scene fills the shared recent cache. Keep full downloads independent.
        rows = table_world.scene_rows(self)[-180:]
        turns = [{k: v for k, v in row.items() if not k.startswith("_")} for row in rows]
        return copy.deepcopy({
            "id": self.id, "name": self.name, "characters": list(self.characters.values()),
            "places": list(self.places.values()), "links": list(self.links.values()), "transcript": turns,
            "world": self.world.view(),
        })


class Table:
    def __init__(self, core):
        self.core = core
        self.campaigns: dict[str, Campaign] = {}
        self.lock = asyncio.Lock()
        self.durable = False
        pg_enabled = os.getenv("AMORA_RPG_TABLE_POSTGRES_LAB") == "1"
        sqlite_return = os.getenv("AMORA_RPG_TABLE_SQLITE_RETURN_V1") == "1"
        if pg_enabled and sqlite_return:
            raise ValueError("RPG_TABLE_MULTIPLE_BACKENDS_DENIED")
        if pg_enabled or sqlite_return:
            from .persistence_lab import PersistenceLab
            from .table_persistence import DurableTableLock, SQLiteTableReturn
            if pg_enabled:
                backend = PersistenceLab(os.getenv("AMORA_CONTINUITY_JOURNAL_ENDPOINT", ""))
                backend.migrate()
            else:
                backend = SQLiteTableReturn(os.getenv("AMORA_RPG_TABLE_RETURN_PATH", ""))
            self.lock = DurableTableLock(self, backend, Campaign)
            self.durable = True

    def prune(self):
        if self.durable:
            return
        now = time.monotonic()
        self.campaigns = {k: c for k, c in self.campaigns.items() if now - c.last < IDLE_SECONDS}

    def campaign(self, id: UUID) -> Campaign:
        self.prune()
        row = self.campaigns.get(str(id))
        if row is None:
            raise HTTPException(404, "RPG_TABLE_CAMPAIGN_NOT_FOUND")
        row.last = time.monotonic()
        return row


def _safe(*values):
    if not all(safe_metadata(x) for x in values if x):
        raise HTTPException(422, "RPG_TABLE_PRIVATE_DATA_DENIED")


def _actor_values(source: CharacterFields, campaign: Campaign, *, template=None, existing=None):
    preset_name, preset_history, preset_goal, preset_control, _ = table_world.TEMPLATES.get(
        template, ("", "", "", "ai", None)
    )
    existing = existing or {}
    fields = source.model_fields_set
    name = source.name or existing.get("name") or preset_name
    if not name:
        raise HTTPException(422, "RPG_TABLE_CHARACTER_NAME_REQUIRED")
    history = source.history if "history" in fields else existing.get("history", preset_history)
    goal = source.goal if "goal" in fields else existing.get("goal", preset_goal)
    _safe(name, history, goal)
    location = str(source.location_id) if source.location_id else None
    if "location_id" not in fields:
        location = existing.get("location_id")
    if location and location not in campaign.places:
        raise HTTPException(404, "RPG_TABLE_PLACE_NOT_FOUND")
    control = source.control if "control" in fields else existing.get("control", preset_control)
    scope = source.scope if "scope" in fields else existing.get("scope", "global")
    scene_id = str(source.scene_id) if source.scene_id else None
    if "scene_id" not in fields:
        scene_id = existing.get("scene_id")
    if "location_id" not in fields and (scene_id or scope == "scene"):
        # Scene placement is authoritative unless caller explicitly supplies
        # both values to be checked for consistency.
        location = None
    if not (location or scene_id or existing or scope == "scene"):
        scene = table_world.active_scene(campaign)
        if scene:
            location = scene["location_id"]
    membership = table_world.membership(campaign, scope, scene_id, location)
    return {"name": name, "history": history, "goal": goal, "control": control, **membership}


def _place(campaign, name):
    _safe(name)
    key = normalize_name(name)
    if not key:
        raise HTTPException(422, "RPG_TABLE_PLACE_NAME_REQUIRED")
    previous = next((r for r in campaign.places.values() if normalize_name(r["name"]) == key), None)
    if previous:
        return previous["id"]
    if len(campaign.places) >= 40:
        raise HTTPException(409, "RPG_TABLE_PLACE_LIMIT")
    id = str(uuid4())
    campaign.places[id] = {"id": id, "name": name}
    return id


def _link(campaign, source, target, distance, *, evidence_id=None):
    if source == target:
        raise HTTPException(422, "RPG_TABLE_SAME_PLACE")
    if source not in campaign.places or target not in campaign.places:
        raise HTTPException(404, "RPG_TABLE_PLACE_NOT_FOUND")
    key = tuple(sorted((source, target)))
    if key not in campaign.links and len(campaign.links) >= 80:
        raise HTTPException(409, "RPG_TABLE_LINK_LIMIT")
    current = campaign.links.get(key)
    # A different automatic observation must not silently rewrite a contested map.
    if evidence_id and current and current["distance"] not in (distance, "unknown"):
        return False
    campaign.links[key] = {"source": source, "target": target, "distance": distance,
                           "evidence_id": evidence_id}
    return True


def _append(campaign, speaker, kind, text, *, origin="human"):
    row = {"id": str(uuid4()), "speaker_id": speaker["id"] if speaker else None,
           "name": speaker["name"] if speaker else "Mestre", "kind": kind, "text": text,
           "origin": origin, "_location": speaker.get("location_id") if speaker else None}
    table_world.record_scene(campaign, row)
    campaign.archive.record(row)
    campaign.transcript.append(row)
    campaign.transcript[:] = campaign.transcript[-180:]
    if campaign.checkpoint:
        campaign.checkpoint()
    return row


def _model_scope(campaign, actor):
    loc = actor["location_id"]
    visible = [row for row in campaign.archive.rows if table_world.visible_to(campaign, actor, row)]
    active = table_world.active_scene(campaign)
    scene_id = active["id"] if active else None
    live = [row for row in visible if row.get("scene_id") == scene_id]
    # Newest live observations are authoritative. Older scoped recall remains
    # available, but is never inserted into the chronology of the live turn.
    recent = live[-5:]
    latest_owner = next((row for row in reversed(live) if row["speaker_id"] is None
                         and row["origin"] == "human"), None)
    anchor = latest_owner if latest_owner and latest_owner not in recent else None
    recent_ids = {row["id"] for row in recent}
    cues = topic_terms(" ".join([actor["goal"], *(row["text"] for row in recent[-2:])]))
    older = [row for row in visible if row["id"] not in recent_ids]
    scored = [(len(cues & topic_terms(row["text"])), i, row)
              for i, row in enumerate(older) if cues and row is not anchor]
    relevant = sorted((x for x in scored if x[0]), key=lambda x: (x[0], x[1]), reverse=True)[:2 if anchor else 3]
    ranks = {i for _, i, _ in relevant}
    def project(row, phase):
        return {**{k: row[k] for k in ("speaker_id", "name", "kind", "text", "origin")}, "phase": phase}
    visible_turns = [
        *(project(row, "premise" if row is anchor else "recall")
          for i, row in enumerate(older) if i in ranks or row is anchor),
        *(project(row, "live") for row in recent),
    ]
    links = [row for row in campaign.links.values() if not loc or loc in (row["source"], row["target"])]
    place_ids = {loc} | {id for row in links for id in (row["source"], row["target"])}
    places = [row for row in campaign.places.values() if not loc or row["id"] in place_ids]
    return visible_turns, places[-10:], links[-12:]


def _turn_preflight(campaign, data):
    speaker_id = str(data.speaker_id) if data.speaker_id else None
    speaker = campaign.characters.get(speaker_id) if speaker_id else None
    if speaker_id and not speaker:
        raise HTTPException(404, "RPG_TABLE_CHARACTER_NOT_FOUND")
    if speaker and not table_world.eligible_actor(campaign, speaker):
        raise HTTPException(422, "RPG_TABLE_ACTOR_OUT_OF_SCENE")
    if not data.text and (not data.auto or speaker_id):
        raise HTTPException(422, "RPG_TABLE_TURN_TEXT_REQUIRED")
    _safe(data.text)
    campaign.archive.reserve_turn(text=data.text, automated=data.auto and data.remote_processing_allowed)
    if speaker and data.text and data.kind == "direction":
        raise HTTPException(422, "RPG_TABLE_USE_CHARACTER_ACTION_OR_DIALOGUE")
    return speaker


async def _turn(campaign, data, core, actor_errors, round_cast):
    speaker_id = str(data.speaker_id) if data.speaker_id else None
    speaker = _turn_preflight(campaign, data)
    warnings = []
    if data.text:
        kind = data.kind if speaker or data.kind == "direction" else "direction"
        if speaker and kind == "direction":
            raise HTTPException(422, "RPG_TABLE_USE_CHARACTER_ACTION_OR_DIALOGUE")
        row = _append(campaign, speaker, kind, data.text)
        if not speaker:
            for a, b, distance in extract_relations(data.text, known_places=tuple(
                x["name"] for x in campaign.places.values()
            )):
                try:
                    if not _link(campaign, _place(campaign, a), _place(campaign, b), distance, evidence_id=row["id"]):
                        warnings.append("RPG_TABLE_MAP_CONFLICT")
                except HTTPException:
                    warnings.append("RPG_TABLE_MAP_LIMIT")
    if not data.auto:
        return warnings
    if not data.remote_processing_allowed:
        return warnings + ["RPG_TABLE_REMOTE_CONSENT_REQUIRED"]
    active = table_world.active_scene(campaign)
    scene_id = active["id"] if active else None
    scope_history = [row for row in campaign.archive.rows if row.get("scene_id") == scene_id]
    if not scope_history:
        return warnings + ["RPG_TABLE_GUIDE_FIRST"]
    actors = [x for x in campaign.characters.values()
              if x["control"] == "ai" and x["id"] != speaker_id and table_world.eligible_actor(campaign, x)
              and (active or not speaker or not speaker["location_id"]
                   or speaker["location_id"] == x["location_id"])]
    if not actors:
        return warnings + ["RPG_TABLE_NO_AI_ACTOR"]
    if not data.text and data.scene_director:
        # Derive the guide from accepted owner directions in the active scene.
        # An opening in another scene or an ancient global premise is not a guide.
        latest_owner = next((row for row in reversed(scope_history)
                             if row["origin"] == "human" and row["speaker_id"] is None
                             and row["kind"] == "direction"), None)
        if latest_owner is None:
            return warnings + ["RPG_TABLE_GUIDE_FIRST"]
        director_turns = scope_history[-48:]
        try:
            async with asyncio.timeout(DIRECTOR_STAGE_SECONDS):
                direction = await realize_table_director(
                    core, premise=latest_owner["text"], turns=director_turns,
                    cast_names=tuple(actor["name"] for actor in campaign.characters.values()),
                    known_places=tuple(place["name"] for place in campaign.places.values()),
                    remote_processing_allowed=True,
                    world=table_world.world_for_model(campaign),
                )
        except TableDirectorError as err:
            return warnings + [err.code]
        except TimeoutError:
            return warnings + ["RPG_DIRECTOR_TIMEOUT"]
        # The narrator advances the scene, but cannot edit actor cards or the map.
        _append(campaign, None, "direction", direction, origin="director")
    start = campaign.cursor % len(actors)
    scheduled = (actors[start:] + actors[:start])[:2]
    if len(actors) <= 2 and len(scheduled) == 2:
        # Both still get an independent window, and neither always goes second.
        campaign.cursor += 1
    else:
        campaign.cursor += len(scheduled)
    selected = {actor["id"] for actor in scheduled}
    eligible = {actor["id"] for actor in actors}
    for character in campaign.characters.values():
        identity = character["id"]
        if identity == speaker_id:
            state = "played_by_owner"
        elif character["control"] != "ai":
            state = "human"
        elif identity not in eligible:
            state = "out_of_scene"
        elif identity not in selected:
            state = "queued"
        else:
            continue
        round_cast.append({"speaker_id": identity, "status": state})
    for actor in scheduled:
        turns, places, links = _model_scope(campaign, actor)
        # Avoid crossing autobiographical memory. References are owner-only UI
        # fields; actors get only their fictional table card and scoped context.
        actor_input = {k: actor[k] for k in ("id", "name", "history", "goal", "location_id", "control")}
        own_recent = []
        for previous in reversed(scope_history[-48:]):
            if (previous["speaker_id"] == actor["id"]
                    or (previous["speaker_id"] is None and previous["origin"] == "human")):
                own_recent.append(previous)
                if len(own_recent) >= 12 or previous["speaker_id"] is None:
                    break
        try:
            async with asyncio.timeout(ACTOR_STAGE_SECONDS):
                result = await realize_table_actor(core, actor=actor_input, visible_turns=turns,
                    known_places=places, known_links=links, continuing=not data.text,
                    actor_echo_turns=list(reversed(own_recent)),
                    cast_names=tuple(other["name"] for other in campaign.characters.values() if other is not actor),
                    world=table_world.world_for_model(campaign, actor=actor))
            for kind, line in result:
                _append(campaign, actor, kind, line, origin="actor")
            round_cast.append({"speaker_id": actor["id"], "status": "recorded"})
        except (TableActorError, TimeoutError) as err:
            code = err.code if isinstance(err, TableActorError) else "RPG_ACTOR_TIMEOUT"
            warnings.append(code)
            actor_errors.append({"speaker_id": actor["id"], "code": code})
            round_cast.append({"speaker_id": actor["id"], "status": "failed"})
    return list(dict.fromkeys(warnings))


def register_rpg_table(app, core):
    if os.getenv("AMORA_MODE", "local") != "local" or os.getenv("AMORA_RPG_PILOT_TABLE_CHILD") != "1":
        return
    table = Table(core)
    app.state.rpg_table = table
    async def child_admin(request: Request):
        if getattr(request.state, "security_role", None) != "admin":
            raise HTTPException(403, "RPG_TABLE_INTERNAL_ONLY")
    guard = [Depends(child_admin)]
    table_world.register_routes(app, table, ROOT, guard, _safe, export_campaign=export_campaign)

    @app.get(ROOT, dependencies=guard, include_in_schema=False)
    async def list_campaigns():
        async with table.lock:
            table.prune()
            return {"campaigns": [{"id": row.id, "name": row.name} for row in table.campaigns.values()]}

    @app.post(ROOT, dependencies=guard, include_in_schema=False)
    async def create_campaign(data: CampaignIn):
        async with table.lock:
            table.prune()
            _safe(data.name)
            if len(table.campaigns) >= 15:
                raise HTTPException(409, "RPG_TABLE_CAMPAIGN_LIMIT")
            id = str(uuid4())
            campaign = Campaign(id, data.name, time.monotonic(), {}, {}, {}, [])
            if data.world_preset == table_world.PRESET:
                table_world.apply_city(campaign, add_place=_place, add_link=_link)
            if table.durable:
                campaign.checkpoint = table.lock.checkpoint
            table.campaigns[id] = campaign
            return {"campaign": campaign.view()}

    @app.get(ROOT + "/{id}", dependencies=guard, include_in_schema=False)
    async def read_campaign(id: UUID):
        async with table.lock:
            return {"campaign": table.campaign(id).view()}

    @app.delete(ROOT + "/{id}", dependencies=guard, include_in_schema=False)
    async def delete_campaign(id: UUID):
        async with table.lock:
            campaign_id = table.campaign(id).id
            del table.campaigns[campaign_id]
            return {"deleted": True}

    @app.post(ROOT + "/{id}/characters", dependencies=guard, include_in_schema=False)
    async def create_actor(id: UUID, data: CharacterIn):
        async with table.lock:
            r = table.campaign(id)
            if len(r.characters) >= 24:
                raise HTTPException(409, "RPG_TABLE_CHARACTER_LIMIT")
            if data.template and any(a.get("template") == data.template for a in r.characters.values()):
                raise HTTPException(409, "RPG_TABLE_TEMPLATE_EXISTS")
            actor_id = str(uuid4())
            r.characters[actor_id] = {"id": actor_id, **_actor_values(data, r, template=data.template),
                                      "template": data.template, "asset_key": data.template,
                                      "reference": data.reference if safe_metadata(data.reference) else ""}
            return {"campaign": r.view()}

    @app.put(ROOT + "/{id}/characters/{actor_id}", dependencies=guard, include_in_schema=False)
    async def edit_actor(id: UUID, actor_id: UUID, data: CharacterFields):
        async with table.lock:
            r = table.campaign(id)
            actor = r.characters.get(str(actor_id))
            if actor is None:
                raise HTTPException(404, "RPG_TABLE_CHARACTER_NOT_FOUND")
            actor.update(_actor_values(data, r, template=actor["template"], existing=actor))
            return {"campaign": r.view()}

    @app.post(ROOT + "/{id}/places", dependencies=guard, include_in_schema=False)
    async def add_place(id: UUID, data: PlaceIn):
        async with table.lock:
            r = table.campaign(id)
            place_id = _place(r, data.name)
            if data.kind:
                r.places[place_id]["kind"] = data.kind
            return {"campaign": r.view()}

    @app.post(ROOT + "/{id}/links", dependencies=guard, include_in_schema=False)
    async def add_link(id: UUID, data: LinkIn):
        async with table.lock:
            r = table.campaign(id)
            _link(r, str(data.source), str(data.target), data.distance)
            return {"campaign": r.view()}

    @app.post(ROOT + "/{id}/turn", dependencies=guard, include_in_schema=False)
    async def submit_turn(id: UUID, data: TurnIn):
        async with table.lock:
            r = table.campaign(id)
            request_key = str(data.request_id) if data.request_id else None
            from .persistence_lab import digest
            request_hash = digest(data.model_dump(mode="json"))
            if table.durable:
                if request_key is None:
                    raise HTTPException(422, "RPG_TABLE_REQUEST_ID_REQUIRED")
                previous = r.requests.get(request_key)
                if previous:
                    if previous["hash"] != request_hash:
                        raise HTTPException(409, "RPG_TABLE_REQUEST_CONFLICT")
                    if previous["state"] != "complete":
                        raise HTTPException(409, "RPG_TABLE_TURN_PENDING_REVIEW")
                    return {"campaign":r.view(), **previous["outcome"]}
                if any(x["state"] == "pending" for x in r.requests.values()):
                    raise HTTPException(409, "RPG_TABLE_TURN_PENDING_REVIEW")
                if len(r.requests) >= 2000:
                    raise HTTPException(409, "RPG_TABLE_REQUEST_LIMIT")
                _turn_preflight(r, data)
                r.requests[request_key] = {"hash":request_hash, "state":"pending"}
                r.checkpoint()
            actor_errors, round_cast = [], []
            started = time.monotonic()
            warnings = await _turn(r, data, core, actor_errors, round_cast)
            logging.getLogger(__name__).info(
                "RPG_TABLE_TURN mode=%s result=%s elapsed_ms=%d actors_saved=%d actors_failed=%d",
                "auto" if data.auto else "manual", ",".join(warnings) or "ok",
                round((time.monotonic() - started) * 1000),
                sum(entry["status"] == "recorded" for entry in round_cast), len(actor_errors),
            )
            result = {"campaign": r.view(), "warnings": warnings, "actor_errors": actor_errors,
                      "round_cast": round_cast}
            if table.durable:
                r.requests[request_key] = {"hash":request_hash, "state":"complete",
                                           "outcome":{k:v for k,v in result.items() if k != "campaign"}}
            return result


    @app.post(ROOT + "/{id}/turns/{request_id}/abandon", dependencies=guard, include_in_schema=False)
    async def abandon_interrupted_turn(id: UUID, request_id: UUID):
        # Explicit authenticated review, never an automatic retry of generation.
        async with table.lock:
            if not table.durable:
                raise HTTPException(404, "RPG_TABLE_RECOVERY_DISABLED")
            r = table.campaign(id)
            prior = r.requests.get(str(request_id))
            if prior is None:
                raise HTTPException(404, "RPG_TABLE_REQUEST_NOT_FOUND")
            if prior["state"] == "pending":
                prior.update(state="complete", outcome={"warnings":["RPG_TABLE_INTERRUPTED_REVIEWED"],
                                                      "actor_errors":[], "round_cast":[]})
            return {"campaign":r.view(), **prior["outcome"]}
