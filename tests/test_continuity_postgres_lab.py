"""Native journal lab. Requires the explicitly marked disposable database."""
import json
import os
from contextlib import closing

import pytest

from amora.continuity.postgres import PostgresJournal, sql_commands
from amora.continuity.schema import VERSION
from amora.storage.postgres_runtime_connection import PostgresBackendCandidate, PostgresTargetPolicy
from amora.storage.postgres_runtime_registry import compiled_domain_registry
from amora.storage.postgres_runtime_synthetic_setup import prepare_disposable_core_v18
from test_continuity_local import ADMIN, MESSAGING, PREFIX, config, identifier, open_core, post, save_memory

ENDPOINT = os.environ.get("AMORA_CONTINUITY_PG_TEST_ENDPOINT")
pytestmark = pytest.mark.skipif(not ENDPOINT, reason="Dedicated disposable continuity PostgreSQL lab only")


@pytest.fixture
def journal(config, monkeypatch):
    postgres = PostgresJournal(ENDPOINT)
    monkeypatch.setenv("AMORA_CONTINUITY_LOCAL_V1", "1")
    monkeypatch.setenv("AMORA_CONTINUITY_JOURNAL_POSTGRES_LAB", "1")
    monkeypatch.setenv("AMORA_CONTINUITY_JOURNAL_ENDPOINT", ENDPOINT)
    with postgres.connect(write=True) as db:
        db.execute("DROP SCHEMA IF EXISTS amora_continuity CASCADE")
    try:
        yield postgres
    finally:
        with postgres.connect(write=True) as db:
            db.execute("DROP SCHEMA IF EXISTS amora_continuity CASCADE")


@pytest.fixture(params=["sqlite", "postgres"])
def core_storage(request, journal):
    if request.param == "sqlite":
        yield None
        return
    import psycopg

    def connect():
        return psycopg.connect(host="127.0.0.1", hostaddr="127.0.0.1", port=journal.port,
                               dbname="amora_pg_synthetic", user="amora_ci", password="synthetic_only",
                               sslmode="disable", options="", connect_timeout=5, autocommit=True)

    with journal.connect():
        pass  # Validate the disposable marker before touching the Core fixture schema.
    with closing(connect()) as manager:
        prepare_disposable_core_v18(manager)
        backend = PostgresBackendCandidate(connect, compiled_domain_registry(),
                                           target=PostgresTargetPolicy(port=journal.port))
        try:
            yield backend
        finally:
            assert backend.opened_connections == 0
            manager.execute("DROP SCHEMA amora_pg_v18_lab CASCADE")


def test_native_fresh_scope_replay_retcon_restart_and_off(journal, config, monkeypatch, core_storage):
    campaign, actor, other, person, clue_a, clue_b, correction = (identifier(i) for i in range(201, 208))
    root = f"{PREFIX}/campaigns/{campaign}"
    path = f"{root}/characters/{actor}"
    with monkeypatch.context() as disabled:
        disabled.setenv("AMORA_CONTINUITY_LOCAL_V1", "0")
        core, client = open_core(storage=core_storage)
        try:
            stored = post(client, "/v1/memory/remember", {
                "kind": "episodic", "owner_entity_id": "PERSON_BK",
                "content": "Meu vizinho Rui cuidava de um viveiro.",
                "privacy_scope": "PERSONAL", "audience": ["PERSON_BK", "ENTITY_AMORA"],
                "remote_processing_allowed": False,
                "provenance": {"kind": "user_assertion", "source": "fixture-legada",
                               "actor_id": "PERSON_BK", "session_id": "fixture-sessao-antiga"},
                "importance": 1, "novelty": 1, "future_consequence": 1, "goal_relevance": 1,
            })
            legacy = stored["memory"]["id"]
            original = core.memory.get(legacy)
            assert original.audience == {"PERSON_BK", "ENTITY_AMORA"}
            assert original.provenance.source == "fixture-legada"
            assert original.provenance.actor_id == "PERSON_BK"
            assert client.get(f"{PREFIX}/legacy/{legacy}", headers=ADMIN).status_code == 404
        finally:
            client.close()
            core.close()
    core, client = open_core(storage=core_storage)
    try:
        assert core.database.backend.capabilities.name == ("postgres-candidate" if core_storage else "sqlite")
        assert not (config / "continuity-v1.sqlite3").exists()
        assert post(client, f"{PREFIX}/campaigns", {"id": campaign, "title": "Vigília", "characters": [
            {"id": actor, "name": "Amora"}, {"id": other, "name": "Jo"}, {"id": person, "name": "Lia"},
        ]})["created"]
        common = {"subject": person, "kind": "observation"}
        first = dict(common, id=clue_a, scene="cais", text="Lia levava a caderneta.", audience=[actor, other])
        second = dict(common, id=clue_b, scene="refúgio", text="Lia devolveu a caderneta.", audience=[actor])
        recorded = post(client, f"{root}/evidence", first)
        assert post(client, f"{root}/evidence", first) == recorded
        assert client.post(f"{root}/evidence", headers=ADMIN, json=dict(first, text="Outra coisa.")).status_code == 409
        post(client, f"{root}/evidence", second)
        assert client.get(f"{path}/evidence", headers=MESSAGING).status_code == 403
        assert client.post(f"{root}/characters/{other}/open", headers=ADMIN, json={"ids": [clue_b]}).status_code == 404
        prior = core.memory.store.scan_ids("", 10)
        prior_records = {id_: core.memory.get(id_) for id_ in prior}
        assert prior_records[legacy] == original
        memory = save_memory(client, "Minha amiga Lia mora perto do cais.")
        assert post(client, f"{PREFIX}/legacy/rebuild")["processed"] == len(prior) + 1
        assert client.get(f"{PREFIX}/legacy/{memory}", headers=ADMIN).json()["indexed"]
        indexed = client.get(f"{PREFIX}/legacy/{legacy}", headers=ADMIN).json()
        assert indexed["memory_id"] == legacy and indexed["happened_at"] is None and indexed["indexed"]
    finally:
        client.close()
        core.close()

    core, client = open_core(storage=core_storage)
    try:
        assert core.memory.get(memory).content == "Minha amiga Lia mora perto do cais."
        assert {id_: core.memory.get(id_) for id_ in prior} == prior_records
        assert {item["id"] for item in client.get(f"{path}/evidence", headers=ADMIN).json()} == {clue_a, clue_b}
        replacement = dict(second, id=correction, kind="correction", parents=[clue_b],
                           text="Lia escondeu a caderneta.")
        revised = post(client, f"{root}/evidence", replacement)
        assert post(client, f"{root}/evidence", replacement) == revised
        assert client.post(f"{path}/open", headers=ADMIN, json={"ids": [clue_b]}).status_code == 404
        assert {item["id"] for item in client.get(f"{path}/evidence", headers=ADMIN).json()} == {clue_a, correction}
        state = post(client, f"{root}/control", {"scene": "refúgio", "role": "narrator", "paused": False,
                                                "expected_revision": 0})
        step = {"id": identifier(209), "expected_revision": state["revision"]}
        receipt = post(client, f"{root}/advance", step)
        assert post(client, f"{root}/advance", step) == receipt
        summary = f"{path}/compact/{identifier(210)}"
        assert client.put(summary, headers=ADMIN, json={"query": "O que você lembra?"}).status_code == 200
        assert client.get(summary, headers=ADMIN).status_code == 200
    finally:
        client.close()
        core.close()
    with journal.connect() as db:
        assert db.execute("SELECT count(*) FROM continuity_event").fetchone()[0] == 3
        assert db.execute("SELECT max(version) FROM continuity_schema").fetchone()[0] == VERSION
    with pytest.raises(RuntimeError, match="synthetic rollback"):
        with journal.connect(write=True) as db:
            db.execute("DELETE FROM continuity_audience WHERE campaign_id=?", (campaign,))
            raise RuntimeError("synthetic rollback")

    monkeypatch.setenv("AMORA_CONTINUITY_LOCAL_V1", "0")
    monkeypatch.setenv("AMORA_CONTINUITY_JOURNAL_ENDPOINT", "invalid-ignored-while-off")
    core, client = open_core(storage=core_storage)
    try:
        assert client.get(f"{root}/state", headers=ADMIN).status_code == 404
        assert client.get(f"/v1/memory/{memory}", headers=ADMIN).status_code == 200
    finally:
        client.close()
        core.close()
    monkeypatch.setenv("AMORA_CONTINUITY_LOCAL_V1", "1")
    monkeypatch.setenv("AMORA_CONTINUITY_JOURNAL_ENDPOINT", ENDPOINT)
    core, client = open_core(storage=core_storage)
    try:
        assert {item["id"] for item in client.get(f"{path}/evidence", headers=ADMIN).json()} == {clue_a, correction}
        assert core.memory.get(legacy) == original
    finally:
        client.close()
        core.close()


@pytest.mark.parametrize("starting_version", [4, 5])
def test_native_upgrade_backfills_audience_without_widening(journal, core_storage, starting_version, monkeypatch):
    campaign, actor, other, event = (identifier(i) for i in range(221, 225))
    with journal.connect(write=True, bootstrap=True) as db:
        db.execute("CREATE TABLE continuity_schema(version INTEGER PRIMARY KEY)")
        for version in range(1, 5):
            for sql in sql_commands(version):
                db.execute(sql)
            db.execute("INSERT INTO continuity_schema VALUES (?)", (version,))
        db.execute("INSERT INTO continuity_campaign VALUES (?,?,?)", (campaign, "Legado", "2026-11-01"))
        for id_ in (actor, other):
            db.execute("INSERT INTO continuity_character VALUES (?,?,?,?)", (id_, campaign, "Amora", 0))
        db.execute("INSERT INTO continuity_event VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (
            campaign, event, "porto", actor, "observation", "A luz acendeu.", None,
            "2026-11-01T00:00:00+00:00", "2026-11-01T00:00:00+00:00", json.dumps([actor]), "[]", 0,
        ))
        # Step UUID order is unrelated to occurrence.
        for number, revision in ((299, 1), (298, 2)):
            step_id = identifier(number)
            db.execute("INSERT INTO continuity_step VALUES (?,?,?)", (
                campaign, step_id, json.dumps({"result": {"state": {"revision": revision}}}),
            ))
            db.execute("INSERT INTO continuity_decision VALUES (?,?,?,?,?)", (
                campaign, identifier(number + 10), identifier(250), step_id, "{}",
            ))
        if starting_version == 5:
            for sql in sql_commands(5):
                db.execute(sql)
            db.execute("INSERT INTO continuity_schema VALUES (5)")
    from psycopg.errors import DivisionByZero
    from amora.continuity import postgres

    with monkeypatch.context() as failing:
        failing.setattr(postgres, "sql_commands", lambda version:
                        [*sql_commands(version), "SELECT 1/0"] if version == VERSION else sql_commands(version))
        with pytest.raises(DivisionByZero):
            journal.migrate()
    with journal.connect() as db:
        assert db.execute("SELECT max(version) FROM continuity_schema").fetchone()[0] == starting_version
        assert db.execute("SELECT id FROM continuity_event").fetchone()[0] == event
    core, client = open_core(storage=core_storage)
    try:
        root = f"{PREFIX}/campaigns/{campaign}/characters"
        found, = client.get(f"{root}/{actor}/evidence", headers=ADMIN).json()
        assert found["id"] == event and found["happened_at"] is None and not found["world_visible"]
        assert client.get(f"{root}/{other}/evidence", headers=ADMIN).json() == []
        with journal.connect() as db:
            ordered = [row[0] for row in db.execute("SELECT step_id FROM continuity_decision ORDER BY ordinal")]
            assert ordered == [identifier(299), identifier(298)]
    finally:
        client.close()
        core.close()


def test_native_web_causal_prose_round_trip(journal, config, monkeypatch, core_storage):
    from test_continuity_web_advanced import exercise_causal_prose

    monkeypatch.setenv("AMORA_CONTINUITY_WEB_V1", "1")
    monkeypatch.setenv("AMORA_CONTINUITY_PROVIDER_V1", "1")
    monkeypatch.setenv("AMORA_SECRET_INFERWAY_API_KEY", "offline-synthetic")
    exercise_causal_prose(monkeypatch, storage=core_storage)
    with journal.connect() as db:
        # The attested story stays in the native journal after revocation;
        # current character projections already withheld the old inference.
        assert db.execute("SELECT count(*) FROM continuity_inference").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM continuity_event").fetchone()[0] == 12
        assert db.execute("SELECT count(*) FROM continuity_narration").fetchone()[0] == 4


def test_native_web_separate_threat_and_revision(journal, monkeypatch, core_storage):
    from test_continuity_acceptance import THREAT_FORMS, exercise_separate_threat

    monkeypatch.setenv("AMORA_CONTINUITY_WEB_V1", "1")
    monkeypatch.setenv("AMORA_CONTINUITY_PROVIDER_V1", "1")
    monkeypatch.setenv("AMORA_SECRET_INFERWAY_API_KEY", "offline-synthetic")
    exercise_separate_threat(monkeypatch, "correction", THREAT_FORMS[1], storage=core_storage)
    with journal.connect() as db:
        assert db.execute("SELECT count(*) FROM continuity_event").fetchone()[0] == 4
        assert db.execute("SELECT count(*) FROM continuity_inference").fetchone()[0] == 1
