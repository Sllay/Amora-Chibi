"""Explicit, private fiction; the scene is not canonical dialogue evidence."""
from __future__ import annotations

import re
import unicodedata

SCENE_KEY = "discord_fiction_scene_v1"
SCENE_REASON = "DISCORD_OWNER_FICTION_SCENE"
RENDERED_REASON = "FICTION_SCENE_RENDERED"

_START = re.compile(
    r"^(?:(?:por favor|amora|pfv)[, ]+)*(?:por favor[, ]+)?"
    r"(?:(?:quero que (?:voce|tu)|(?:voce|tu) pode|pode)\s+)?"
    r"(?:(?:me|mim)\s+)?"
    r"(?:cria(?:r)?|crie|descrev[ae]|descrever|narra(?:r)?|narre|escrev[ae]|"
    r"escrever|imagina(?:r)?|imagine|faz(?:er)?|faca|encena(?:r)?|encene)"
    r"(?:\s+(?:me|mim))?\s+(?:(?:uma|a|um|o)\s+)?"
    r"(?:cena|role\s*play|rp|historinha|historia ficticia)\b"
)
_CONTINUE = re.compile(
    r"^(?:amora[, ]+)?(?:pode\s+)?(?:continua(?:r)?|continue|prossegue|prossiga|prosseguir)"
    r"(?:\s+(?:(?:a|essa|esta|nossa)\s+)?(?:cena|historia|role\s*play|rp)|"
    r"\s+(?:de onde parou|do ponto (?:em )?que parou))?[ .!?]*$"
)


def scene_intent(text: str) -> str | None:
    normalized = "".join(c for c in unicodedata.normalize("NFKD", text.casefold())
                         if not unicodedata.combining(c))
    normalized = " ".join(normalized.split())
    if _START.search(normalized) or normalized.startswith(("modo cena:", "roleplay:")):
        return "start"
    return "continue" if _CONTINUE.fullmatch(normalized) else None


def scene_payload(request) -> dict | None:
    """Project only Core-authored scene data from a scoped messaging request."""
    metadata = request.metadata
    if (not request._fiction_authorized or request.speaker_id != "PERSON_BK" or request.target_id != "ENTITY_AMORA"
            or request.privacy_scope.value != "PERSONAL" or not request.remote_processing_allowed
            or not request.session_id or metadata.get("surface") != "platform_messaging"
            or metadata.get("platform") != "discord" or metadata.get("channel_type") != "dm"
            or metadata.get("cognitive_mode", "reply") != "reply"):
        return None
    scene = metadata.get(SCENE_KEY)
    if not isinstance(scene, dict) or scene.get("mode") != scene_intent(request.text):
        return None
    premise = scene.get("premise")
    end = scene.get("last_beat", "")
    if (scene.get("mode") not in {"start", "continue"} or not isinstance(premise, str)
            or not premise or len(premise) > 700 or not isinstance(end, str) or len(end) > 1100
            or (scene["mode"] == "continue" and not end)):
        return None
    return {"mode": scene["mode"], "premise": premise, "last_beat": end}
