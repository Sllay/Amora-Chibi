"""Disabled staging playback probe: fixed synthetic text, never call audio."""
from __future__ import annotations

import asyncio
import io
import os
import re
from types import SimpleNamespace
import wave

from fastapi import Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from . import discord_voice
from .explicit_memory import OWNER_ENTITY_ID

FIXED_LINE = "Esta é uma mensagem de teste da Amora. Som, um, dois, três."
MAX_PROBE_BYTES = 768 * 1024
_SNOWFLAKE = re.compile(r"^[1-9][0-9]{16,19}$")


class PlaybackProbe(BaseModel):
    model_config = ConfigDict(extra="forbid")

    actor_id: str = Field(pattern=_SNOWFLAKE.pattern, max_length=20)
    guild_id: str = Field(pattern=_SNOWFLAKE.pattern, max_length=20)
    channel_id: str = Field(pattern=_SNOWFLAKE.pattern, max_length=20)
    account_scope: str = Field(min_length=1, max_length=96)


def register_voice_probe_route(app, core, require_auth):
    active: asyncio.Task[bytes] | None = None
    next_at = float("-inf")

    def allowed(payload: PlaybackProbe) -> bool:
        env = os.environ
        if (env.get("AMORA_DISCORD_VOICE_PILOT_ENABLED") != "1"
                or env.get("AMORA_DISCORD_VOICE_PILOT_PLAYBACK_ENABLED") != "1"
                or env.get("DISCORD_TEST_GUILD_ID") != payload.guild_id
                or env.get("AMORA_DISCORD_VOICE_PILOT_GUILD_ID") != payload.guild_id
                or env.get("AMORA_DISCORD_VOICE_PILOT_CHANNEL_ID") != payload.channel_id
                or env.get("AMORA_DISCORD_VOICE_PILOT_OWNER_ID") != payload.actor_id
                or payload.guild_id == payload.channel_id
                or any(int(s) >= 1 << 64 for s in (payload.actor_id, payload.guild_id, payload.channel_id))):
            return False
        actor = core.profiles.resolve_actor(
            platform="discord", identifier_type="discord_user_id",
            external_actor_id=payload.actor_id, account_scope=payload.account_scope,
        )
        return bool(actor and actor.id == OWNER_ENTITY_ID and core.profiles.can_control_platform_presence(OWNER_ENTITY_ID)
                    and core.profiles.has_verified_discord_binding(
                        entity_id=OWNER_ENTITY_ID, identifier_type="discord_user_id",
                        external_actor_id=payload.actor_id, account_scope=payload.account_scope))

    def render() -> bytes:
        item = SimpleNamespace(text=FIXED_LINE, created_at=core.clock.now())
        wav = discord_voice.render_attachment(item, core.secrets, max_bytes=MAX_PROBE_BYTES, max_seconds=8)
        if len(wav) > MAX_PROBE_BYTES:
            raise ValueError("DISCORD_CALL_PROBE_SIZE")
        with wave.open(io.BytesIO(wav), "rb") as audio:
            if not 0 < audio.getnframes() <= 8 * audio.getframerate():
                raise ValueError("DISCORD_CALL_PROBE_DURATION")
        return wav

    @app.post("/v1/messaging/worker/discord-call-probe", dependencies=[Depends(require_auth)])
    async def discord_call_probe(payload: PlaybackProbe, request: Request):
        nonlocal active, next_at
        if (getattr(request.state, "security_role", None) != "messaging"
                or not await asyncio.to_thread(allowed, payload)):
            raise HTTPException(status_code=403, detail="DISCORD_CALL_PROBE_DENIED")
        now = asyncio.get_running_loop().time()
        if now < next_at or (active is not None and not active.done()):
            raise HTTPException(status_code=429, detail="DISCORD_CALL_PROBE_BUSY")
        next_at = now + 60
        active = asyncio.create_task(asyncio.to_thread(render))
        active.add_done_callback(lambda task: None if task.cancelled() else task.exception())
        try:
            wav = await asyncio.wait_for(asyncio.shield(active), timeout=18)
        except Exception:
            raise HTTPException(status_code=503, detail="DISCORD_CALL_PROBE_UNAVAILABLE") from None
        if not await asyncio.to_thread(allowed, payload):
            raise HTTPException(status_code=403, detail="DISCORD_CALL_PROBE_DENIED")
        return Response(wav, media_type="audio/wav", headers={"Cache-Control": "no-store"})
