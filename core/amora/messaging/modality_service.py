from __future__ import annotations

from collections import deque
import asyncio
import logging
from contextvars import ContextVar
from typing import Any

from amora.actions.builtin_capabilities import DISCORD_EXPRESSION_CAPABILITY_ID

from .expression_memory import PerceptualExpressionMemory
from .models import ExpressionKind, InboundMessage, MessagingPlatform, OutboundMessage
from .perceptual_response_modality import PerceptualResponseModalitySelector
from .response_modality import ResponseModalitySelector
from .service import PlatformMessagingService as BasePlatformMessagingService
from .explicit_memory import is_verified_owner
from .models import ChannelType, RoutingAction
from amora.events import PrivacyScope
from .incoming_vision import unavailable_visual_observation, visual_failure_reason
from .visual_enrichment import VisualExpressionEnrichmentService
from .visual_checkpoint import VisualCheckpointStore, checkpoint_key, contains_transport_input
from .visual_authorization import VISUAL_AUTHORIZATION, require_visual_authorization
from .visual_reference import visual_reference_intent, visual_review_intent
from .visual_pixels import VisualPreviewCache, compare_pixels
from .visual_evidence import manifest_for,validated_manifest,cache_key,trace,reference_trace,short_hash


_CURRENT_MESSAGE: ContextVar[InboundMessage | None] = ContextVar(
    "amora_messaging_current_message",
    default=None,
)


class _CapabilityAwareCognitionProxy:
    """Inject only provider-safe surface affordances into the current request.

    Native expression ids/catalog entries remain transport-local. Cognition only
    learns that a semantic capability is active/available for this exact turn.
    Unknown catalog entries do not count: availability for cognition is the
    intersection of what the transport can send and what Amora already knows.
    """

    def __init__(self, inner: object) -> None:
        self._inner = inner

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def observe_input(self, request):
        self._attach_perceptual_context(request)
        return self._inner.observe_input(request)

    async def observe_input_async(self, request):
        self._attach_perceptual_context(request)
        return await self._inner.observe_input_async(request)

    def _attach_perceptual_context(self, request):
        message = _CURRENT_MESSAGE.get()
        if message is not None:
            modalities = ["text", "silence"]
            known_count = self._known_expression_count(message)
            if known_count > 0:
                modalities.extend(["text+expression", "expression"])
                request.metadata["active_capability_ids"] = [DISCORD_EXPRESSION_CAPABILITY_ID]
                request.metadata["surface_available_capability_ids"] = [DISCORD_EXPRESSION_CAPABILITY_ID]
                request.metadata["response_scoped_capability_ids"] = [DISCORD_EXPRESSION_CAPABILITY_ID]
                request.metadata["visual_expression_available"] = True
                request.metadata["visual_expression_count"] = known_count
            else:
                request.metadata["visual_expression_available"] = False
                request.metadata["visual_expression_count"] = 0
            request.metadata["available_response_modalities"] = modalities
            if (message.channel_type == ChannelType.DM
                    and message.platform == MessagingPlatform.DISCORD
                    and message.remote_processing_allowed
                    and request.remote_processing_allowed
                    and request.speaker_id == "PERSON_BK"
                    and request.privacy_scope == PrivacyScope.PERSONAL
                    and not request.metadata.get("test_mode")):
                observed = self._verified_current_stickers(message)
                if observed:
                    # Never send native sticker IDs or CDNs to the text model.
                    # This is an existing enriched CPF, not new pixel inference.
                    request.metadata["known_sticker_perception"] = observed

    @staticmethod
    def _verified_current_stickers(message: InboundMessage) -> list[dict[str, object]]:
        result = []
        for expression in message.expressions:
            profile = expression.semantic_profile
            if (expression.kind != ExpressionKind.STICKER
                    or not expression.known_to_amora
                    or expression.needs_visual_enrichment
                    or expression.semantic_revision < 1
                    or profile is None or profile.source != "visual_perception"):
                continue
            result.append({
                "description": (profile.short_description or "")[:200],
                "visual_concepts": list(profile.visual_concepts[:8]),
                "affect_tags": list(profile.affect_tags[:6]),
                "social_roles": list(profile.social_roles[:6]),
                "interpretations": list(profile.possible_interpretations[:6]),
                "confidence": round(profile.confidence, 3),
                "source": "verified_perceptual_memory",
            })
            if len(result) >= 3:
                break
        return result

    @staticmethod
    def _known_expression_count(message: InboundMessage) -> int:
        if message.platform != MessagingPlatform.DISCORD:
            return 0
        seen: set[str] = set()
        for expression in message.available_expressions:
            if expression.kind != ExpressionKind.STICKER:
                continue
            if message.guild_or_group_id and expression.guild_or_group_id not in {None, message.guild_or_group_id}:
                continue
            curated_profile = (
                expression.semantic_profile is not None
                and expression.semantic_profile.source != "transport_metadata"
            )
            if expression.known_to_amora or curated_profile:
                seen.add(expression.native_id)
        return min(64, len(seen))


class PlatformMessagingService(BasePlatformMessagingService):
    """Step-6 messaging layer: persistent perceptual expression memory.

    The base service remains the authority for attention, timeout, idempotency,
    Conversation Runtime validation, persistence and delivery leases. This layer
    hydrates known expression semantics before cognition, learns only from a
    relevant RESPOND interaction, then performs the Step-5 response-modality
    competition over KNOWN ∩ AVAILABLE expressions.
    """

    _MAX_RECENT_CONVERSATIONS = 512
    _RECENT_EXPRESSIONS_PER_CONVERSATION = 8

    def __init__(self, *args: Any, response_modality: ResponseModalitySelector | None = None,
                 incoming_vision=None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.expression_memory = PerceptualExpressionMemory(self.store, self.clock)
        self.visual_enrichment = VisualExpressionEnrichmentService(self.expression_memory)
        self.incoming_vision = incoming_vision
        self.visual_checkpoints = VisualCheckpointStore(self.store.database, self.clock)
        self.visual_previews = VisualPreviewCache(self.clock)
        self.response_modality = response_modality or PerceptualResponseModalitySelector()
        self.cognition = _CapabilityAwareCognitionProxy(self.cognition)
        self._recent_expressions: dict[str, deque[str]] = {}

    async def receive(self, message: InboundMessage):
        hydrated = self.expression_memory.hydrate(message)
        token = _CURRENT_MESSAGE.set(hydrated)
        try:
            return await super().receive(hydrated)
        finally:
            _CURRENT_MESSAGE.reset(token)

    @staticmethod
    def _cognitive_text(message: InboundMessage) -> str:
        # A previously enriched and currently matched sticker is no longer an
        # opaque attachment. Its meaning is supplied separately as evidence.
        if (not message.text.strip()
                and _CapabilityAwareCognitionProxy._verified_current_stickers(message)
                and message.channel_type == ChannelType.DM
                and message.remote_processing_allowed):
            return "[Usuário enviou uma figurinha cujo significado visual já foi aprendido.]"
        return BasePlatformMessagingService._cognitive_text(message)

    @staticmethod
    def _has_visual_input(message):
        return bool(message.incoming_image or message.incoming_images) or any(
            a.media_type and a.media_type.lower().split(";", 1)[0].startswith("image/")
            for a in message.attachments
        ) or (
            message.incoming_image_status == "IMAGE_UNSUPPORTED_FORMAT"
            and bool(message.attachments)
        )

    async def _quoted_sticker_observation(self, message, decision):
        from .quoted_sticker import observe_quoted_sticker
        return await observe_quoted_sticker(self, message, decision)

    async def _incoming_visual_observation(self, message, decision):
        # Ordinary non-image turns never enter visual storage or authorization.
        # Explicit historical references are the sole text-only exception.
        has_visual = self._has_visual_input(message)
        reference = visual_reference_intent(message)
        review = visual_review_intent(message) if reference else None
        if not has_visual and reference is None:
            return None
        if not (message.platform == MessagingPlatform.DISCORD
                and message.channel_type == ChannelType.DM
                and message.privacy_scope == PrivacyScope.PERSONAL
                and message.remote_processing_allowed
                and decision.action == RoutingAction.RESPOND
                and is_verified_owner(self.attention.profiles, message, decision.speaker_entity_id)):
            return None
        async def guard():
            if not (message.remote_processing_allowed and message.privacy_scope == PrivacyScope.PERSONAL
                    and is_verified_owner(self.attention.profiles, message, decision.speaker_entity_id)):
                return False
            try:
                return await self._visual_checkpoint_call(message, "source_current",
                    self._session_ref(message), self._hash(message.native_source_message_id),
                    message.transport_revision)
            except Exception:
                # An unverifiable revision is not permission to send pixels.
                return False
        token = VISUAL_AUTHORIZATION.set(guard)
        try:
            if not await guard():
                return None
            current = None
            historical = None
            latest = None
            manifest=validated_manifest(manifest_for(message)) if has_visual else None
            session = self._session_ref(message)
            native_hash = self._hash(message.native_source_message_id)
            if reference and reference != "unsupported":
                target = self._hash(message.reply_to_message_id) if reference == "reply" else None
                try:
                    historical = await self._visual_checkpoint_call(message,"load_reference",
                        session,message.timestamp,target,native_hash,
                        "first" if reference in {"first","first_latest"} else "latest")
                    if reference=="first_latest":
                        latest=await self._visual_checkpoint_call(message,"load_reference",
                            session,message.timestamp,None,native_hash,"latest")
                        if historical and latest and historical["native_hash"]==latest["native_hash"]:
                            latest=None
                except Exception:
                    historical=latest=None
            if has_visual:
                if manifest:
                    try:
                        await self._visual_checkpoint_call(message,"save_reference",session,
                            native_hash,message.transport_revision,message.timestamp,
                            unavailable_visual_observation("processing_failed"),manifest,True)
                    except Exception:
                        logging.getLogger("amora.incoming_vision").warning("visual_reference_pending_write_failed")
                    for entry in manifest["images"]:
                        trace("ingest",manifest,entry["number"],
                              "received" if entry.get("preview_hash") else "unavailable")
                if message.incoming_images:
                    current = await self._visual_batch(message, decision)
                else:
                    current = await self._visual_single(message)
                if current is not None and await guard():
                    try:
                        await self._visual_checkpoint_call(message,"save_reference",session,
                            native_hash,message.transport_revision,message.timestamp,current,manifest)
                    except Exception:
                        logging.getLogger("amora.incoming_vision").warning("visual_reference_write_failed")
            async def remember_current_preview():
                if not manifest or current is None or not await guard():
                    return
                supplied={i.attachment_id:i.image for i in message.incoming_images}
                if message.incoming_image is not None:
                    supplied[message.incoming_image.attachment_id]=message.incoming_image
                for attachment in manifest["images"][:3]:
                    key=cache_key(session,manifest,attachment["number"])
                    image=next((v for k,v in supplied.items() if short_hash(k)==attachment["attachment_hash"]),None)
                    if key and image is not None and await guard():
                        self.visual_previews.put(key,image)
            if not await guard():
                return None
            if reference is None:
                await remember_current_preview()
                return current if await guard() else None
            # Recheck the previous source after possibly slow current inference.
            if historical is not None:
                try:
                    valid = await self._visual_checkpoint_call(message,"source_current",session,
                        historical["native_hash"],historical["revision"])
                except Exception:
                    valid = False
                if not valid:
                    historical = None
            if not await guard():
                return None
            if review=="dispute" and historical is not None:
                # Suppress now even if persistence fails; do not elevate the user's
                # proposed correction into a new sensor observation.
                if await guard():
                    try:
                        from datetime import datetime
                        await self._visual_checkpoint_call(message,"mark_reference_disputed",
                            session,historical["native_hash"],historical["revision"],
                            datetime.fromisoformat(historical["sent_at"]),historical.get("manifest"))
                    except Exception:
                        logging.getLogger("amora.incoming_vision").warning("visual_dispute_write_failed")
                historical={**historical,"disputed":True,
                            "observation":unavailable_visual_observation("invalid_observation")}
            if not await guard():
                return None
            reinspection=None
            pixel_pair=None
            availability="not_attempted" if review else None
            if historical is not None and (review or message.incoming_image is not None):
                old_key=(session,historical["native_hash"],historical["revision"])
                async def historical_guard():
                    if not await guard():
                        return False
                    try:
                        return await self._visual_checkpoint_call(message,"source_current",*old_key)
                    except Exception:
                        return False
                if await historical_guard():
                    old_manifest=historical.get("manifest")
                    key=cache_key(session,old_manifest,1)
                    preview=self.visual_previews.get(key) if key else None
                    if (preview is not None and message.incoming_image is not None
                            and len(old_manifest["images"])==1):
                        pixel_pair=compare_pixels(preview,message.incoming_image)
                    if review and not has_visual:
                        old_token=VISUAL_AUTHORIZATION.set(historical_guard)
                        try:
                            reinspection,availability=await self._fresh_visual_review(
                                message,session,old_manifest,historical_guard)
                        finally:
                            VISUAL_AUTHORIZATION.reset(old_token)
                    if not await historical_guard():
                        self.visual_previews.discard_source(*old_key)
                        reinspection=pixel_pair=None
                        historical=None
                        availability="preview_missing" if review else None
                else:
                    self.visual_previews.discard_source(*old_key)
                    historical=None
                    availability="preview_missing" if review else None
            elif review:
                availability="preview_missing"
            if not await guard():
                return None
            # Compare with the previous preview before insertion can evict it.
            await remember_current_preview()
            if not await guard():
                return None
            if historical is not None:
                try:
                    valid=await self._visual_checkpoint_call(message,"source_current",session,
                        historical["native_hash"],historical["revision"])
                except Exception:
                    valid=False
                if not valid:
                    historical=reinspection=pixel_pair=None
            if not await guard():
                return None
            if latest is not None:
                try:
                    valid=await self._visual_checkpoint_call(message,"source_current",session,
                        latest["native_hash"],latest["revision"])
                except Exception:
                    valid=False
                if not valid:
                    latest=None
            if not await guard():
                return None
            prior = historical["observation"] if historical else None
            latest_obs=latest["observation"] if latest else None
            states = [o["status"] for o in (current,prior,reinspection,latest_obs) if o is not None]
            status = ("analyzed" if prior is not None and states and all(x=="analyzed" for x in states)
                      else "partial" if any(x in {"analyzed","partial"} for x in states)
                      else "unavailable")
            if reference=="first_latest" and latest_obs is None:
                status="partial" if any(s in {"analyzed","partial"} for s in states) else "unavailable"
            if review and reinspection is None and availability in {"fresh","partial"}:
                availability="preview_missing"
            if historical:
                reference_trace("project_historical",session,historical["native_hash"],historical["revision"],prior["status"])
            if latest:
                reference_trace("project_latest",session,latest["native_hash"],latest["revision"],latest_obs["status"])
            if manifest and current is not None:
                reference_trace("project_current",session,native_hash,message.transport_revision,current["status"])
            return {"observation_version":4,"source":"visual_reference",
                    "status":status,"reference_kind":reference,
                    **({"review_requested":True,"review_availability":availability} if review else {}),
                    **({"historical_manifest":historical["manifest"]} if historical and historical.get("manifest") else {}),
                    **({"current_manifest":manifest} if current is not None and manifest else {}),
                    **({"comparison_latest":latest_obs,"latest_observed_at":latest["observed_at"]} if latest_obs is not None else {}),
                    **({"latest_manifest":latest["manifest"]} if latest and latest.get("manifest") else {}),
                    **({"historical_disputed":True} if historical and historical.get("disputed") else {}),
                    **({"historical":prior,"observed_at":historical["observed_at"]} if historical else {}),
                    **({"current":current} if current is not None else {}),
                    **({"reinspection":reinspection} if reinspection is not None else {}),
                    **({"historical_current_pixels":pixel_pair} if pixel_pair is not None else {})}
        finally:
            VISUAL_AUTHORIZATION.reset(token)

    async def _fresh_visual_review(self,message,session,manifest,guard):
        import os
        from amora.cognition.visual_context import visual_context_for_request
        if (manifest is None or self.incoming_vision is None or not self.incoming_vision.available
                or os.getenv("AMORA_DISCORD_IMAGE_VISION","1").strip().lower() in {"0","false","off","no"}):
            return None,"preview_missing" if manifest is None else "not_attempted"
        loop=asyncio.get_running_loop()
        deadline=loop.time()+27
        count=len(manifest["images"])
        rows=[]
        attempted=False
        for entry in manifest["images"][:3]:
            number=entry["number"]
            key=cache_key(session,manifest,number)
            image=self.visual_previews.get(key) if key else None
            remaining=deadline-loop.time()
            result=unavailable_visual_observation("expired")
            if image is not None and remaining>0 and await guard():
                attempted=True
                try:
                    reference_trace("reinspection_sensor",session,manifest["message_hash"],manifest["revision"],"started")
                    raw=await asyncio.wait_for(self.incoming_vision.analyze(image,message.text),
                        timeout=remaining/(min(count,3)-number+1))
                    if not contains_transport_input(raw,image):
                        valid=visual_context_for_request(raw,remote=True,private=True,mode="reply")
                        if valid and valid.get("source")=="vision_model":
                            result=valid
                        else:
                            result=unavailable_visual_observation("invalid_observation")
                except Exception:
                    result=unavailable_visual_observation("provider_failed")
            if not await guard():
                return None,"preview_missing"
            rows.append({"image_number":number,"observation":result})
        analyzed=sum(row["observation"]["status"]=="analyzed" for row in rows)
        if not analyzed:
            return None,"sensor_failed" if attempted else "preview_missing"
        if count==1:
            return rows[0]["observation"],"fresh"
        state="analyzed" if analyzed==count else "partial"
        return {"observation_version":3,"source":"vision_batch","image_count":count,
                "images":rows,"status":state},"fresh" if state=="analyzed" else "partial"

    async def _visual_checkpoint_call(self, message, operation, *args):
        if self._use_storage_lane(message):
            return await self.storage_lane.call("visual_checkpoint", operation, *args)
        return getattr(self.visual_checkpoints, operation)(*args)

    async def _checkpointed_visual_analysis(self, message):
        import os
        from amora.cognition.visual_context import visual_context_for_request
        from .incoming_vision import valid_image_bytes
        image = message.incoming_image
        await require_visual_authorization()
        if os.getenv("AMORA_DISCORD_IMAGE_VISION", "1").strip().lower() in {"0", "false", "off", "no"}:
            return unavailable_visual_observation("unconfigured")
        content=valid_image_bytes(image)
        logging.getLogger("amora.incoming_vision").info(
            "visual_ingest_validated mime=%s byte_count=%d original_url_available=%s",
            image.content_mime.lower(),len(content),bool(image.source_url))
        del content
        session = self._session_ref(message)
        native_hash = self._hash(message.native_source_message_id)
        revision = message.transport_revision
        key = checkpoint_key(session, self._turn_id(message), native_hash, revision, image, message.text)
        args = (session, native_hash, revision, key)
        try:
            cached = await self._visual_checkpoint_call(message, "load", *args)
        except Exception:
            cached = None
        await require_visual_authorization()
        image_manifest=validated_manifest(manifest_for(message))
        if cached is not None and not contains_transport_input(cached, image):
            if image_manifest:
                trace("checkpoint_hit",image_manifest,1,"analyzed")
            logging.getLogger("amora.incoming_vision").info("visual_checkpoint_hit")
            return cached
        if self.incoming_vision is None or not self.incoming_vision.available:
            return unavailable_visual_observation("unconfigured")
        if image_manifest:
            trace("sensor_start",image_manifest,1,"started")
        result = await self.incoming_vision.analyze(image, message.text)
        await require_visual_authorization()
        validated = visual_context_for_request(result, remote=True, private=True, mode="reply")
        if validated is None or contains_transport_input(validated, image):
            return unavailable_visual_observation("invalid_observation")
        if image_manifest:
            trace("sensor_result",image_manifest,1,validated["status"])
        if validated["status"] == "analyzed":
            try:
                await self._visual_checkpoint_call(message, "save", *args, validated)
            except Exception:
                logging.getLogger("amora.incoming_vision").warning("visual_checkpoint_write_failed")
        await require_visual_authorization()
        return validated


    async def _visual_batch(self, message, decision):
        from amora.cognition.visual_context import visual_context_for_request
        # Attachment order is the only numbering authority. Include skipped
        # native images, not non-image documents in the count.
        supplied = {item.attachment_id: item for item in message.incoming_images}
        refs = [a for a in message.attachments if a.attachment_id in supplied
                or (a.media_type or '').lower().split(';', 1)[0].startswith('image/')]
        count = len(refs)
        if count < 2:
            return unavailable_visual_observation('invalid_observation')
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 27
        observations = []
        manifest=validated_manifest(manifest_for(message))
        for index, ref in enumerate(refs[:3], 1):
            item = supplied.get(ref.attachment_id)
            # Do not turn a cached owner decision into authorization for a
            # subsequent image when a binding has since been revoked.
            if not (message.remote_processing_allowed and message.privacy_scope == PrivacyScope.PERSONAL
                    and is_verified_owner(self.attention.profiles, message, decision.speaker_entity_id)):
                return None
            remaining = deadline - loop.time()
            if item is None:
                result = unavailable_visual_observation('processing_failed')
            elif remaining <= 0:
                result = unavailable_visual_observation('timeout')
            else:
                single = message.model_copy(update={'incoming_images': [], 'attachments': [ref],
                    'incoming_image': item.image, 'incoming_image_status': item.ingest_status})
                try:
                    # Reserve a fair share of the existing 27-second budget.
                    result = await asyncio.wait_for(self._visual_single(single),
                        timeout=remaining / (min(3, count) - index + 1))
                except TimeoutError:
                    result = unavailable_visual_observation('timeout')
                result = visual_context_for_request(result, remote=True, private=True, mode='reply')
                if result is None:
                    result = unavailable_visual_observation('invalid_observation')
            observations.append({'image_number': index, 'observation': result})
            if manifest:
                trace("batch_sensor_result",manifest,index,result["status"])
        if not is_verified_owner(self.attention.profiles, message, decision.speaker_entity_id):
            return None
        pair=None
        first,second=(supplied.get(ref.attachment_id) for ref in refs[:2])
        if first and second and first.image and second.image:
            await require_visual_authorization()
            pair=compare_pixels(first.image,second.image)
            await require_visual_authorization()
        analyzed = sum(row['observation']['status'] == 'analyzed' for row in observations)
        return {'observation_version': 3, 'source': 'vision_batch', 'image_count': count,
                'images': observations, **({'first_two_pixels':pair} if pair is not None else {}), 'status': 'analyzed' if analyzed == count else
                'partial' if analyzed else 'unavailable'}

    async def _visual_single(self, message):
        if not self._has_visual_input(message):
            return None

        # The transport status is a machine code, never a source of image
        # observations or conversation instructions. Preserve only a fixed
        # failure category so Amora can admit a failed image read naturally.
        ingest_status = message.incoming_image_status or ""
        if ingest_status in {
            "IMAGE_NATIVE_TOO_LARGE", "IMAGE_TOO_LARGE",
            "IMAGE_TRANSFORM_SIZE_EXCEEDED", "IMAGE_TRANSPORT_TOO_LARGE",
        }:
            failure_reason = "too_large"
        elif ingest_status == "IMAGE_UNSUPPORTED_FORMAT":
            failure_reason = "unsupported_format"
        elif ingest_status in {"IMAGE_MIME_MISMATCH", "IMAGE_SIGNATURE_INVALID", "IMAGE_EMPTY"}:
            failure_reason = "invalid_image"
        elif ingest_status.startswith("IMAGE_TRANSFORM_"):
            failure_reason = "processing_failed"
        elif ingest_status.startswith(("IMAGE_CDN_", "IMAGE_FETCH_", "IMAGE_URL_")):
            failure_reason = "download_failed"
        elif message.incoming_image is None and all(
            a.media_type and a.media_type.lower().split(";", 1)[0]
            not in {"image/png", "image/jpeg", "image/webp"}
            for a in message.attachments if a.media_type
            and a.media_type.lower().split(";", 1)[0].startswith("image/")
        ):
            failure_reason = "unsupported_format"
        else:
            failure_reason = "processing_failed"
        if (message.incoming_image is None and not ingest_status
                and (self.incoming_vision is None or not self.incoming_vision.available)):
            failure_reason = "unconfigured"
        if message.incoming_image is None:
            logging.getLogger("amora.incoming_vision").info(
                "incoming_image_unavailable reason=%s", failure_reason,
            )
            return unavailable_visual_observation(failure_reason)
        vision_started = asyncio.get_running_loop().time()
        try:
            # Inbound timeout includes this analysis; avoid blocking social reply
            # for a model outage. Never fall back to imagined pixels.
            result = await asyncio.wait_for(
                self._checkpointed_visual_analysis(message),
                timeout=27,
            )
            logging.getLogger("amora.incoming_vision").info(
                "incoming_image_analysis_result outcome=%s elapsed_ms=%d",
                result.get("status", "unknown"),
                max(0, round((asyncio.get_running_loop().time() - vision_started) * 1000)),
            )
            return result
        except Exception as exc:
            logging.getLogger("amora.incoming_vision").warning(
                "incoming_image_analysis_failed code=%s elapsed_ms=%d",
                visual_failure_reason(exc),
                max(0, round((asyncio.get_running_loop().time() - vision_started) * 1000)),
            )
            return unavailable_visual_observation(visual_failure_reason(exc))

    def _queue_outbound(
        self,
        message: InboundMessage,
        decision,
        text: str,
        *,
        metadata: dict[str, object],
        reason_codes: list[str],
    ) -> OutboundMessage:
        # Promotion to KNOWN happens only after the shared attention layer has
        # established that this message deserves a response. A guild catalog by
        # itself never writes perceptual memory.
        message = self.expression_memory.observe_relevant(message, decision)
        self.visual_enrichment.observe_policy(message, decision)
        state = self.conversation.state() if hasattr(self.conversation, "state") else {}
        emotion_profile = str(state.get("last_emotion_profile") or "") if isinstance(state, dict) else ""
        recent = list(self._recent_expressions.get(self._conversation_key(message), ()))
        modality = self.response_modality.select(
            message,
            text,
            emotion_profile=emotion_profile,
            recent_expression_ids=recent,
        )
        transport_expressions = [item.model_dump(mode="json") for item in modality.expressions]
        safe_scores = {
            candidate.modality.value: round(float(candidate.utility), 4)
            for candidate in modality.candidates
        }
        known_available_count = sum(
            1 for item in message.available_expressions
            if item.kind == ExpressionKind.STICKER and item.known_to_amora
        )
        augmented_metadata = {
            **metadata,
            "response_modality": modality.modality.value,
            "response_modality_reason_codes": list(modality.reason_codes),
            "response_modality_scores": safe_scores,
            "expression_count": len(modality.expressions),
            "known_available_expression_count": min(64, known_available_count),
            "recent_expression_count": len(recent),
            # Delivery-private transport payload. This field is persisted locally
            # and consumed by the worker; it is never copied into CognitiveRequest.
            "transport_expressions": transport_expressions,
        }
        outbound = super()._queue_outbound(
            message,
            decision,
            modality.text,
            metadata=augmented_metadata,
            reason_codes=[*reason_codes, *modality.reason_codes],
        )
        if modality.expressions:
            self._remember_expressions(message, modality.expressions)
            return outbound.model_copy(update={"expressions": list(modality.expressions)})
        return outbound

    @staticmethod
    def _conversation_key(message: InboundMessage) -> str:
        return f"{message.platform.value}:{message.account_scope}:{message.conversation_id}"

    def _remember_expressions(self, message: InboundMessage, expressions) -> None:
        key = self._conversation_key(message)
        history = self._recent_expressions.get(key)
        if history is None:
            if len(self._recent_expressions) >= self._MAX_RECENT_CONVERSATIONS:
                oldest = next(iter(self._recent_expressions), None)
                if oldest is not None:
                    self._recent_expressions.pop(oldest, None)
            history = deque(maxlen=self._RECENT_EXPRESSIONS_PER_CONVERSATION)
            self._recent_expressions[key] = history
        for expression in expressions:
            native_id = str(expression.native_id)
            if native_id:
                history.append(native_id)
