"""Explicit commands from the authenticated local operator, never from a model."""
from datetime import datetime, timezone
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Label = Annotated[str, Field(min_length=1, max_length=96, pattern=r"\S")]
Line = Annotated[str, Field(min_length=1, max_length=1200, pattern=r"\S")]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Character(Input):
    id: UUID
    name: Label
    human_only: bool = False


class Campaign(Input):
    id: UUID
    title: Label
    characters: list[Character] = Field(min_length=1, max_length=24)

    @field_validator("characters")
    @classmethod
    def distinct(cls, characters):
        if len({p.id for p in characters}) != len(characters):
            raise ValueError("duplicate character ID")
        return characters


class Evidence(Input):
    id: UUID
    scene: Label
    subject: UUID
    kind: Literal["observation", "report", "hypothesis", "question", "relationship", "correction", "withdrawal"]
    text: Line
    audience: list[UUID] = Field(max_length=24)
    happened_at: datetime | None = None
    learned_at: datetime | None = None
    share_with_provider: bool = False
    world_visible: bool = False
    effect: Literal["none", "supports_trust", "undermines_trust"] = "none"
    parents: list[UUID] = Field(default_factory=list, max_length=8)

    @field_validator("happened_at", "learned_at")
    @classmethod
    def utc(cls, value):
        if value is None:
            return None
        if value.utcoffset() is None:
            raise ValueError("timestamp requires timezone")
        return value.astimezone(timezone.utc)

    @model_validator(mode="after")
    def validate_evidence(self):
        if len(set(self.audience)) != len(self.audience) or len(set(self.parents)) != len(self.parents):
            raise ValueError("duplicate audience or parent")
        if self.kind in {"correction", "withdrawal"} and len(self.parents) != 1:
            raise ValueError("revision requires one parent")
        if self.effect != "none" and self.kind not in {"observation", "report", "correction"}:
            raise ValueError("consequences require evidence")
        if self.id in self.parents:
            raise ValueError("event cannot reference itself")
        if self.happened_at and self.learned_at and self.happened_at > self.learned_at:
            raise ValueError("event cannot be learned before it happens")
        return self


class Recall(Input):
    query: Annotated[str, Field(min_length=1, max_length=800)]
    subject: UUID | None = None
    before: datetime | None = None
    provider: Literal["inferway", "groq", "gemini", "numes"] | None = None
    allow_processing: bool = False

    @field_validator("before")
    @classmethod
    def utc(cls, value):
        return Evidence.utc(value)


class OpenEvidence(Input):
    ids: list[UUID] = Field(min_length=1, max_length=8)


class Control(Input):
    expected_revision: int = Field(ge=0)
    scene: Label
    role: Literal["narrator", "character", "observer"]
    controlled: UUID | None = None
    paused: bool = True

    @model_validator(mode="after")
    def validate_role(self):
        if (self.role == "character") != (self.controlled is not None):
            raise ValueError("character role requires exactly one character")
        return self


class Rule(Input):
    id: UUID
    character: UUID
    target: UUID
    clues: list[Label] = Field(min_length=2, max_length=4)
    decision: Label
    emotion: Literal["alívio", "medo", "alegria", "cautela", "surpresa"]
    relationship: Literal["confiança", "dúvida", "cuidado", "promessa", "distância", "parentesco"]

    @field_validator("clues")
    @classmethod
    def distinct_clues(cls, clues):
        if len({text.casefold() for text in clues}) != len(clues):
            raise ValueError("rules require distinct clues")
        return clues


class Step(Input):
    id: UUID
    expected_revision: int = Field(ge=0)
    count: int = Field(default=1, ge=1, le=3)


class Compact(Input):
    query: Annotated[str, Field(min_length=1, max_length=800)]
