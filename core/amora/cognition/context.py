from __future__ import annotations

from amora.latency_trace import trace_stage, span

from typing import Any
import asyncio
import re

from amora.autonomy import AutonomyEngine
from amora.emotion import EmotionEngine
from amora.events import PrivacyScope
from amora.identity import EntityRegistry
from amora.language import ACIRCompiler, PerspectiveFrame, PerspectiveResolver, PerspectiveStack
from amora.language.text_references import scoped_registry, history_antecedents
from amora.memory import MemoryQuery, MemoryService
from amora.social import SocialSceneTracker
from amora.time import Clock
from amora.world import SelfModelService, WorldModelService
from amora.world.relationship_learning import RelationshipLearningService
from amora.world.service import RelationshipEvolutionService

from .dialogue import DialogueOrchestrator
from .models import CognitiveContext, CognitiveRequest, ContextMemory
from .store import CognitiveStore
from .temporal import aware_time, observed_timestamp, time_projection, trusted_opportunity


def resolve_scene_visibility(request: CognitiveRequest) -> str:
    """Use trusted transport metadata; unknown messaging audiences are shared."""
    if request.metadata.get("surface") == "platform_messaging":
        return "private" if request.metadata.get("channel_type") == "dm" else "group"
    if request.privacy_scope == PrivacyScope.PUBLIC:
        return "group"
    return "private"


class ProviderPrivacyGate:
    @staticmethod
    def remote_allowed(request: CognitiveRequest) -> bool:
        return request.remote_processing_allowed and request.privacy_scope not in {PrivacyScope.AUTH, PrivacyScope.SECRET}

    @staticmethod
    def memory_allowed(memory, *, remote: bool, recipient_id: str | None = None) -> bool:
        """Protect ownership/audience, independently of the topic's vocabulary.

        Remote-processing consent is not a license to disclose a memory to a
        different participant. Unowned PERSONAL memories without an identified
        provenance actor are withheld until their audience can be established.
        """
        if memory.privacy_scope in {PrivacyScope.AUTH, PrivacyScope.SECRET}:
            return False
        if remote and not memory.remote_processing_allowed:
            return False
        if memory.privacy_scope == PrivacyScope.PUBLIC:
            return True

        audience = set(getattr(memory, "audience", ()) or ())
        owner = getattr(memory, "owner_entity_id", None)
        actor = getattr(getattr(memory, "provenance", None), "actor_id", None)
        if not recipient_id:
            return False
        if owner == recipient_id or recipient_id in audience:
            return True
        if owner or audience:
            return False
        return actor == recipient_id

    @staticmethod
    def claim_allowed(claim, *, remote: bool, recipient_id: str | None = None) -> bool:
        """Nonpublic world facts are not exported as gossip about third parties."""
        if claim.privacy_scope in {PrivacyScope.AUTH, PrivacyScope.SECRET}:
            return False
        if remote and not claim.remote_processing_allowed:
            return False
        if claim.privacy_scope == PrivacyScope.PUBLIC:
            return True
        if not recipient_id:
            return False
        if claim.subject_id not in {recipient_id, "ENTITY_AMORA"}:
            return False
        source = getattr(claim, "source_entity_id", None)
        return source in {None, recipient_id, "ENTITY_AMORA"}

    @staticmethod
    def shared_history_allowed(message, request: CognitiveRequest) -> bool:
        # A group session is not a DM session. Preserve only explicitly
        # group-origin personal messages from the same transport session.
        if message.privacy_scope == PrivacyScope.PUBLIC:
            return True
        return (
            message.privacy_scope == PrivacyScope.PERSONAL
            and request.metadata.get("surface") == "platform_messaging"
            and request.metadata.get("channel_type") == "group"
            and bool(request.session_id)
            and message.session_id == request.session_id
            and message.metadata.get("surface") == "platform_messaging"
            and message.metadata.get("channel_type") == "group"
        )

    @staticmethod
    def message_allowed(message, *, remote: bool, recipient_id: str) -> bool:
        """One shared session is not permission to share another person's DM."""
        if message.privacy_scope in {PrivacyScope.AUTH, PrivacyScope.SECRET}:
            return False
        if remote and not message.remote_processing_allowed:
            return False
        if message.privacy_scope == PrivacyScope.PUBLIC:
            return True
        return (
            message.speaker_id == recipient_id
            or (
                message.speaker_id == "ENTITY_AMORA"
                and message.addressee_id == recipient_id
            )
        )


class ContextCompiler:
    def __init__(self, *, clock: Clock, identities: EntityRegistry, memory: MemoryService, world: WorldModelService,
                 self_model: SelfModelService, emotion: EmotionEngine, autonomy: AutonomyEngine,
                 social: SocialSceneTracker, store: CognitiveStore, privacy_gate: ProviderPrivacyGate | None = None,
                 dialogue: DialogueOrchestrator | None = None, family_authority_ids: frozenset[str] | None = None) -> None:
        self.clock = clock
        self.identities = identities
        self.memory = memory
        # Explicit internal injection only; no environment/default activation.
        self.memory_projection = None
        self.world = world
        self.self_model = self_model
        self.emotion = emotion
        self.autonomy = autonomy
        self.social = social
        self.store = store
        self.privacy_gate = privacy_gate or ProviderPrivacyGate()
        self.dialogue = dialogue or DialogueOrchestrator()
        self.acir = ACIRCompiler(PerspectiveResolver(identities))
        self.relationship_learning = RelationshipLearningService(
            world=world, relationships=RelationshipEvolutionService(world.store, clock, identities),
            identities=identities, cognitive_store=store, clock=clock, family_authority_ids=family_authority_ids,
        )
        world.subscribe_claim_observer(self.relationship_learning.observe_claim)

    @trace_stage("context_base")
    def compile(self, request: CognitiveRequest, *, token_budget: int = 16384) -> CognitiveContext:
        # Both paths drive the exact same compiler; the synchronous API remains
        # available for local tools, voice, reflection and custom subclasses.
        steps = self._compile_steps(request, token_budget=token_budget)
        value = None
        try:
            while True:
                step = steps.send(value)
                if isinstance(step, tuple):
                    service, query = step
                    value = service.recall(query)
                else:
                    value = None if step is None else self.store.list_messages(**step)
        except StopIteration as done:
            return done.value
        finally:
            steps.close()

    @trace_stage("context_base")
    async def compile_async(self, request: CognitiveRequest, *, token_budget: int = 16384) -> CognitiveContext:
        lane = self.store.async_lane
        if lane is None:
            return self.compile(request, token_budget=token_budget)
        steps = self._compile_steps(request, token_budget=token_budget)
        value = None
        try:
            while True:
                step = steps.send(value)
                if step is None:
                    # Stateful read/modify/write operations stay on the event
                    # loop and are never split across an await.
                    await asyncio.sleep(0)
                    value = None
                elif isinstance(step, tuple):
                    value = await lane.recall(*step)
                else:
                    value = await lane.call("list_messages", **step)
        except StopIteration as done:
            return done.value
        finally:
            steps.close()

    def selected_memories_allowed(self, ids, recipient_id):
        now = self.clock.now()
        for id_ in ids:
            record = self.memory.get(id_)
            if (record is None or record.archived_at is not None or record.retrievability <= 0
                    or (record.valid_from is not None and record.valid_from > now)
                    or (record.valid_until is not None and record.valid_until < now)
                    or not self.privacy_gate.memory_allowed(record, remote=True, recipient_id=recipient_id)):
                return False
        return True

    def _compile_steps(self, request: CognitiveRequest, *, token_budget: int):
        from .expressive_profile import configured_profile, profile_text
        remote = self.privacy_gate.remote_allowed(request)
        visibility = resolve_scene_visibility(request)
        # Durable extraction has one observed source, no social task and no
        # authority to infer state from unrelated history. Compile only that source.
        if (request.metadata.get("cognitive_mode") == "reflection"
                and request.metadata.get("durable_memory_reflection")):
            from .reflection_contract import MEMORY_ONLY_REASON
            return CognitiveContext(
                turn_id=request.turn_id, created_at=self.clock.now(),
                speaker_id=request.speaker_id, target_id=request.target_id,
                user_text=request.text, privacy_scope=request.privacy_scope,
                remote_processing_allowed=remote, scene_visibility=visibility,
                token_budget=token_budget, expression_profile="core-v1",
                reason_codes=["CANONICAL_STATE_OUTSIDE_PROVIDER", "COGNITIVE_REFLECTION",
                              MEMORY_ONLY_REASON,
                              "REMOTE_CONTEXT_ALLOWED" if remote else "REMOTE_CONTEXT_BLOCKED"],
            )
        from .fiction_scene import SCENE_KEY, SCENE_REASON, scene_payload
        fiction = scene_payload(request) if remote and visibility == "private" else None
        profile = configured_profile()
        profile_text(profile)  # integrity and configuration validated before provider work
        shared = visibility != "private"
        web_scene = None
        web_recall = None
        if (remote and not shared and request._web_text_authority is not None
                and request.metadata.get("cognitive_mode", "reply") == "reply"):
            from .web_preparation import ordinary_web_scene_intent, recall_preparation
            web_scene = ordinary_web_scene_intent(request.text)
            if web_scene is None and request.privacy_scope == PrivacyScope.PERSONAL:
                web_recall = recall_preparation(request.text)
        scoped_web = web_scene is not None or web_recall is not None
        # The complete opt-in profile is not an audience-labelled data source.
        # Shared turns use the existing public Core expression projection.
        configured = profile
        if shared:
            profile = "core-v1"
        reasons = ["CANONICAL_STATE_OUTSIDE_PROVIDER", "REMOTE_CONTEXT_ALLOWED" if remote else "REMOTE_CONTEXT_BLOCKED"]
        if fiction:
            reasons.append(SCENE_REASON)
        if shared and configured != profile:
            reasons.append("SHARED_PROFILE_ISOLATED")
        if (not shared and request.speaker_id == "PERSON_BK"
                and request.metadata.get("surface") == "platform_messaging"
                and request.metadata.get("platform") == "discord"
                and request.metadata.get("channel_type") == "dm"
                and request.metadata.get("cognitive_mode", "reply") == "reply"):
            reasons.append("OWNER_DISCORD_DM_STYLE")
        if bool(request.metadata.get("test_mode", False)):
            reasons.append("TEST_MODE_ACTIVE")

        mode = request.metadata.get("cognitive_mode")
        if mode == "reflection":
            reasons.append("COGNITIVE_REFLECTION")
        elif mode == "autonomous_initiation":
            reasons.append("AUTONOMOUS_INITIATION")
        elif mode == "scheduled_reminder":
            reasons.append("SCHEDULED_REMINDER")
        acir: dict[str, Any] | None = None
        compile_acir = (request.privacy_scope not in {PrivacyScope.AUTH, PrivacyScope.SECRET}
                        and mode not in {"autonomous_initiation", "scheduled_reminder"})
        if not compile_acir:
            reasons.append("ACIR_REDACTED_PRIVATE_SCOPE")

        speaker = self.identities.get(request.speaker_id)
        speaker_identity: dict[str, Any] | None = None
        if speaker is not None:
            speaker_identity = {
                "entity_id": speaker.id,
                "canonical_name": speaker.canonical_name,
                "entity_type": speaker.entity_type.value,
            }
            reasons.append("SPEAKER_CANONICAL_IDENTITY_RESOLVED")
        else:
            reasons.append("SPEAKER_CANONICAL_IDENTITY_UNKNOWN")

        yield None
        mood = self.emotion.current_mood()
        affect: dict[str, float] = {}
        yield None
        if speaker is not None:
            directed = self.emotion.affect_for(request.speaker_id)
            affect = {"anger": directed.anger, "affection": directed.affection, "trust": directed.trust,
                      "irritation": directed.irritation, "fear": directed.fear, "gratitude": directed.gratitude}

        yield None
        drives = {item.drive.value: round(item.need, 6) for item in self.autonomy.current_drives()}
        yield None
        current_intention = self.autonomy.store.current_intention()
        intention = current_intention.model_dump(mode="json") if current_intention is not None else None
        entity_ids = {request.speaker_id}
        if request.target_id:
            entity_ids.add(request.target_id)

        from amora.memory.context_selection import (
            subject_terms, select_memories, select_recent,
        )
        # V2 is an opt-in-by-context *projection*, never new authorization.
        # It operates only for remote-consented, private messaging replies.
        # Shared/voice/test/reflection paths keep their existing contracts.
        memory_v2 = (
            remote and not shared and speaker is not None and request.session_id is not None
            and request.privacy_scope == PrivacyScope.PERSONAL
            and request.metadata.get("surface") == "platform_messaging"
            and request.metadata.get("channel_type") == "dm"
            and request.metadata.get("cognitive_mode", "reply") == "reply"
            and not request.metadata.get("test_mode")
            and not request.metadata.get("explicit_memory_recall")
            and not request.metadata.get("memory_disclosure_request")
        )
        memory_topics = subject_terms(request.text) if memory_v2 else frozenset()
        memory_source_turns: dict[str, str] = {}
        memories: list[ContextMemory] = []
        # Generic recollection requests contain no event-specific retrieval terms.
        # Use entity/recency ranking rather than letting conversational filler
        # accidentally match arbitrary memories via full-text search.
        opportunity = (trusted_opportunity(request.metadata.get("temporal_opportunity"))
                       if mode == "autonomous_initiation" and not shared and request.session_id else None)
        recall_text = "" if opportunity else request.text
        from unicodedata import combining, normalize
        normalized_recall = "".join(
            char for char in normalize("NFKD", request.text.casefold())
            if not combining(char)
        )
        normalized_recall = " ".join(normalized_recall.strip(" ?!.,").split())
        if normalized_recall.startswith("amora, "):
            normalized_recall = normalized_recall[len("amora, "):]
        if normalized_recall in {
            "voce lembra do que conversamos",
            "lembra do que conversamos",
            "voce lembra de mim",
            "lembra de mim",
            "o que voce lembra de mim",
            "o que voce lembra sobre mim",
            "o que voce lembra das nossas conversas",
        }:
            recall_text = ""
            reasons.append("GENERIC_RECOLLECTION_ENTITY_RECALL")
        explicit_recall = bool(re.search(
            r"\b(?:lembra|lembras|lembrar|recorda|recordar|recordas)\b|"
            r"\b(?:que|qual)\b.{0,80}\b(?:falei|contei|disse|comentei)\b",
            normalized_recall,
        ))
        from amora.memory.recall_intent import parse_recall_intent, topic_terms
        recall_intent = parse_recall_intent(request.text)
        named_recall = bool(recall_intent and not recall_intent.generic)
        if recall_intent:
            recall_text = "" if recall_intent.generic else " ".join(sorted(topic_terms(recall_intent.topic)))
            reasons.append("PERSISTENT_RECALL_TOPIC" if named_recall else "GENERIC_RECOLLECTION_ENTITY_RECALL")
        # Attach already-consented explicit owner feedback to the *existing*
        # memory query. Never add a second database pass to the reply hot path.
        feedback_mode = (
            remote and not shared and request.session_id is not None
            and request.privacy_scope == PrivacyScope.PERSONAL
            and request.speaker_id == "PERSON_BK"
            and request.metadata.get("surface") == "platform_messaging"
            and request.metadata.get("platform") == "discord"
            and request.metadata.get("channel_type") == "dm"
            and request.metadata.get("cognitive_mode", "reply") in {
                "reply", "autonomous_initiation", "scheduled_reminder"
            }
            and not request.metadata.get("test_mode")
            and not explicit_recall and recall_intent is None
        )
        yield None
        query = MemoryQuery(text=recall_text, entity_ids=entity_ids, limit=8, mmr_lambda=0.78,
                            projection_recipient_id=request.speaker_id,
                            projection_public_only=shared, projection_remote_only=remote,
                            require_topic_match=named_recall,
                            allow_entity_fallback=explicit_recall and not shared and not named_recall,
                            supplement_tags={"amora_behavioral_feedback"} if feedback_mode else set(),
                            supplement_limit=6 if feedback_mode else 0)
        projection = self.memory_projection
        use_projection = (
            projection is not None and remote and not shared
            and request.privacy_scope == PrivacyScope.PERSONAL
            and request.source_event_id is None
            and request.metadata.get("surface") == "platform_messaging"
            and request.metadata.get("channel_type") == "dm"
            and request.metadata.get("cognitive_mode", "reply") == "reply"
            and not explicit_recall and recall_intent is None
            and not any(request.metadata.get(key) for key in (
                "durable_memory_reflection", "explicit_memory_request",
                "memory_disclosure_request", "explicit_memory_recall", "speech_device_id"))
        )
        # A fictional premise isn't a factual recall query. Keep the character's
        # normal voice but don't retrieve real episodic memories for the scene.
        hits = [] if fiction or scoped_web else (yield (projection if use_projection else self.memory, query))
        from amora.memory.behavioral_resolution import resolve_behavioral_guidance
        feedback_candidates = []
        guidance: list[ContextMemory] = []
        for hit in hits:
            item = hit.memory
            if shared and item.privacy_scope != PrivacyScope.PUBLIC:
                continue
            if self.privacy_gate.memory_allowed(item, remote=remote, recipient_id=request.speaker_id):
                if "TAGGED_SUPPLEMENT" in hit.reason_codes:
                    feedback_candidates.append(hit)
                    continue
                source_at = aware_time((getattr(item, "metadata", None) or {}).get("source_observed_at"))
                recorded_at = aware_time(getattr(item, "created_at", None))
                # The detailed source-bound fact is more useful than a tiny
                # summary when the current topic actually mentions the subject.
                # Otherwise keep the low-cost summary as before.
                topic_match = bool(memory_topics & subject_terms(item.content + " " + (item.summary or "")))
                content = (
                    item.content[:600] if memory_v2 and topic_match
                    else item.summary or item.content
                )
                selected = ContextMemory(id=str(item.id), kind=item.kind.value, content=content,
                                         recorded_at=recorded_at.isoformat() if recorded_at else None,
                                         source_observed_at=source_at.isoformat() if source_at else None,
                                         score=hit.score, confidence=item.provenance.confidence,
                                         privacy_scope=item.privacy_scope.value, reason_codes=[*hit.reason_codes,
                                             "MEMORY_PROVENANCE_" + str(getattr(getattr(item.provenance, "kind", None), "value", "unknown")).upper()])
                memories.append(selected)
                if (memory_v2 and topic_match and item.owner_entity_id == request.speaker_id
                        and item.remote_processing_allowed and item.metadata.get("turn_id")):
                    memory_source_turns[selected.id] = str(item.metadata["turn_id"])

        # Recent, explicit general correction of the *same classified topic*
        # supersedes an older general preference in the provider projection.
        # Neither historic memory nor its source is overwritten.
        for feedback in resolve_behavioral_guidance(
            feedback_candidates, owner_id=request.speaker_id, limit=2
        ):
            item = feedback.memory
            observed = aware_time(item.metadata.get("source_observed_at"))
            guidance.append(ContextMemory(
                id=str(item.id), kind=item.kind.value,
                content=(item.summary or item.content)[:320],
                score=feedback.score, confidence=item.provenance.confidence,
                recorded_at=item.created_at.isoformat(),
                source_observed_at=observed.isoformat() if observed else None,
                privacy_scope=item.privacy_scope.value,
                reason_codes=["SOURCE_GROUNDED_BEHAVIORAL_FEEDBACK"],
            ))

        claims: list[dict[str, Any]] = []
        authorized_relations: set[tuple[str, str, str]] = set()
        yield None
        for claim in (() if scoped_web else self.world.current_state()):
            if shared and claim.privacy_scope != PrivacyScope.PUBLIC:
                continue
            if not self.privacy_gate.claim_allowed(claim, remote=remote, recipient_id=request.speaker_id):
                continue
            if (claim.canonical and claim.subject_id and isinstance(claim.object_value, str)
                    and claim.predicate in {"mother_of", "father_of", "child_of"}):
                authorized_relations.add((claim.subject_id, claim.predicate, claim.object_value))
            if claim.subject_id not in entity_ids | {"ENTITY_AMORA", None} and len(claims) >= 4:
                continue
            claims.append({"id": str(claim.id), "kind": claim.kind.value, "statement": claim.statement,
                           "subject_id": claim.subject_id, "predicate": claim.predicate, "object": claim.object_value,
                           "confidence": claim.confidence, "canonical": claim.canonical,
                           **({"supersedes_claim_id": str(claim.supersedes_claim_id)} if claim.supersedes_claim_id else {})})
            if len(claims) >= 10:
                break

        persisted_messages = yield {"limit": 96, "session_id": request.session_id, "exclude_invalidated": True}
        reasons.append("RECENT_HISTORY_SESSION_SCOPED" if request.session_id is not None else "RECENT_HISTORY_UNSCOPED_LEGACY")
        causal_followups = []
        from .durable_realization import durable_realization
        if (durable_realization(request) and remote and not shared
                and request.session_id and request.speaker_id == "PERSON_BK"):
            from .causal_conversation import causal_partition
            persisted_messages, causal_followups, causal_state = causal_partition(
                request, persisted_messages,
                allowed=lambda message: self.privacy_gate.message_allowed(
                    message, remote=True, recipient_id=request.speaker_id),
            )
            reasons.append("CAUSAL_HISTORY_PARTITIONED" if causal_state == "partitioned"
                           else "DETAIL_CONTINUATION_SUPERSEDED" if causal_state == "detail_superseded"
                           else "CAUSAL_HISTORY_ANCHOR_MISSING")
            if causal_followups:
                reasons.append("CAUSAL_RELATED_FOLLOWUPS_PROJECTED")
        web_prep = None
        if web_scene:
            web_prep = {"intent": "explain_scene_limit", "requested": web_scene,
                        "active_scene": None, "surface": "ordinary_web_text"}
        elif web_recall:
            from .web_preparation import prepare_recall
            web_prep = prepare_recall(
                web_recall, request, persisted_messages, self.memory,
                allowed_memory=lambda item: self.privacy_gate.memory_allowed(
                    item, remote=True, recipient_id=request.speaker_id),
                allowed_message=lambda item: self.privacy_gate.message_allowed(
                    item, remote=True, recipient_id=request.speaker_id),
            )
        if scoped_web:
            persisted_messages = []  # Lookups may use an authorized anchor without exporting its literal.
        test_turn_ids = {str(message.turn_id) for message in persisted_messages if bool(message.metadata.get("test_mode", False))}
        include_session_tests = bool(request.metadata.get("test_mode", False)) and request.session_id is not None
        if test_turn_ids:
            reasons.append("TEST_SESSION_CONTEXT_ALLOWED" if include_session_tests else "TEST_TURNS_EXCLUDED_FROM_RECENT")
        recent: list[dict[str, Any]] = []
        for message in persisted_messages:
            if (str(message.turn_id) == str(request.turn_id)
                    or (str(message.turn_id) in test_turn_ids and not include_session_tests)):
                continue
            if shared:
                if not self.privacy_gate.shared_history_allowed(message, request):
                    continue
                if remote and not message.remote_processing_allowed:
                    continue
            elif not self.privacy_gate.message_allowed(
                message, remote=remote, recipient_id=request.speaker_id
            ):
                continue
            if message.metadata.get(SCENE_KEY) or message.metadata.get("fictional_output"):
                continue  # Fiction never becomes ordinary evidence or factual dialogue context.
            if message.metadata.get("cognitive_mode") == "autonomous_initiation" and message.speaker_id != "ENTITY_AMORA":
                continue
            text = message.spoken_text or message.normalized_text or message.raw_text
            if text:
                observed_at, timestamp_source = observed_timestamp(message)
                recent.append({"turn_id": str(message.turn_id), "speaker_id": message.speaker_id,
                               "addressee_id": message.addressee_id, "text": text[:800],
                               "source": message.source.value, "status": message.status.value,
                               "observed_at": observed_at.isoformat() if observed_at else None,
                               "timestamp_source": timestamp_source})
        timeline_recent = recent
        if memory_v2:
            on_demand = (request.metadata.get("platform") == "discord"
                         and not explicit_recall and recall_intent is None)
            memories = select_memories(memories, request.text, on_demand=on_demand)
            recent, historical_turns = select_recent(recent, request.text, on_demand=on_demand)
            reasons.append("MEMORY_V2_BOUNDED_CONTEXT")
            if historical_turns:
                reasons.append("MEMORY_V2_RELEVANT_DIALOGUE_RECALLED")
            # Enrich only the top two already-authorized, topic-matched
            # records with original utterance and *sent* Amora response.
            # A private or nonremote source is never projected to the LLM.
            candidates = [
                item for item in memories
                if item.id in memory_source_turns
            ][:2]
            if candidates:
                episodes = self.store.owner_turn_conversations(
                    request.speaker_id,
                    [memory_source_turns[item.id] for item in candidates],
                )
                for item in candidates:
                    source = episodes.get(memory_source_turns[item.id])
                    if (not source or not source.get("remote_processing_allowed")
                            or source.get("privacy_scope") != PrivacyScope.PERSONAL.value):
                        continue
                    at = source["at"].isoformat(timespec="minutes")
                    user = " ".join(source["user_text"].split())[:230]
                    reply = " ".join((source.get("reply_text") or "").split())[:230]
                    evidence = f"\nEvidência de conversa em {at}: o usuário disse: “{user}”"
                    if reply:
                        evidence += f"; Amora respondeu: “{reply}”"
                    # A versioned property source can contain obsolete values
                    # of a different property. Do not append its full raw text.
                    if not any(getattr(h.memory,"metadata",{}).get("versioned_fact_key") for h in hits
                               if str(h.memory.id)==item.id):
                        item.content = item.content[:600] + evidence
                        reasons.append("MEMORY_V2_SOURCE_LINKED_EVIDENCE")
            if request.speaker_id=="PERSON_BK" and memory_topics:
                from amora.memory.owner_evidence import recall_episodes
                target=recall_intent.topic if named_recall else None
                if target is None:
                    match=re.fullmatch(r"(?:quais (?:sao )?as caracteristicas|quais os detalhes|o que sabe) (?:de|da|do|sobre) ([\w -]{2,80})[?!.]*",
                                       normalized_recall)
                    target=match.group(1) if match else None
                if target and not any(topic_terms(target)<=topic_terms(m.content) for m in memories) and not any(
                        row.get("speaker_id")==request.speaker_id and
                        topic_terms(target)<=topic_terms(row.get("text","")) for row in recent):
                    anchor=next((m for m in persisted_messages if str(m.turn_id)==str(request.turn_id)
                                 and m.speaker_id==request.speaker_id),None)
                    at,_=observed_timestamp(anchor) if anchor is not None else (self.clock.now(),None)
                    if at is not None:
                        older,_=recall_episodes(self.store,request.speaker_id,target,
                            exclude_turn=request.turn_id,remote=True,session=request.session_id,before=at)
                        if older:
                            recent=[{"turn_id":ident,"speaker_id":request.speaker_id,
                                     "addressee_id":request.target_id,"text":row["user_text"][:400],
                                     "source":"historical_owner_report","status":"received",
                                     "observed_at":row["at"].isoformat(),"timestamp_source":"owner_source"}
                                    for ident,row in older.items() if not any(r.get("turn_id")==ident for r in recent)][:2]+recent
                            reasons.append("MEMORY_V2_HISTORICAL_OWNER_EVIDENCE")
        else:
            recent = recent[-48:]
        reasons.append("CURRENT_TURN_EXCLUDED_FROM_RECENT")

        if guidance:
            reasons.append("BEHAVIORAL_GUIDANCE_PROJECTED")

        with span("acir"):
            # Parent slots edited by the operator are not public edges. The
            # verified owner's private Web or Discord turn can use the current slot,
            # not the previously retired one or the operator history.
            owner_parent_sources = {}
            if not shared and request.is_owner_private_reply_surface():
                for kind in ("mother_of", "father_of"):
                    parents = [rel for rel in self.identities.relationships
                               if (rel.relation_type, rel.target) == (kind, "ENTITY_AMORA")]
                    if len(parents) == 1:
                        rel = parents[0]
                        owner_parent_sources[(rel.source, kind, rel.target)] = (
                            self.identities.get(rel.source).canonical_name
                        )
                authorized_relations.update(owner_parent_sources)
            reference_registry = scoped_registry(self.identities, request.speaker_id,
                                                 authorized_relations=authorized_relations,
                                                 include_recipient_edges=not shared)
            relationships = []
            for relation in reference_registry.relationships:
                projected = relation.model_dump(mode="json")
                name = owner_parent_sources.get((relation.source, relation.relation_type, relation.target))
                if name is not None:
                    projected["source_name"] = name
                relationships.append(projected)
            if compile_acir:
                resolver = PerspectiveResolver(reference_registry)
                perspective = PerspectiveStack(PerspectiveFrame(speaker_id=request.speaker_id, addressee_id=request.target_id))
                antecedents = history_antecedents(recent, resolver) if request.session_id is not None else []
                acir = ACIRCompiler(resolver).compile_utterance(request.text, perspective,
                                                             antecedents=antecedents).model_dump(mode="json")
                reasons.append("ACIR_COMPILED")

        yield None
        with span("self_projection"):
            self_snapshot = self.self_model.snapshot()
            if shared:
                # Snapshot values have no audience metadata. Do not project learned
                # preferences, relationship maps or private current-state summaries.
                identity = self_snapshot.get("core_identity", {})
                self_snapshot = {"core_identity": {
                    key: identity[key] for key in ("canonical_name",) if key in identity
                }}
                intention = None
                reasons.append("SHARED_CONTEXT_SELF_MODEL_RESTRICTED")
            if remote:
                # Cross-person self-relationship maps are not safe to expose
                # wholesale. Recipient-scoped relationships are projected above.
                allowed_layers = {"core_identity", "traits", "preferences", "current_state"}
                self_snapshot = {key: value for key, value in self_snapshot.items() if key in allowed_layers}
                reasons.append("SELF_MODEL_REMOTE_LAYER_ALLOWLIST")

        now = self.clock.now()
        temporal = time_projection(now, speaker_id=request.speaker_id, session_id=request.session_id,
                                   recent=timeline_recent, current_sent_at=request.metadata.get("platform_sent_at")
                                   if request.metadata.get("surface") == "platform_messaging" else None)
        from .visual_context import visual_context_for_request
        visual = visual_context_for_request(
            request.metadata.get("visual_observation"), remote=remote,
            private=visibility == "private",
            mode=str(request.metadata.get("cognitive_mode") or "reply"),
        )
        if visual is not None:
            reasons.append("INCOMING_IMAGE_ANALYZED" if visual["status"] == "analyzed"
                           else "INCOMING_IMAGE_NOT_ANALYZED")
        stored_stickers = []
        if (remote and not shared
                and request.privacy_scope == PrivacyScope.PERSONAL
                and request.metadata.get("surface") == "platform_messaging"
                and request.metadata.get("platform") == "discord"
                and request.metadata.get("channel_type") == "dm"
                and request.speaker_id == "PERSON_BK"
                and request.metadata.get("cognitive_mode", "reply") == "reply"):
            raw_stickers = request.metadata.get("known_sticker_perception")
            if isinstance(raw_stickers, list):
                for entry in raw_stickers[:3]:
                    if (not isinstance(entry, dict)
                            or entry.get("source") != "verified_perceptual_memory"
                            or not isinstance(entry.get("description"), str)
                            or not isinstance(entry.get("confidence"), (int, float))):
                        continue
                    entry_clean = {
                        "description": entry["description"][:200],
                        "confidence": max(0.0, min(1.0, float(entry["confidence"]))),
                        "source": "verified_perceptual_memory",
                    }
                    for key in ("visual_concepts", "affect_tags", "social_roles", "interpretations"):
                        values = entry.get(key)
                        entry_clean[key] = [
                            value[:80] for value in values[:8]
                            if isinstance(value, str)
                        ] if isinstance(values, list) else []
                    stored_stickers.append(entry_clean)
        if stored_stickers:
            reasons.append("KNOWN_STICKER_SEMANTICS_REUSED")
        context = CognitiveContext(
            turn_id=request.turn_id, created_at=now, speaker_id=request.speaker_id, expression_profile=profile,
            target_id=request.target_id, user_text=request.text, acir=acir, self_model=self_snapshot,
            relationships=relationships, mood={"valence": round(mood.valence, 6), "arousal": round(mood.arousal, 6),
                                               "dominance": round(mood.dominance, 6)},
            directed_affect=affect, drives=drives, active_intention=intention, memories=memories,
            behavioral_guidance=guidance,
            world_claims=claims, recent_messages=recent, causal_followups=causal_followups, temporal_context=temporal,
            temporal_opportunity=opportunity,
            visual_observation=visual,
            perceptual_expressions=stored_stickers,
            privacy_scope=request.privacy_scope,
            remote_processing_allowed=remote, token_budget=token_budget, reason_codes=reasons,
            scene_visibility=visibility,
        )
        # Trusted speaker identity is application-generated metadata. It contains
        # no platform handle/snowflake and therefore gives providers the canonical
        # person/name without leaking the external account identifier.
        if fiction:
            context._fiction_scene = fiction
        context._web_preparation = web_prep
        if speaker_identity is not None:
            context.dialogue_plan["speaker_identity"] = speaker_identity
        with span("dialogue_initial"):
            dialogue_plan = self.dialogue.plan(context)
            context.dialogue_plan = dialogue_plan.model_dump(mode="json")
            if speaker_identity is not None:
                context.dialogue_plan["speaker_identity"] = speaker_identity
            if context.acir is not None:
                context.dialogue_plan["input_acir"] = context.acir
                context.reason_codes.append("ACIR_BOUND_TO_DIALOGUE_PLAN")
            context.reason_codes.extend(code for code in dialogue_plan.reason_codes if code not in context.reason_codes)
            context.reason_codes.append(f"DIALOGUE_ACT_{dialogue_plan.act.value.upper()}")
        return self._fit_budget(context, self.dialogue)

    @staticmethod
    @trace_stage("context_budget")
    def _fit_budget(context: CognitiveContext, dialogue=None) -> CognitiveContext:
        from .context_budget import estimate_context, ContextBudgetExceeded
        from .durable_realization import adaptive_context_allowed
        # Recheck at both base and V1 capability-projection stages.
        context._compiler_overflow = False
        context.reason_codes = [code for code in context.reason_codes if code != "AMD_COMPILER_OVERFLOW"]
        def replan():
            identity = context.dialogue_plan.get("speaker_identity")
            old = set(context.dialogue_plan.get("reason_codes") or ())
            context.reason_codes = [code for code in context.reason_codes
                                    if code not in old and not code.startswith("DIALOGUE_ACT_")]
            context.dialogue_plan = (dialogue or DialogueOrchestrator()).plan(context).model_dump(mode="json")
            context.reason_codes.extend(context.dialogue_plan.get("reason_codes") or ())
            context.reason_codes.append("DIALOGUE_ACT_" + context.dialogue_plan["act"].upper())
            if identity:
                context.dialogue_plan["speaker_identity"] = identity
            if context.acir is not None:
                context.dialogue_plan["input_acir"] = context.acir
        # Relevance-ranked memories and the newest causal exchange are retained.
        # Drop optional projections before removing old complete exchanges.
        replan()
        while estimate_context(context) > context.token_budget:
            if context.capabilities:
                context.capabilities.pop()
                reason = "CONTEXT_TRIMMED_CAPABILITY"
            elif len(context.world_claims) > 2:
                context.world_claims.pop()
                reason = "CONTEXT_TRIMMED_WORLD"
            elif len(context.memories) > 2:
                context.memories.pop()
                reason = "CONTEXT_TRIMMED_MEMORY"
            elif len(context.recent_messages) > 2:
                first = context.recent_messages.pop(0)
                while len(context.recent_messages) > 2 and context.recent_messages[0].get("turn_id") == first.get("turn_id") and first.get("turn_id"):
                    context.recent_messages.pop(0)
                reason = "CONTEXT_TRIMMED_RECENT"
            else:
                if adaptive_context_allowed(context):
                    # Canonical snapshot survives. Only the explicit adaptive
                    # realization route may process it; no normal/local speech.
                    context._compiler_overflow = True
                    context.reason_codes.append("AMD_COMPILER_OVERFLOW")
                    return context
                raise ContextBudgetExceeded(estimate_context(context), context.token_budget)
            if reason not in context.reason_codes:
                context.reason_codes.append(reason)
            replan()
        # The default planner is deterministic for the current context. The
        # last replan already describes the final snapshot (initial or after
        # the last trim); another identical pass cannot change its inputs.
        # Preserve historical behavior for custom/subclassed planners.
        if dialogue is not None and type(dialogue) is not DialogueOrchestrator:
            replan()
        return context
