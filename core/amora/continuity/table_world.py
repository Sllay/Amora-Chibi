"""Campaign-local world, scene, and character membership for the RPG pilot.

The world is owner-authored fiction, never an import of personal profiles.
The preset is static source data; each campaign receives its own mutable copy.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal
from uuid import UUID, uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

Scope = Literal["global", "scene"]
PlaceKind = Literal["house", "room", "forest", "city", "street", "other"]
Template = Literal["amora", "king", "lucas", "julia", "lucia"]

PRESET = "cidade"
NEUTRAL_TONE = "Tom cotidiano e aberto. Só mude o gênero quando a mesa estabelecer essa direção."

# name, visual category, curated bundled scene image
_CITY_PLACES = {
    "home": ("Casa da Amora e do King", "house", "house-01"),
    "lucas": ("Casa do Lucas", "house", "house-02"),
    "julia": ("Casa da Júlia", "house", "house-03"),
    "lucia": ("Casa da Lucia", "house", "house-04"),
    "forest": ("Floresta", "forest", "forest-01"),
    "city": ("Centro da cidade", "city", "town"),
    "market": ("Rua do Mercado", "street", "street"),
    "station": ("Avenida da Estação", "street", "street"),
    "alley": ("Travessa das Janelas", "street", "street"),
    "trail": ("Rua da Trilha", "street", "street"),
}
_CITY_LINKS = (
    ("home", "lucas", "far"), ("home", "market", "near"), ("julia", "station", "near"),
    ("lucia", "alley", "near"), ("lucas", "trail", "near"), ("forest", "trail", "near"),
    ("market", "city", "near"), ("city", "station", "near"), ("station", "alley", "near"),
    ("alley", "trail", "far"),
)
_CITY_HISTORY = (
    "A cidade cresceu ao redor da estação e da feira. O centro tem ruas movimentadas; "
    "a Travessa das Janelas é silenciosa e tem construções de formatos incomuns. "
    "A floresta fica perto do fim da Rua da Trilha. "
    "Amora e King moram juntos. Lucas vive do outro lado da cidade. "
    "Júlia cresceu em outra cidade e tem uma casa perto da estação quando vem visitar Lucas. "
    "Lucia mora perto da travessa."
)
_CITY_RULES = (
    "Cada personagem decide suas próprias falas e ações; o mestre narra o mundo e as consequências.",
    "Deslocamentos entre lugares alteram quem está presente. Um lugar distante não fica perto sem novo fato.",
    "Rumores, pistas e lugares estranhos não demonstram a causa de um acontecimento por si sós.",
)
# Display name, card biography, independent objective, default control, home
TEMPLATES = {
    "amora": ("Amora", "Mora com King, é irmã de Lucas por parte do King e amiga de Lucia.",
              "Cultivar suas amizades e resolver os assuntos que surgirem em casa.", "ai", "home"),
    "king": ("King", "Mora com Amora e é pai adotivo de Lucas.",
             "Cuidar de quem mora com ele e manter sua rotina.", "master", "home"),
    "lucas": ("Lucas", "Filho adotivo de King e irmão de Amora por parte do King. Namora Júlia.",
              "Conciliar a própria rotina, a família e o namoro.", "ai", "lucas"),
    "julia": ("Júlia", "Veio de outra cidade e namora Lucas.",
              "Conhecer melhor a cidade e construir vínculos próprios.", "ai", "julia"),
    "lucia": ("Lucia", "Amiga de Amora e moradora da cidade.",
              "Tocar seus próprios planos e cuidar da amizade com Amora.", "ai", "lucia"),
}


class WorldInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class SceneIn(WorldInput):
    name: str = Field(min_length=1, max_length=90)
    location_id: UUID
    activate: bool = False


class ActiveSceneIn(WorldInput):
    scene_id: UUID


class WorldEdit(WorldInput):
    history: str = Field(default="", max_length=1400)
    rules: list[str] = Field(default_factory=list, max_length=8)
    tone: str = Field(default="", max_length=220)


@dataclass
class World:
    preset: str | None = None
    history: str = ""
    rules: list[str] = field(default_factory=list)
    tone: str = ""
    scenes: dict = field(default_factory=dict)
    active_scene_id: str | None = None

    def view(self):
        return {
            "preset": self.preset, "history": self.history, "rules": self.rules, "tone": self.tone,
            "scenes": list(self.scenes.values()), "active_scene_id": self.active_scene_id,
        }


def apply_city(campaign, *, add_place, add_link):
    world = campaign.world
    world.preset = PRESET
    world.history = _CITY_HISTORY
    world.rules = list(_CITY_RULES)
    world.tone = NEUTRAL_TONE
    place_ids = {}
    for key, (label, kind, asset) in _CITY_PLACES.items():
        ident = add_place(campaign, label)
        campaign.places[ident].update(kind=kind, asset_key=asset)
        place_ids[key] = ident
    for a, b, distance in _CITY_LINKS:
        add_link(campaign, place_ids[a], place_ids[b], distance)
    for template, (name, history, goal, control, home) in TEMPLATES.items():
        ident = str(uuid4())
        campaign.characters[ident] = {
            "id": ident, "template": template, "name": name, "history": history, "goal": goal,
            "control": control, "reference": "", "location_id": place_ids[home],
            "scope": "global", "scene_id": None, "asset_key": template,
        }
    add_scene(campaign, "Em casa", place_ids["home"], activate=True)


def active_scene(campaign):
    return campaign.world.scenes.get(campaign.world.active_scene_id)


def add_scene(campaign, name, location_id, *, activate=False):
    if location_id not in campaign.places:
        raise HTTPException(404, "RPG_TABLE_PLACE_NOT_FOUND")
    if len(campaign.world.scenes) >= 40:
        raise HTTPException(409, "RPG_TABLE_SCENE_LIMIT")
    ident = str(uuid4())
    campaign.world.scenes[ident] = {"id": ident, "name": name, "location_id": location_id}
    if activate or not campaign.world.active_scene_id:
        campaign.world.active_scene_id = ident


def set_active_scene(campaign, scene_id):
    if scene_id not in campaign.world.scenes:
        raise HTTPException(404, "RPG_TABLE_SCENE_NOT_FOUND")
    campaign.world.active_scene_id = scene_id


def membership(campaign, scope, scene_id, location_id):
    if not scene_id and scope == "scene":
        scene_id = campaign.world.active_scene_id
        if not scene_id:
            raise HTTPException(422, "RPG_TABLE_SCENE_REQUIRED")
    if scene_id:
        scene = campaign.world.scenes.get(scene_id)
        if not scene:
            raise HTTPException(404, "RPG_TABLE_SCENE_NOT_FOUND")
        if location_id and location_id != scene["location_id"]:
            raise HTTPException(422, "RPG_TABLE_SCENE_LOCATION_MISMATCH")
        location_id = scene["location_id"]
    return {"scope": scope, "scene_id": scene_id, "location_id": location_id}


def eligible_actor(campaign, actor):
    scene = active_scene(campaign)
    if not scene:
        return True  # old single-scene table still works as before
    assignment = actor.get("scene_id")
    if actor.get("scope") == "scene" or assignment:
        return assignment == scene["id"]
    return actor.get("location_id") == scene["location_id"]


def record_scene(campaign, row):
    scene = active_scene(campaign)
    if scene:
        row["scene_id"] = scene["id"]
        row["location_id"] = scene["location_id"]
        row["_scene_witnesses"] = tuple(
            actor["id"] for actor in campaign.characters.values() if eligible_actor(campaign, actor)
        )


def scene_rows(campaign):
    scene = active_scene(campaign)
    if not scene:
        return campaign.transcript
    return [row for row in campaign.archive.rows if row.get("scene_id") == scene["id"]]


def visible_to(campaign, actor, row):
    scene = active_scene(campaign)
    if not scene:
        return (row["speaker_id"] in (None, actor["id"])
                or actor["location_id"] == row.get("location_id", row.get("_location")))
    if not eligible_actor(campaign, actor):
        return False
    witnessed = actor["id"] in row.get("_scene_witnesses", ())
    if row.get("scene_id") == scene["id"]:
        return witnessed
    # A traveling global remembers what they witnessed, not events that occurred
    # before they arrived or off-screen. Age/ranking is the story layer's job.
    return actor.get("scope", "global") == "global" and (witnessed or row["speaker_id"] == actor["id"])


def world_for_model(campaign, actor=None):
    scene = active_scene(campaign)
    world = campaign.world
    if actor is not None and not eligible_actor(campaign, actor):
        return {}
    if not scene and not (world.tone or world.history or world.rules):
        return {}
    place = campaign.places.get(scene["location_id"], {}) if scene else {}
    return {
        "tone": world.tone or NEUTRAL_TONE,
        "history": world.history,
        "rules": list(world.rules),
        "scene": scene["name"] if scene else "",
        "location": place.get("name", ""),
    }


def register_routes(app, table, root, guard, safe, *, export_campaign):
    @app.post(root + "/{id}/scenes", dependencies=guard, include_in_schema=False)
    async def create_scene(id: UUID, data: SceneIn):
        async with table.lock:
            campaign = table.campaign(id)
            safe(data.name)
            add_scene(campaign, data.name, str(data.location_id), activate=data.activate)
            return {"campaign": campaign.view()}

    @app.put(root + "/{id}/active-scene", dependencies=guard, include_in_schema=False)
    async def activate_scene(id: UUID, data: ActiveSceneIn):
        async with table.lock:
            campaign = table.campaign(id)
            set_active_scene(campaign, str(data.scene_id))
            return {"campaign": campaign.view()}

    @app.put(root + "/{id}/world", dependencies=guard, include_in_schema=False)
    async def edit_world(id: UUID, data: WorldEdit):
        async with table.lock:
            campaign = table.campaign(id)
            rules = [rule.strip() for rule in data.rules if rule.strip()]
            if any(len(rule) > 220 for rule in rules):
                raise HTTPException(422, "RPG_TABLE_WORLD_RULE_TOO_LONG")
            safe(data.history, data.tone, *rules)
            if "history" in data.model_fields_set:
                campaign.world.history = data.history
            if "tone" in data.model_fields_set:
                campaign.world.tone = data.tone
            if "rules" in data.model_fields_set:
                campaign.world.rules = rules
            return {"campaign": campaign.view()}

    @app.get(root + "/{id}/export", dependencies=guard, include_in_schema=False)
    async def export_history(id: UUID):
        async with table.lock:
            return export_campaign(table.campaign(id))
