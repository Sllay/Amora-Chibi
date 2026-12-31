from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from amora import __version__
from amora.actions import ActionEngine, ActionStore
from amora.audio import EnergyVad, GroqWhisperSTT, SessionSpeakerTracker
from amora.autonomy import AutonomyEngine, AutonomyStore
from amora.avatar import AvatarEngine, AvatarStore
from amora.cognition import (
    CloudflareCognitiveProvider,
    CognitiveEngine,
    CognitiveStore,
    ContextCompiler,
    GeminiCognitiveProvider,
    GroqCognitiveProvider,
    NvidiaMistralLarge4ProductionProvider,
    OpenRouterCognitiveProvider,
)
from amora.cognition.providers_numes import NumesCognitiveProvider
from amora.cognition.providers_oneaiapikey import OneAIAPIKeyCognitiveProvider, oneai_owner_dm_enabled
from amora.cognition.providers_memory import GroqMemoryProvider
from amora.conversation import ConversationEngine, ConversationStore
from amora.emotion import EmotionEngine, EmotionStore
from amora.events import AsyncEventBus, PrivacyScope
from amora.identity import (
    DeviceIdentity,
    DeviceTrust,
    EntityRegistry,
    PeopleProfileCatalogStore,
    PersonProfileService,
    SessionService,
    build_initial_registry,
)
from amora.language import ACIRCompiler, LanguageSocialPipeline, PerspectiveResolver
from amora.memory import MemoryService, MemoryStore
from amora.messaging import (
    MessagingStore,
    PlatformMessagingService,
    PlatformPresenceController,
    SocialAttentionRouter,
)
from amora.models import ModelRouter, TaskClass
from amora.observability import configure_logging
from amora.operations import OperationMonitor
from amora.pairing import PairingManager
from amora.secrets import SecretStore
from amora.settings import RuntimePaths, ServerSettings
from amora.social import AddresseeEngine, SocialSceneTracker
from amora.storage import AmoraDatabase
from amora.storage.backend import StorageBackend, BootstrapBackend, backend_from_environment
from amora.storage.schema import LATEST_SCHEMA_VERSION
from amora.time import Clock, Scheduler, SystemClock
from amora.world import (
    PerspectiveConsolidator,
    RelationshipEvolutionService,
    SelfLayer,
    SelfModelService,
    WorldModelService,
    WorldStore,
)


_TRUE_VALUES = {"1", "true", "yes", "on"}


@dataclass(slots=True)
class AmoraCore:
    operations: OperationMonitor
    paths: RuntimePaths
    clock: Clock
    events: AsyncEventBus
    scheduler: Scheduler
    identities: EntityRegistry
    profiles: PersonProfileService
    sessions: SessionService
    secrets: SecretStore
    pairing: PairingManager
    database: AmoraDatabase
    memory: MemoryService
    world_store: WorldStore
    world: WorldModelService
    self_model: SelfModelService
    relationships: RelationshipEvolutionService
    perspective_consolidator: PerspectiveConsolidator
    emotion: EmotionEngine
    autonomy: AutonomyEngine
    cognition: CognitiveEngine
    conversation: ConversationEngine
    messaging_store: MessagingStore
    platform_presence: PlatformPresenceController
    messaging: PlatformMessagingService
    actions: ActionEngine
    avatar: AvatarEngine
    models: ModelRouter
    social: SocialSceneTracker
    addressee: AddresseeEngine
    perspective: PerspectiveResolver
    acir: ACIRCompiler
    language_social: LanguageSocialPipeline
    vad: EnergyVad
    stt: GroqWhisperSTT

    _closed: bool = field(default=False, init=False)

    @classmethod
    def bootstrap(cls, *, clock: Clock | None = None, storage: StorageBackend | None = None) -> "AmoraCore":
        tracked = BootstrapBackend(storage or backend_from_environment())
        try:
            core = cls._bootstrap(clock=clock, storage=tracked)
        except BaseException:
            tracked.finish(failed=True)
            raise
        tracked.finish()
        return core

    @classmethod
    def _bootstrap(cls, *, clock, storage):
        ServerSettings.from_environment().validate_persistence(remote=storage.capabilities.remote)
        paths = RuntimePaths.from_environment()
        paths.ensure()
        configure_logging(paths.logs)
        active_clock = clock or SystemClock()
        operations = OperationMonitor(active_clock)
        from amora.observability import remember_secret
        remember_secret(os.getenv("AMORA_VOICE_SERVICE_TOKEN"))
        remember_secret(os.getenv("AMORA_SECRET_LIBSQL_AUTH_TOKEN"))
        remember_secret(os.getenv("AMORA_MESSAGING_SERVICE_TOKEN"))
        secrets = SecretStore(paths.secrets)
        secrets.ensure_token("LOCAL_API_TOKEN")
        database = AmoraDatabase(paths.database, backend=storage)
        database.migrate()
        identities = database.load_registry()
        if identities is None:
            identities = build_initial_registry()
            database.save_registry(identities)

        people_catalog, people_fingerprint = PeopleProfileCatalogStore().load()
        profiles = PersonProfileService(
            store=database,
            identities=identities,
            clock=active_clock,
            persist_registry=database.save_registry,
        )
        profiles.apply_catalog(people_catalog, fingerprint=people_fingerprint)
        profiles.import_configured_private_bindings(
            default_path=paths.secrets / "identity_bindings.json"
        )

        sessions = SessionService(database, active_clock)
        if database.get_device("DEVICE_A15") is None:
            sessions.register_device(
                DeviceIdentity(
                    id="DEVICE_A15",
                    owner_person_id="PERSON_BK",
                    device_type="android_server",
                    trust_level=DeviceTrust.LOCAL_TRUSTED,
                    credential_ref="LOCAL_API_TOKEN",
                    capabilities={"core_client", "private_context"},
                    last_seen=active_clock.now(),
                )
            )
        events = AsyncEventBus(event_store=database)
        scheduler = Scheduler(active_clock)
        social = SocialSceneTracker()
        addressee = AddresseeEngine(identities)
        perspective = PerspectiveResolver(identities)
        if storage.capabilities.name == "postgres-candidate":
            # Candidate is explicitly injected, never environment-selected.
            # PostgreSQL memory must use atomic postings/BM25 instead of the
            # SQLite-only FTS5 DDL and JSON1 candidate retrieval.
            from amora.memory.postgres_store import PostgresMemoryStore
            memory_store_class = PostgresMemoryStore
        else:
            memory_store_class = MemoryStore
        memory = MemoryService(
            memory_store_class(paths.database, active_clock, identities, backend=storage),
            active_clock,
        )
        if storage.capabilities.name == "postgres-candidate":
            from amora.world.postgres_store import PostgresWorldStore
            world_store_class = PostgresWorldStore
        else:
            world_store_class = WorldStore
        world_store = world_store_class(paths.database, active_clock, backend=storage)
        world = WorldModelService(world_store, active_clock)
        self_model = SelfModelService(world_store, active_clock)
        self_model.ensure_core_identity()
        relationships = RelationshipEvolutionService(
            world_store,
            active_clock,
            identities,
            persist_registry=database.save_registry,
        )
        relationships.seed_registry_relationships()
        perspective_consolidator = PerspectiveConsolidator(world)
        if storage.capabilities.name == "postgres-candidate":
            from amora.emotion.postgres_store import PostgresEmotionStore
            emotion_store_class = PostgresEmotionStore
        else:
            emotion_store_class = EmotionStore
        emotion = EmotionEngine(
            emotion_store_class(paths.database, active_clock, backend=storage),
            active_clock,
            identities,
            events,
        )
        if storage.capabilities.name == "postgres-candidate":
            from amora.autonomy.postgres_store import PostgresAutonomyStore
            autonomy_store_class = PostgresAutonomyStore
        else:
            autonomy_store_class = AutonomyStore
        autonomy = AutonomyEngine(
            autonomy_store_class(paths.database, active_clock, backend=storage),
            active_clock,
            identities,
            emotion,
            world,
            events,
        )
        from amora.cognition.providers_inferway import InferwayCognitiveProvider
        inferway = InferwayCognitiveProvider(secrets)
        # A production operator may isolate the unverified Groq dialogue
        # fallback without deleting credentials or disabling unrelated STT,
        # vision or memory capabilities. If Inferway is missing, keep the
        # explicit order fail-closed rather than silently selecting Groq.
        block_groq_dialogue_fallback = _env_true("AMORA_BLOCK_GROQ_DIALOGUE_FALLBACK")
        models = ModelRouter(social_dialogue_order=(
            ("inferway", "gemini") if block_groq_dialogue_fallback
            else (("inferway", "groq", "gemini") if inferway.descriptor.available else ())
        ))
        if storage.capabilities.name == "postgres-candidate":
            from amora.cognition.postgres_store import PostgresCognitiveStore
            cognitive_store_class = PostgresCognitiveStore
        else:
            cognitive_store_class = CognitiveStore
        cognitive_store = cognitive_store_class(paths.database, active_clock, backend=storage)
        cognition = CognitiveEngine(
            cognitive_store,
            ContextCompiler(
                clock=active_clock,
                identities=identities,
                memory=memory,
                world=world,
                self_model=self_model,
                emotion=emotion,
                autonomy=autonomy,
                social=social,
                store=cognitive_store,
                family_authority_ids=profiles.family_authorities(),
            ),
            models,
            active_clock,
            events,
            operations=operations,
        )

        # Web research is durable evidence, not a world belief or social memory.
        # Reuse the already-active database and verified owner-DM boundaries.
        from amora.web_tools.workspace_store import WebWorkspaceStore
        cognition._owner_web_workspace_store = WebWorkspaceStore(database)

        if inferway.descriptor.available:
            cognition.register_provider(inferway)

        # Legacy preference when no Inferway credential is configured: Groq/Qwen for lower latency and shorter turns.
        # NVIDIA/Mistral remains opt-in via AMORA_SOCIAL_PRIMARY=mistral.
        # The Core/Amora V3 identity is independent of the selected provider.
        social_primary = os.getenv("AMORA_SOCIAL_PRIMARY", "groq").strip().casefold()
        if social_primary not in {"mistral", "groq", "numes"}:
            raise ValueError("AMORA_SOCIAL_PRIMARY must be 'mistral', 'groq' or 'numes'")
        if social_primary == "numes":
            numes_cognition = NumesCognitiveProvider(secrets)
            if numes_cognition.descriptor.available:
                cognition.register_provider(numes_cognition)
            public_oneai = _env_true("AMORA_ONEAIAPIKEY_PUBLIC_DIALOGUE")
            owner_oneai = oneai_owner_dm_enabled()
            if public_oneai or owner_oneai:
                oneai = OneAIAPIKeyCognitiveProvider(secrets, allow_public=public_oneai,
                                                     allow_owner_dm=owner_oneai)
                if oneai.descriptor.available:
                    cognition.register_provider(oneai)
        if social_primary == "mistral":
            mistral_cognition = NvidiaMistralLarge4ProductionProvider(secrets)
            if mistral_cognition.descriptor.available:
                cognition.register_provider(mistral_cognition)

        # Qwen is the explicitly agreed social second route for Numes.
        # The separate Groq memory model remains GPT-OSS (see below).
        groq_cognition = GroqCognitiveProvider(
            secrets, model="qwen/qwen3.8-27b" if social_primary == "numes" else None,
        )
        if groq_cognition.descriptor.available:
            memory_model = os.getenv("AMORA_GROQ_MEMORY_MODEL", "").strip()
            if social_primary == "numes":
                # After Numes, optional OneAIAPIKey is tried before
                # Groq/Qwen; all candidates still pass the same policy gates. This spoken-surface provider is distinct
                # from the GPT-OSS source-only memory specialist below.
                from dataclasses import replace
                groq_cognition.descriptor = replace(
                    groq_cognition.descriptor,
                    metadata={
                        **groq_cognition.descriptor.metadata,
                        "social_secondary_preference": True,
                    },
                )
            cognition.register_provider(groq_cognition)
            if memory_model:
                cognition.register_provider(GroqMemoryProvider(secrets, model=memory_model))

        cloudflare_cognition = CloudflareCognitiveProvider(secrets)
        cloudflare_zero_cost_confirmed = _env_true("AMORA_CLOUDFLARE_ZERO_COST_CONFIRMED")
        if cloudflare_cognition.descriptor.available and cloudflare_zero_cost_confirmed:
            cognition.register_provider(cloudflare_cognition)

        # Gemini remains an independent fallback. Groq registration may already
        # auto-discover it for backwards compatibility, so avoid duplication.
        gemini_cognition = GeminiCognitiveProvider(secrets)
        if gemini_cognition.descriptor.available and cognition.router.descriptor("gemini") is None:
            cognition.register_provider(gemini_cognition)

        # OpenRouter is intentionally registered only when the selected route is
        # explicitly free (`openrouter/free` or a :free model).
        openrouter_cognition = OpenRouterCognitiveProvider(secrets)
        if openrouter_cognition.descriptor.available:
            cognition.register_provider(openrouter_cognition)

        events.subscribe_bootstrap("cognition.action_suggested", autonomy.handle_cognitive_suggestion)
        if storage.capabilities.name == "postgres-candidate":
            from amora.conversation.postgres_store import PostgresConversationStore
            conversation_store_class = PostgresConversationStore
        else:
            conversation_store_class = ConversationStore
        conversation = ConversationEngine(
            conversation_store_class(paths.database, active_clock, backend=storage),
            active_clock,
            social,
            emotion,
            events,
            cognition=cognition,
        )
        if storage.capabilities.name == "postgres-candidate":
            from amora.messaging.postgres_store import PostgresMessagingStore
            messaging_store_class = PostgresMessagingStore
        else:
            messaging_store_class = MessagingStore
        messaging_store = messaging_store_class(database, active_clock)
        platform_presence = PlatformPresenceController(messaging_store, active_clock)
        from amora.messaging.incoming_vision import GroqIncomingImageVision, IncomingVisionCascade
        from amora.messaging.nvidia_incoming_vision import NvidiaMistralIncomingImageVision
        messaging = PlatformMessagingService(
            incoming_vision=IncomingVisionCascade(
                primary=GroqIncomingImageVision(secrets, quota=cognition._provider_quota),
                fallback=NvidiaMistralIncomingImageVision(secrets, quota=cognition._provider_quota),
            ),
            store=messaging_store,
            attention=SocialAttentionRouter(profiles=profiles, clock=active_clock),
            cognition=cognition,
            conversation=conversation,
            clock=active_clock,
        )
        avatar = AvatarEngine(
            AvatarStore(paths.database, paths.avatar_assets, active_clock, backend=storage),
            active_clock,
            emotion,
            conversation,
            social,
        )
        events.subscribe_bootstrap("action.semantic_request", conversation.handle_semantic_event)
        events.subscribe_bootstrap("action.semantic_request", avatar.handle_semantic_event)
        actions = ActionEngine(
            ActionStore(paths.database, active_clock, backend=storage),
            active_clock,
            autonomy,
            emotion,
            events,
            semantic_sink=conversation.handle_semantic_event,
        )
        actions.bus.operations = operations
        return cls(
            operations=operations,
            paths=paths,
            clock=active_clock,
            events=events,
            scheduler=scheduler,
            identities=identities,
            profiles=profiles,
            sessions=sessions,
            secrets=secrets,
            pairing=PairingManager(paths.cache / "pairing.json", active_clock),
            database=database,
            memory=memory,
            world_store=world_store,
            world=world,
            self_model=self_model,
            relationships=relationships,
            perspective_consolidator=perspective_consolidator,
            emotion=emotion,
            autonomy=autonomy,
            cognition=cognition,
            conversation=conversation,
            messaging_store=messaging_store,
            platform_presence=platform_presence,
            messaging=messaging,
            actions=actions,
            avatar=avatar,
            models=models,
            social=social,
            addressee=addressee,
            perspective=perspective,
            acir=ACIRCompiler(perspective),
            language_social=LanguageSocialPipeline(
                clock=active_clock,
                events=events,
                social=social,
                addressee=addressee,
            ),
            vad=EnergyVad(),
            stt=GroqWhisperSTT(secrets),
        )

    def create_speaker_tracker(self, session_id: str) -> SessionSpeakerTracker:
        return SessionSpeakerTracker(session_id)

    def health_report(self) -> dict[str, object]:
        bk = self.identities.resolve_alias("BK")
        integrity = self.database.integrity_check()
        core_identity = self.self_model.get(SelfLayer.CORE_IDENTITY, "entity_id")
        mood = self.emotion.current_mood()
        current_intention = self.autonomy.store.current_intention()
        autonomy_state = self.autonomy.state()
        drives = {item.drive.value: round(item.need, 6) for item in self.autonomy.current_drives()}
        conversation = self.conversation.state()
        cognition = self.cognition.state()
        avatar = self.avatar.health()
        cloudflare_configured = (
            self.secrets.get("CLOUDFLARE_API_TOKEN") is not None
            and self.secrets.get("CLOUDFLARE_ACCOUNT_ID") is not None
        )
        openrouter_provider = self.models.descriptor("openrouter")
        social_candidates = self.models.ranked_candidates(
            TaskClass.SOCIAL_DIALOGUE,
            privacy_scope=PrivacyScope.PERSONAL,
            remote_processing_allowed=True,
            require_structured_output=True,
        )
        return {
            "status": "ok" if integrity == "ok" else "degraded",
            "version": __version__,
            "database_integrity": integrity,
            "schema_version": self.database.schema_version(),
            "event_count": self.database.event_count(),
            "memory_count": self.memory.store.count(),
            "memory_fts_enabled": self.memory.store.fts_enabled,
            "world_claim_count": self.world_store.claim_count(),
            "canonical_world_state_count": len(self.world.current_state()),
            "self_entry_count": len(self.world_store.list_self_entries()),
            "self_core_identity": core_identity.value if core_identity else None,
            "emotion_event_count": self.emotion.store.event_count(),
            "mood_valence": round(mood.valence, 6),
            "mood_arousal": round(mood.arousal, 6),
            "mood_dominance": round(mood.dominance, 6),
            "pending_social_bids": len(self.emotion.pending_bids()),
            "pending_cognitive_suggestions": autonomy_state["pending_cognitive_suggestions"],
            "autonomy_decision_count": self.autonomy.store.decision_count(),
            "active_intention_kind": current_intention.kind.value if current_intention else None,
            "drives": drives,
            "action_plan_count": self.actions.store.plan_count(),
            "action_run_count": self.actions.store.run_count(),
            "tool_execution_count": self.actions.store.execution_count(),
            "plugin_count": self.actions.registry.plugin_count,
            "skill_count": self.actions.skills.count,
            "turn_decision_count": conversation["turn_decision_count"],
            "speech_pending_count": conversation["speech_pending_count"],
            "speech_spoken_count": conversation["speech_spoken_count"],
            "conversation_floor": conversation["conversation_floor"],
            "dialogue_provider": conversation["dialogue_provider"],
            "cognition_enabled": conversation["cognition_enabled"],
            **self.profiles.state(),
            **self.messaging.state(),
            **self.platform_presence.state(),
            **cognition,
            **avatar,
            "entity_count": len(self.identities.entities),
            "relationship_count": len(self.identities.relationships),
            "active_sessions": self.database.active_session_count(self.clock.now()),
            "primary_person": bk.id if bk else None,
            "model_providers_registered": self.models.provider_count,
            "social_primary_provider": social_candidates[0].name if social_candidates else "none",
            "social_dialogue_order": [item.name for item in social_candidates],
            "model_provider_names": [item.name for item in self.models.descriptors()],
            "social_participant_count": len(self.social.scene.participants),
            "social_active_addressee": self.social.scene.active_addressee,
            "groq_stt_configured": self.secrets.get("GROQ_API_KEY") is not None,
            "groq_cognition_configured": self.secrets.get("GROQ_API_KEY") is not None,
            "numes_cognition_configured": self.secrets.get("NUMES_API_KEY") is not None,
            "numes_cognition_registered": self.models.descriptor("numes") is not None,
            "groq_memory_model": (self.models.descriptor("groq_memory").model
                                  if self.models.descriptor("groq_memory") else None),
            "cloudflare_cognition_configured": cloudflare_configured,
            "cloudflare_zero_cost_confirmed": _env_true("AMORA_CLOUDFLARE_ZERO_COST_CONFIRMED"),
            "cloudflare_cognition_registered": self.models.descriptor("cloudflare") is not None,
            "gemini_cognition_configured": self.secrets.get("GEMINI_API_KEY") is not None,
            "openrouter_cognition_configured": self.secrets.get("OPENROUTER_API_KEY") is not None,
            "openrouter_zero_cost_route": bool(
                openrouter_provider and openrouter_provider.metadata.get("zero_cost_route") is True
            ),
            "openrouter_cognition_registered": openrouter_provider is not None,
        }

    def create_backup(self, name: str | None = None) -> Path:
        stamp = self.clock.now().strftime("%Y%m%dT%H%M%SZ")
        filename = name or f"amora-{stamp}.db"
        if Path(filename).name != filename or not filename.endswith(".db"):
            raise ValueError("backup name must be a simple .db filename")
        destination = self.paths.backups / filename
        self.database.backup_to(destination)
        try:
            self.avatar.store.backup_assets(destination)
        except Exception:
            destination.unlink(missing_ok=True)
            AvatarStore.asset_backup_path(destination).unlink(missing_ok=True)
            raise
        return destination

    def readiness(self) -> dict[str, object]:
        if self._closed:
            return {"status": "not_ready", "error_code": "CORE_CLOSED"}
        try:
            if not self.secrets.get("LOCAL_API_TOKEN"):
                return {"status": "not_ready", "error_code": "AUTH_NOT_CONFIGURED"}
            if self.database.schema_version() != self.database.expected_schema_version:
                return {"status": "not_ready", "error_code": "SCHEMA_NOT_CURRENT"}
            if self.database.backend.capabilities.name == "postgres-candidate":
                # The existing SQLite update is not a PostgreSQL liveness
                # check. A staging-only Aiven PG18 backend must pass the same
                # read-only structural/transport probe used by /health.
                if self.database.integrity_check() != "ok":
                    return {"status": "not_ready", "error_code": "STORAGE_UNAVAILABLE"}
            else:
                with self.database._lock, self.database._conn:
                    self.database._conn.execute("UPDATE schema_migrations SET version=version WHERE version=(SELECT MAX(version) FROM schema_migrations)")
            return {"status": "ready", "storage": self.database.backend.capabilities.name}
        except Exception:
            return {"status": "not_ready", "error_code": "STORAGE_UNAVAILABLE"}

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        errors = []
        for resource in (self.actions, self.avatar, self.conversation, self.cognition,
                         self.autonomy, self.emotion, self.world_store, self.memory, self.database):
            try:
                resource.close()
            except Exception as exc:
                errors.append(exc)
        if errors:
            raise ExceptionGroup("Core shutdown failed", errors)


def _env_true(name: str) -> bool:
    return os.getenv(name, "0").strip().casefold() in _TRUE_VALUES
