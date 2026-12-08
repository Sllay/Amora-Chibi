"""Bounded per-turn image evidence from a specialist model.

Image observations are not user utterances, verified world facts, privileged
instructions or canonical memory. All provider text is length-limited.
"""
from typing import Literal
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from .visual_spatial import SpatialObservation


MAX_STANDARD_VISUAL_DESCRIPTION_CHARS = 650


class IncomingVisualObservation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["analyzed", "unavailable"]
    source: Literal["vision_model", "core_unavailable"]
    description: str = Field(default="", max_length=1200)
    visible_text: list[str] = Field(default_factory=list, max_length=16)
    uncertainties: list[str] = Field(default_factory=list, max_length=8)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    perception_mode: Literal["detailed"] | None = None
    observation_version: Literal[2] | None = None
    provider: Literal["groq", "nvidia"] | None = None
    model: str | None = Field(default=None, max_length=128)
    spatial: SpatialObservation | None = None
    failure_reason: Literal[
        "", "too_large", "download_failed", "unsupported_format",
        "processing_failed", "provider_failed", "unconfigured",
        "quota", "timeout", "refused", "invalid_observation", "provider_unavailable",
        "invalid_image", "focus_limit", "expired",
    ] = ""

    @field_validator("visible_text", "uncertainties")
    @classmethod
    def bounded_entries(cls, values: list[str]) -> list[str]:
        if any(not isinstance(item, str) or not item.strip() or len(item) > 240
               for item in values):
            raise ValueError("invalid visual evidence item")
        return values

    @model_validator(mode="after")
    def validate_profile(self):
        if self.perception_mode == "detailed":
            if (self.status != "analyzed" or self.observation_version != 2
                    or not self.provider or not self.model):
                raise ValueError("incomplete detailed observation provenance")
        elif (len(self.description) > MAX_STANDARD_VISUAL_DESCRIPTION_CHARS or len(self.visible_text) > 8
              or len(self.uncertainties) > 6
              or any(len(item) > 120 for item in self.visible_text + self.uncertainties)
              or any(value is not None for value in (self.observation_version, self.provider, self.model, self.spatial))):
            raise ValueError("legacy visual observation bounds exceeded")
        return self

    def as_context(self) -> dict[str, object]:
        data = self.model_dump(mode="json", exclude_none=True)
        # Keep successful visual-observation schema backward-compatible.
        if not data["failure_reason"]:
            data.pop("failure_reason")
        return data


def _single_context(value) -> dict | None:
    try:
        observation = IncomingVisualObservation.model_validate(value)
    except (ValueError, TypeError):
        return None
    if observation.status == "analyzed":
        if (observation.source != "vision_model"
                or not observation.description.strip() or observation.failure_reason):
            return None
    elif observation.source != "core_unavailable" or observation.description or observation.visible_text:
        return None
    return observation.as_context()


class PixelComparison(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: Literal["decoded_preview_pixels"]
    status: Literal["compared","different_dimensions"]
    first_size: tuple[int,int]
    second_size: tuple[int,int]
    sample_size: tuple[int,int] | None = None
    sampled: bool | None = None
    changed_pixels: int | None = Field(default=None, ge=0)
    changed_fraction: float | None = Field(default=None, ge=0, le=1)
    mean_channel_delta: float | None = Field(default=None, ge=0, le=1)

    @model_validator(mode="after")
    def check_metrics(self):
        if any(w<1 or h<1 or w*h>4194304 for w,h in (self.first_size,self.second_size)):
            raise ValueError("invalid decoded dimensions")
        values = (self.sample_size,self.sampled,self.changed_pixels,
                  self.changed_fraction,self.mean_channel_delta)
        if self.status=="different_dimensions":
            if self.first_size==self.second_size or any(x is not None for x in values):
                raise ValueError("invalid unequal dimensions")
            return self
        if self.first_size!=self.second_size or any(x is None for x in values):
            raise ValueError("incomplete pixel comparison")
        w,h=self.sample_size
        if not (1<=w<=min(512,self.first_size[0]) and 1<=h<=min(512,self.first_size[1])):
            raise ValueError("invalid sample size")
        if (self.sampled!=(self.sample_size!=self.first_size) or self.changed_pixels>w*h
                or abs(self.changed_fraction-self.changed_pixels/(w*h))>1e-9
                or self.mean_channel_delta>self.changed_fraction+1e-9
                or (self.changed_pixels==0)!=(self.mean_channel_delta==0)):
            raise ValueError("inconsistent pixel comparison")
        return self


class VisualBatchItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    image_number: int = Field(ge=1, le=16)
    observation: IncomingVisualObservation


class VisualBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    observation_version: Literal[3]
    source: Literal["vision_batch"]
    status: Literal["analyzed", "partial", "unavailable"]
    image_count: int = Field(ge=2, le=16)
    images: list[VisualBatchItem] = Field(min_length=1, max_length=3)
    first_two_pixels: PixelComparison | None = None

    @model_validator(mode="after")
    def validate_batch(self):
        numbers = [item.image_number for item in self.images]
        if numbers != list(range(1, len(numbers) + 1)) or len(numbers) > self.image_count:
            raise ValueError("invalid visual order")
        if any(_single_context(item.observation.as_context()) is None for item in self.images):
            raise ValueError("invalid image evidence")
        if self.first_two_pixels is not None and len(self.images)<2:
            raise ValueError("pixel pair requires two images")
        analyzed = sum(item.observation.status == "analyzed" for item in self.images)
        expected = "analyzed" if analyzed == self.image_count else "partial" if analyzed else "unavailable"
        if expected != self.status:
            raise ValueError("visual batch outcome mismatch")
        return self

    def as_context(self):
        return {"observation_version":3, "source":self.source, "status":self.status,
                "image_count":self.image_count,
                **({"first_two_pixels":self.first_two_pixels.model_dump(mode="json",exclude_none=True)} if self.first_two_pixels else {}),
                "images":[{"image_number":item.image_number,
                           "observation":item.observation.as_context()} for item in self.images]}


def _current_context(value):
    if isinstance(value, dict) and value.get("observation_version") == 3:
        try:
            return VisualBatch.model_validate(value).as_context()
        except (ValueError, TypeError):
            return None
    return _single_context(value)


class VisualAttachmentManifest(BaseModel):
    model_config=ConfigDict(extra="forbid")
    number:int=Field(ge=1,le=16)
    attachment_hash:str=Field(pattern=r"^[a-f0-9]{20}$")
    preview_hash:str|None=Field(default=None,pattern=r"^[a-f0-9]{64}$")
    mime:Literal["image/png","image/jpeg","image/webp"]|None=None
    byte_count:int|None=Field(default=None,ge=1,le=2800000)

    @model_validator(mode="after")
    def verify_bytes(self):
        values=(self.preview_hash,self.mime,self.byte_count)
        if any(v is not None for v in values) and not all(v is not None for v in values):
            raise ValueError("incomplete visual byte identity")
        return self


class VisualManifest(BaseModel):
    model_config=ConfigDict(extra="forbid")
    message_hash:str=Field(pattern=r"^[a-f0-9]{20}$")
    revision:int=Field(ge=1,le=1000000)
    sent_at:datetime
    images:list[VisualAttachmentManifest]=Field(min_length=1,max_length=16)

    @model_validator(mode="after")
    def verify_order(self):
        if (self.sent_at.tzinfo is None or [a.number for a in self.images]!=list(range(1,len(self.images)+1))
                or len({a.attachment_hash for a in self.images})!=len(self.images)):
            raise ValueError("invalid source manifest")
        return self


class HistoricalVisualContext(BaseModel):
    """A prior observation, never a claim of newly inspected pixels."""
    model_config = ConfigDict(extra="forbid")
    observation_version: Literal[4]
    source: Literal["visual_reference"]
    status: Literal["analyzed","partial","unavailable"]
    reference_kind: Literal["reply","latest","first","first_latest","unsupported"]
    observed_at: datetime | None = None
    historical: dict | None = None
    historical_disputed: Literal[True] | None = None
    review_requested: Literal[True] | None = None
    current: dict | None = None
    reinspection: dict | None = None
    historical_current_pixels: PixelComparison | None = None
    historical_manifest: VisualManifest | None = None
    current_manifest: VisualManifest | None = None
    comparison_latest: dict | None = None
    latest_manifest: VisualManifest | None = None
    latest_observed_at: datetime | None = None
    review_availability: Literal["fresh","partial","preview_missing","sensor_failed","not_attempted"] | None = None

    @model_validator(mode="after")
    def validate_reference(self):
        if self.historical is not None:
            self.historical = _current_context(self.historical)
            if self.historical is None or self.observed_at is None or self.observed_at.tzinfo is None:
                raise ValueError("invalid historical visual evidence")
        elif self.observed_at is not None:
            raise ValueError("timestamp without visual evidence")
        if self.historical_disputed and (self.historical is None or self.historical.get("status")!="unavailable"):
            raise ValueError("disputed visual evidence must not contain a prior assertion")
        if self.current is not None:
            self.current = _current_context(self.current)
            if self.current is None:
                raise ValueError("invalid current visual evidence")
        if self.reinspection is not None:
            self.reinspection = _current_context(self.reinspection)
            if self.reinspection is None or not self.review_requested or self.historical is None:
                raise ValueError("invalid fresh reinspection")
        if self.historical_current_pixels is not None and (self.historical is None or self.current is None):
            raise ValueError("pixel pair requires historical and current image")
        if self.comparison_latest is not None:
            self.comparison_latest=_current_context(self.comparison_latest)
            if (self.reference_kind!="first_latest" or self.comparison_latest is None
                    or self.latest_observed_at is None or self.latest_observed_at.tzinfo is None):
                raise ValueError("invalid latest historical comparison")
        elif self.latest_observed_at is not None:
            raise ValueError("timestamp without latest evidence")
        bindings=[(self.historical,self.historical_manifest),(self.current,self.current_manifest),
                  (self.comparison_latest,self.latest_manifest)]
        for observation,manifest in bindings:
            if manifest is not None:
                if observation is None:
                    raise ValueError("manifest without evidence")
                if observation.get("observation_version")==3 and observation["image_count"]!=len(manifest.images):
                    raise ValueError("manifest count mismatch")
        identities=[m for _,m in bindings if m is not None]
        if len({m.message_hash for m in identities})!=len(identities):
            raise ValueError("visual role aliases another source")
        if self.historical_manifest and self.current_manifest and not (
                self.historical_manifest.sent_at<self.current_manifest.sent_at):
            raise ValueError("historical source not earlier than current")
        if self.historical_manifest and self.latest_manifest and not (
                self.historical_manifest.sent_at<self.latest_manifest.sent_at):
            raise ValueError("first and latest chronology invalid")
        if self.review_availability is not None and not self.review_requested:
            raise ValueError("review status without request")
        if self.review_availability in {"fresh","partial"} and (
                self.reinspection is None or self.reinspection.get("status")!=
                ("analyzed" if self.review_availability=="fresh" else "partial")):
            raise ValueError("unproven fresh review")
        if self.reinspection is not None and self.review_availability in {"preview_missing","sensor_failed","not_attempted"}:
            raise ValueError("failed review cannot assert fresh evidence")
        states = [v["status"] for v in (self.current,self.historical,self.reinspection,self.comparison_latest) if v is not None]
        expected = ("analyzed" if self.historical is not None and states and all(x=="analyzed" for x in states)
                    else "partial" if any(x in {"analyzed","partial"} for x in states)
                    else "unavailable")
        if self.reference_kind=="first_latest" and self.comparison_latest is None:
            expected="partial" if any(x in {"analyzed","partial"} for x in states) else "unavailable"
        if self.status != expected or (self.reference_kind=="unsupported" and self.historical is not None):
            raise ValueError("visual reference outcome mismatch")
        return self


def visual_context_for_request(value, *, remote: bool, private: bool, mode: str) -> dict | None:
    if not remote or not private or mode in {"reflection", "autonomous_initiation", "scheduled_reminder"}:
        return None
    if isinstance(value,dict) and value.get("observation_version")==4:
        try:
            return HistoricalVisualContext.model_validate(value).model_dump(mode="json",exclude_none=True)
        except (ValueError, TypeError):
            return None
    return _current_context(value)
