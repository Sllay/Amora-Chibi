"""Bounded, in-memory export of explicit fiction in one RPG campaign.

The replay/feed and prompt windows are independent of this archive. Never dump the
Campaign object: character cards may carry imported owner-only reference text.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from fastapi import HTTPException

HISTORY_ROWS = 2_000
HISTORY_BYTES = 512 * 1024
# A turn may have a master entry and two actors with up to three entries each.
# The actor/director adapters limit the total generated text to 2*460 + 260 chars.
_AUTO_ROWS = 7
_AUTO_BYTES = (2 * 460 + 260) * 4
_TURN_FIELDS = ("id", "speaker_id", "name", "kind", "text", "origin", "scene_id", "location_id")
_ARCHIVE_FIELDS = (*_TURN_FIELDS, "_location", "_scene_witnesses")


def _select(row: dict, fields: tuple[str, ...]) -> dict:
    return {key: row[key] for key in fields if key in row}


@dataclass
class TableArchive:
    rows: list[dict] = field(default_factory=list)
    text_bytes: int = 0

    def require_room(self, *, rows: int, nbytes: int) -> None:
        if len(self.rows) + rows > HISTORY_ROWS or self.text_bytes + nbytes > HISTORY_BYTES:
            raise HTTPException(409, "RPG_TABLE_HISTORY_FULL")

    def reserve_turn(self, *, text: str, automated: bool) -> None:
        """Reject at the round boundary rather than dropping part of the story."""
        self.require_room(
            rows=_AUTO_ROWS if automated else 1,
            nbytes=len(text.encode("utf-8")) + (_AUTO_BYTES if automated else 0),
        )

    def record(self, row: dict) -> None:
        size = len(row["text"].encode("utf-8"))
        self.require_room(rows=1, nbytes=size)
        projected = _select(row, _ARCHIVE_FIELDS)
        if "location_id" not in projected and row.get("_location") is not None:
            projected["location_id"] = row["_location"]
        self.rows.append(projected)
        self.text_bytes += size


def export_campaign(campaign: Any) -> dict:
    scenes = getattr(getattr(campaign, "world", None), "scenes", {}) or {}
    return {
        "schema_version": 1,
        "campaign": {"id": campaign.id, "name": campaign.name},
        "characters": [_select(actor, ("id", "name")) for actor in campaign.characters.values()],
        "places": [_select(place, ("id", "name")) for place in campaign.places.values()],
        "scenes": [_select(scene, ("id", "name", "location_id")) for scene in scenes.values()],
        "transcript": [_select(row, _TURN_FIELDS) for row in campaign.archive.rows],
    }
