from __future__ import annotations

from fastapi.testclient import TestClient

from amora.api import create_api
from amora.app import AmoraCore
from amora.identity import BindingTrust, PlatformIdentityBinding, PlatformKind
from amora.messaging import MessagingPlatform
from amora.time import SimulatedClock


def _bind(core: AmoraCore, entity_id: str, actor_id: str) -> None:
    core.profiles.upsert_binding(
        PlatformIdentityBinding(
            platform=PlatformKind.DISCORD,
            identifier_type="discord_user_id",
            external_actor_id=actor_id,
            entity_id=entity_id,
            account_scope="primary",
            trust=BindingTrust.OPERATOR_VERIFIED,
            confidence=1.0,
        )
    )


def _payload(actor_id: str, action: str) -> dict[str, object]:
    return {
        "platform": "discord",
        "account_scope": "primary",
        "action": action,
        "sender_identifiers": [
            {
                "identifier_type": "discord_user_id",
                "external_actor_id": actor_id,
                "confidence": 1.0,
            }
        ],
    }


def test_worker_presence_control_resolves_canonical_person_and_never_grants_authority(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("AMORA_HOME", str(tmp_path / ".amora"))
    monkeypatch.setenv("AMORA_MESSAGING_SERVICE_TOKEN", "m" * 48)
    core = AmoraCore.bootstrap(clock=SimulatedClock())
    try:
        _bind(core, "PERSON_BK", "111111111111111111")
        _bind(core, "PERSON_LUCAS", "222222222222222222")
        headers = {"Authorization": "Bearer " + "m" * 48}
        with TestClient(create_api(core)) as client:
            allowed = client.post(
                "/v1/messaging/worker/presence-control",
                headers=headers,
                json=_payload("111111111111111111", "connect"),
            )
            assert allowed.status_code == 200, allowed.text
            assert allowed.json()["authorized"] is True
            assert allowed.json()["executed"] is True
            assert allowed.json()["speaker_entity_id"] == "PERSON_BK"
            assert core.platform_presence.snapshot(MessagingPlatform.DISCORD).desired_connected is True

            denied = client.post(
                "/v1/messaging/worker/presence-control",
                headers=headers,
                json=_payload("222222222222222222", "disconnect"),
            )
            assert denied.status_code == 200, denied.text
            assert denied.json()["authorized"] is False
            assert denied.json()["executed"] is False
            assert denied.json()["speaker_entity_id"] == "PERSON_LUCAS"
            assert core.platform_presence.snapshot(MessagingPlatform.DISCORD).desired_connected is True

            unknown = client.post(
                "/v1/messaging/worker/presence-control",
                headers=headers,
                json=_payload("999999999999999999", "disconnect"),
            )
            assert unknown.status_code == 200
            assert unknown.json()["authorized"] is False
            assert unknown.json()["speaker_entity_id"] is None

            # Service credential remains transport-only and cannot grant itself capability.
            assert client.put(
                "/v1/operator/messaging/presence-authority/PERSON_LUCAS",
                headers=headers,
                json={"enabled": True, "confirm": True},
            ).status_code == 403
    finally:
        core.close()


def test_voice_pilot_verification_rejects_untrusted_bindings_and_non_owner(tmp_path, monkeypatch):
    monkeypatch.setenv("AMORA_HOME", str(tmp_path / ".amora"))
    monkeypatch.setenv("AMORA_MESSAGING_SERVICE_TOKEN", "m" * 48)
    core = AmoraCore.bootstrap(clock=SimulatedClock())
    try:
        verified, observed, nonowner = "111111111111111111", "222222222222222222", "333333333333333333"
        _bind(core, "PERSON_BK", verified)
        _bind(core, "PERSON_LUCAS", nonowner)
        core.profiles.upsert_binding(PlatformIdentityBinding(
            platform=PlatformKind.DISCORD, identifier_type="discord_user_id",
            external_actor_id=observed, entity_id="PERSON_BK", account_scope="primary",
            trust=BindingTrust.OBSERVED, confidence=0.8,
        ))
        route = "/v1/messaging/worker/presence-control"
        headers = {"Authorization": "Bearer " + "m" * 48}
        with TestClient(create_api(core)) as client:
            verify = lambda actor, action="status", **kwargs: client.post(
                route, headers=headers,
                json={**_payload(actor, action), "verify_discord_owner": True, **kwargs},
            )
            assert verify(verified).json() == {"verified_discord_owner": True}
            assert verify(observed).json() == {"verified_discord_owner": False}
            assert verify(nonowner).json() == {"verified_discord_owner": False}
            assert verify(verified, "connect").json() == {"verified_discord_owner": False}
            assert verify(verified, account_scope="other").json() == {"verified_discord_owner": False}
            assert verify(verified, sender_identifiers=_payload(verified, "status")["sender_identifiers"] * 2).json() == {
                "verified_discord_owner": False,
            }
            assert core.platform_presence.snapshot(MessagingPlatform.DISCORD).desired_connected is False
    finally:
        core.close()


def test_fixed_call_probe_is_disabled_and_checks_worker_owner_and_exact_voice_target(tmp_path, monkeypatch):
    import io
    import wave

    from amora.messaging import voice_probe_routes

    monkeypatch.setenv("AMORA_HOME", str(tmp_path / ".amora"))
    monkeypatch.setenv("AMORA_MESSAGING_SERVICE_TOKEN", "m" * 48)
    core = AmoraCore.bootstrap(clock=SimulatedClock())
    owner, guild, channel = "111111111111111111", "222222222222222222", "333333333333333333"
    _bind(core, "PERSON_BK", owner)
    wav = io.BytesIO()
    with wave.open(wav, "wb") as stream:
        stream.setparams((1, 2, 16000, 0, "NONE", ""))
        stream.writeframes(b"\0" * 320)
    observed = []

    def render(item, _secrets, **limits):
        observed.append((item.text, limits))
        return wav.getvalue()

    monkeypatch.setattr(voice_probe_routes.discord_voice, "render_attachment", render)
    try:
        route = "/v1/messaging/worker/discord-call-probe"
        headers = {"Authorization": "Bearer " + "m" * 48}
        payload = {"actor_id": owner, "guild_id": guild, "channel_id": channel, "account_scope": "primary"}
        with TestClient(create_api(core)) as client:
            assert client.post(route, headers=headers, json=payload).status_code == 403
            for key, value in {
                "DISCORD_TEST_GUILD_ID": guild,
                "AMORA_DISCORD_VOICE_PILOT_ENABLED": "1",
                "AMORA_DISCORD_VOICE_PILOT_PLAYBACK_ENABLED": "1",
                "AMORA_DISCORD_VOICE_PILOT_GUILD_ID": guild,
                "AMORA_DISCORD_VOICE_PILOT_CHANNEL_ID": channel,
                "AMORA_DISCORD_VOICE_PILOT_OWNER_ID": owner,
            }.items():
                monkeypatch.setenv(key, value)
            assert client.post(route, json=payload).status_code in (401, 403)
            for bad in ({"actor_id": channel}, {"channel_id": guild}, {"account_scope": "other"}):
                assert client.post(route, headers=headers, json={**payload, **bad}).status_code == 403
            assert client.post(route, headers=headers, json={**payload, "text": "arbitrary"}).status_code == 422
            assert observed == []
            response = client.post(route, headers=headers, json=payload)
            assert response.status_code == 200, response.text
            assert response.content == wav.getvalue()
            assert response.headers["cache-control"] == "no-store"
            assert observed == [(voice_probe_routes.FIXED_LINE, {"max_bytes": 768 * 1024, "max_seconds": 8})]
            assert client.post(route, headers=headers, json=payload).status_code == 429
    finally:
        core.close()
