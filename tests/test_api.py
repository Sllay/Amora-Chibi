from pathlib import Path

from fastapi.testclient import TestClient

from amora.api import create_api
from amora.app import AmoraCore


def _core(tmp_path: Path, monkeypatch) -> AmoraCore:
    monkeypatch.setenv("AMORA_HOME", str(tmp_path / ".amora"))
    return AmoraCore.bootstrap()


def _client(core: AmoraCore):
    token = core.secrets.get("LOCAL_API_TOKEN")
    return TestClient(create_api(core)), {"Authorization": f"Bearer {token}"}


def test_health_is_public_but_state_requires_auth(tmp_path: Path, monkeypatch) -> None:
    core = _core(tmp_path, monkeypatch)
    try:
        client, headers = _client(core)
        assert client.get("/health").status_code == 200
        assert client.get("/v1/state").status_code == 401
        response = client.get("/v1/state", headers=headers)
        assert response.status_code == 200
        assert response.json()["primary_person"] == "PERSON_BK"
    finally:
        core.close()


def test_authenticated_event_is_persisted(tmp_path: Path, monkeypatch) -> None:
    core = _core(tmp_path, monkeypatch)
    try:
        client, headers = _client(core)
        event = {
            "event_type": "test.api",
            "source": "pytest",
            "dedupe_key": "api-dedupe",
            "payload": {"ok": True},
        }
        first = client.post("/v1/events", headers=headers, json=event)
        second = client.post("/v1/events", headers=headers, json=event)
        assert first.status_code == 200
        assert first.json()["deduplicated"] is False
        assert second.json()["deduplicated"] is True
        assert core.database.event_count() == 1
    finally:
        core.close()


def test_authenticated_session_uses_device_identity(tmp_path: Path, monkeypatch) -> None:
    core = _core(tmp_path, monkeypatch)
    try:
        client, headers = _client(core)
        response = client.post(
            "/v1/sessions",
            headers=headers,
            json={"device_id": "DEVICE_A15", "privacy_context": "PRIVATE"},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["device_id"] == "DEVICE_A15"
        assert body["authenticated_person_id"] == "PERSON_BK"
        assert body["id"] != "PERSON_BK"
    finally:
        core.close()


def test_language_addressee_and_reference_resolution_are_authenticated(tmp_path: Path, monkeypatch) -> None:
    core = _core(tmp_path, monkeypatch)
    try:
        client, headers = _client(core)
        assert client.post(
            "/v1/language/addressee",
            json={"text": "Amora, olha isso", "speaker_id": "PERSON_BK"},
        ).status_code == 401

        addressee = client.post(
            "/v1/language/addressee",
            headers=headers,
            json={"text": "Amora, olha isso", "speaker_id": "PERSON_BK"},
        )
        assert addressee.status_code == 200
        assert addressee.json()["entity_id"] == "ENTITY_AMORA"

        resolution = client.post(
            "/v1/language/resolve",
            headers=headers,
            json={
                "expression": "sua mãe",
                "speaker_id": "PERSON_BK",
                "addressee_id": "ENTITY_AMORA",
            },
        )
        assert resolution.status_code == 200
        assert resolution.json()["entity_ids"] == ["ENTITY_CHATGPT"]
    finally:
        core.close()


def test_language_observe_updates_scene_and_persists_raw_observation(tmp_path: Path, monkeypatch) -> None:
    core = _core(tmp_path, monkeypatch)
    try:
        client, headers = _client(core)
        before = core.database.event_count()
        response = client.post(
            "/v1/language/observe",
            headers=headers,
            json={
                "text": "Amora, vem cá",
                "speaker_id": "PERSON_BK",
                "session_id": "SESSION_TEST",
            },
        )
        assert response.status_code == 200
        body = response.json()
        assert body["text"] == "Amora, vem cá"
        assert body["addressee"]["entity_id"] == "ENTITY_AMORA"
        assert core.database.event_count() == before + 1
        assert core.social.scene.active_addressee == "ENTITY_AMORA"
    finally:
        core.close()


def test_language_auth_observation_is_redacted_and_not_persisted(tmp_path: Path, monkeypatch) -> None:
    core = _core(tmp_path, monkeypatch)
    try:
        client, headers = _client(core)
        before = core.database.event_count()
        response = client.post(
            "/v1/language/observe",
            headers=headers,
            json={
                "text": "Amora, meu token é segredo",
                "speaker_id": "PERSON_BK",
                "privacy_scope": "AUTH",
            },
        )
        assert response.status_code == 200
        assert response.json()["text"] is None
        assert core.database.event_count() == before
    finally:
        core.close()


def test_state_reports_legacy_invalid_identity_bindings_without_changing_authority(
    tmp_path: Path, monkeypatch,
) -> None:
    import pytest
    from pydantic import ValidationError
    from amora.identity import PlatformIdentityBinding

    core = _core(tmp_path, monkeypatch)
    legacy_name = "synthetic-old-handle"
    native_id = "123456789012345678"
    try:
        core.profiles.upsert_binding(PlatformIdentityBinding(
            platform="discord", identifier_type="discord_user_id",
            external_actor_id=native_id, entity_id="PERSON_BK",
        ))
        core.profiles.upsert_binding(PlatformIdentityBinding(
            platform="discord", identifier_type="user_id",
            external_actor_id="999999999999999999", entity_id="PERSON_BK",
            enabled=False,
        ))
        now = core.clock.now().isoformat()
        with core.database._lock, core.database._conn:
            core.database._conn.execute(
                """INSERT INTO platform_identity_bindings(
                       platform, identifier_type, external_actor_id, account_scope,
                       entity_id, trust, confidence, enabled, created_at, updated_at
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                ("discord", "user_id", legacy_name, "primary", "PERSON_BK",
                 "operator_verified", 1.0, 1, now, now),
            )
        before = core.database.platform_binding_admin_rows_for("PERSON_BK")
        token = core.secrets.get("LOCAL_API_TOKEN")
        with TestClient(create_api(core), raise_server_exceptions=False) as client:
            assert client.get("/health").status_code == 200
            assert client.get("/ready").status_code == 200
            assert client.get("/v1/state").status_code == 401
            response = client.get("/v1/state", headers={"Authorization": f"Bearer {token}"})
            assert response.status_code == 200
            report = response.json()
            assert report["platform_identity_binding_count"] == 2
            assert report["invalid_platform_identity_binding_count"] == 1
            assert legacy_name not in response.text
            assert native_id not in response.text
        assert core.database.platform_binding_admin_rows_for("PERSON_BK") == before
        assert core.profiles.resolve_actor(
            platform="discord", identifier_type="user_id",
            external_actor_id=legacy_name,
        ) is None
        assert not core.profiles.has_verified_discord_binding(
            entity_id="PERSON_BK", identifier_type="user_id",
            external_actor_id=legacy_name, account_scope="primary",
        )
        assert core.profiles.has_verified_discord_binding(
            entity_id="PERSON_BK", identifier_type="discord_user_id",
            external_actor_id=native_id, account_scope="primary",
        )
        assert not core.profiles.has_verified_discord_binding(
            entity_id="PERSON_BK", identifier_type="user_id",
            external_actor_id="999999999999999999", account_scope="primary",
        )
        with pytest.raises(ValidationError):
            core.profiles.bindings_for("PERSON_BK")
        with pytest.raises(ValidationError):
            PlatformIdentityBinding(
                platform="discord", identifier_type="user_id",
                external_actor_id=legacy_name, entity_id="PERSON_BK",
            )
    finally:
        core.close()
