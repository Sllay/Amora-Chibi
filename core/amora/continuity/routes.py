"""Local operator API for the optional continuity journal."""
from functools import wraps
import os
from uuid import UUID

from fastapi import Depends, HTTPException, Request, Response

from .models import Campaign, Evidence
from .store import Conflict, ContinuityStore, Missing


def register_continuity_routes(app, core, require_auth):
    if (os.getenv("AMORA_CONTINUITY_LOCAL_V1") != "1"
            or os.getenv("AMORA_MODE", "local") != "local"):
        return
    backend = core.database.backend
    if backend.capabilities.name not in {"sqlite", "postgres-candidate"}:
        return
    postgres = None
    if os.getenv("AMORA_CONTINUITY_JOURNAL_POSTGRES_LAB") == "1":
        from .postgres import PostgresJournal
        postgres = PostgresJournal(os.getenv("AMORA_CONTINUITY_JOURNAL_ENDPOINT", ""))
    if backend.capabilities.name == "postgres-candidate":
        from amora.storage.postgres_runtime_connection import PostgresBackendCandidate, PostgresTargetPolicy

        candidate = getattr(backend, "delegate", backend)
        if (postgres is None or not isinstance(candidate, PostgresBackendCandidate)
                or not candidate.matches_target(PostgresTargetPolicy(port=postgres.port))):
            return
    store = ContinuityStore(core.paths.home / "continuity-v1.sqlite3", core, postgres=postgres)

    def require_operator(request: Request, response: Response):
        response.headers["Cache-Control"] = "no-store"
        if getattr(request.state, "security_role", None) != "admin":
            raise HTTPException(403, "CONTINUITY_OPERATOR_REQUIRED")
        # A bearer credential alone does not expose this local lab surface
        # through a forwarding proxy.
        if request.client is None or request.client.host not in {"127.0.0.1", "::1"}:
            raise HTTPException(403, "CONTINUITY_LOOPBACK_REQUIRED")

    def command(fn):
        @wraps(fn)
        def handle(*args, **kwargs):
            try:
                return fn(*args, **kwargs)
            except Conflict as exc:
                raise HTTPException(409, str(exc)) from None
            except Missing as exc:
                raise HTTPException(404, str(exc)) from None
        return handle

    auth = [Depends(require_auth), Depends(require_operator)]
    prefix = "/v1/continuity"

    @app.post(prefix + "/campaigns", dependencies=auth)
    @command
    def create_campaign(payload: Campaign):
        return {"id": payload.id, "created": store.create_campaign(payload)}

    @app.post(prefix + "/campaigns/{campaign_id}/evidence", dependencies=auth)
    @command
    def add_evidence(campaign_id: UUID, payload: Evidence):
        return store.add(str(campaign_id), payload)

    @app.get(prefix + "/campaigns/{campaign_id}/characters/{character_id}/evidence", dependencies=auth)
    @command
    def read_evidence(campaign_id: UUID, character_id: UUID):
        return store.inspect(str(campaign_id), str(character_id), 24)

    @app.post(prefix + "/legacy/rebuild", dependencies=auth)
    @command
    def rebuild(after: UUID | None = None, limit: int = 24):
        if not 1 <= limit <= 100:
            raise HTTPException(422, "CONTINUITY_BATCH_LIMIT")
        return store.refresh_legacy(str(after) if after else "", limit)

    @app.get(prefix + "/legacy/{memory_id}", dependencies=auth)
    @command
    def inspect_legacy(memory_id: UUID):
        return store.legacy(str(memory_id))

    from .models import OpenEvidence, Recall
    from .causality import natural_answer
    from .selection import GroundedReply, Selector, context_for, policy, prompt_for
    import asyncio
    from time import perf_counter
    from uuid import uuid4

    selector = Selector(store)

    @app.post(prefix + "/campaigns/{campaign_id}/characters/{character_id}/open", dependencies=auth)
    @command
    def open_evidence(campaign_id: UUID, character_id: UUID, payload: OpenEvidence):
        return selector.open(str(campaign_id), str(character_id), payload.ids)

    @app.post(prefix + "/campaigns/{campaign_id}/characters/{character_id}/recall", dependencies=auth)
    async def recall(campaign_id: UUID, character_id: UUID, payload: Recall):
        started = perf_counter()
        campaign, character = str(campaign_id), str(character_id)
        remote = payload.provider is not None
        if remote and (os.getenv("AMORA_CONTINUITY_PROVIDER_V1") != "1"
                       or not payload.allow_processing or not policy(payload.query, campaign)):
            raise HTTPException(403, "CONTINUITY_PROVIDER_DENIED")
        try:
            selection = await asyncio.to_thread(selector.select, campaign, character, payload, remote=remote)
        except Missing as exc:
            raise HTTPException(404, str(exc)) from None
        result = {"state": selection.state, "catalog": selection.catalog()}
        if not remote or not selection.records:
            reply = None if not remote else ("Qual pessoa ou situação você quer retomar?"
                    if selection.state == "ambiguous_subject" else "Em qual cena devo procurar?")
            return {**result, "reply": reply, "selection_ms": round((perf_counter() - started) * 1000)}
        provider = core.cognition._providers.get(payload.provider)
        context = context_for(payload.query, character, selection, uuid4(), core.clock.now())
        context._continuity_evidence["compact_realization"] = True
        context.dialogue_plan["response_moves"] = ["select_evidence"]
        try:
            _, metrics = prompt_for(context)
        except ValueError:
            raise HTTPException(422, "CONTINUITY_CONTEXT_BUDGET") from None
        selection_ms = round((perf_counter() - started) * 1000)
        selector_state = "unavailable"
        if selection.causal.state != "insufficient":
            selector_state = "not_needed"
        elif provider is not None and provider.descriptor.available and hasattr(provider, "realize"):
            try:
                async with asyncio.timeout(12):
                    raw = await provider.realize(context)
                GroundedReply.source_ids(raw, selection.records)
                selector_state = "valid"
            except Exception:
                selector_state = "invalid_or_unavailable"
        try:
            latest = await asyncio.to_thread(selector.select, campaign, character, payload, remote=True)
            if latest != selection:
                raise HTTPException(409, "CONTINUITY_EVIDENCE_CHANGED")
        except Missing:
            raise HTTPException(409, "CONTINUITY_EVIDENCE_CHANGED") from None
        reply = natural_answer(latest.causal)
        return {**result, "reply": reply, "provider_selection": selector_state,
                "budget": metrics, "selection_ms": selection_ms,
                "total_ms": round((perf_counter() - started) * 1000)}

    from .models import Control, Rule, Step
    from .play import Play

    play = Play(store)
    from .narration import FictionTurn
    app.state.continuity_fiction = fiction = FictionTurn(store, play)
    play_path = prefix + "/campaigns/{campaign_id}"

    @app.get(play_path + "/state", dependencies=auth)
    @command
    def campaign_state(campaign_id: UUID):
        return play.state(str(campaign_id))

    @app.post(play_path + "/control", dependencies=auth)
    @command
    def campaign_control(campaign_id: UUID, payload: Control):
        return play.control(str(campaign_id), payload)

    @app.post(play_path + "/rules", dependencies=auth)
    @command
    def campaign_rule(campaign_id: UUID, payload: Rule):
        return play.add_rule(str(campaign_id), payload)

    @app.post(play_path + "/advance", dependencies=auth)
    @command
    def campaign_advance(campaign_id: UUID, payload: Step):
        return play.advance(str(campaign_id), payload)

    @app.post(play_path + "/act", dependencies=auth)
    @command
    def campaign_act(campaign_id: UUID, payload: Evidence):
        if payload.kind not in {"report", "observation", "question", "hypothesis"}:
            raise HTTPException(422, "CAMPAIGN_ACTION_KIND")
        return play.play_turn(str(campaign_id), payload)

    @app.get(play_path + "/world", dependencies=auth)
    @command
    def campaign_world(campaign_id: UUID):
        return play.scene_view(str(campaign_id))

    @app.get(play_path + "/characters/{character_id}/decisions", dependencies=auth)
    @command
    def campaign_decisions(campaign_id: UUID, character_id: UUID):
        return play.decisions(str(campaign_id), str(character_id))

    from .compact import Compactor
    from .models import Compact

    compactor = Compactor(store, selector)
    compact_path = play_path + "/characters/{character_id}/compact/{snapshot_id}"

    @app.put(compact_path, dependencies=auth)
    @command
    def compact(campaign_id: UUID, character_id: UUID, snapshot_id: UUID, payload: Compact):
        return compactor.create(str(campaign_id), str(character_id), str(snapshot_id), payload.query)

    @app.get(compact_path, dependencies=auth)
    @command
    def read_compact(campaign_id: UUID, character_id: UUID, snapshot_id: UUID):
        return compactor.read(str(campaign_id), str(character_id), str(snapshot_id))

    @app.delete(compact_path, dependencies=auth)
    @command
    def discard_compact(campaign_id: UUID, character_id: UUID, snapshot_id: UUID):
        return {"discarded": compactor.discard(str(campaign_id), str(character_id), str(snapshot_id))}


    @app.post(play_path + "/characters/{character_id}/drafts/{draft_id}/accept", dependencies=auth)
    @command
    def accept_draft(campaign_id: UUID, character_id: UUID, draft_id: UUID):
        return fiction.accept(str(campaign_id), str(character_id), str(draft_id))

    @app.get(play_path + "/characters/{character_id}/inferred-attitudes", dependencies=auth)
    @command
    def inferred_attitudes(campaign_id: UUID, character_id: UUID):
        return fiction.inferred_attitudes(str(campaign_id), str(character_id))
