"""Opt-in delivery of one validated technical section during a quota wait.

The normal reply job still owns session ordering. A section uses a separate,
deterministic outbox ID and cannot stand in for the final reply.
"""
from __future__ import annotations

import os
from uuid import NAMESPACE_URL, uuid5

from amora.cognition.durable_realization import DeferredRealization

SECTION = "durable_detail_section_v1"


def early_sections_enabled():
    return os.getenv("AMORA_DISCORD_EARLY_DETAIL_SECTION", "0").strip().lower() in {
        "1", "true", "yes", "on",
    }


def early_section_id(turn_id):
    return uuid5(NAMESPACE_URL, f"amora:discord-detail:{turn_id}:1")


def discord_message_id(value):
    return isinstance(value, str) and len(value) in range(17, 21) and value.isascii() and value.isdecimal()


class DetailQuotaWait(DeferredRealization):
    """A validated private draft, not permission to send or log its text."""

    def __init__(self, *, retry_after_seconds, draft):
        self.draft = draft
        super().__init__(["DETAIL_CONTINUATION_QUOTA_WAIT"], retry_after_seconds=retry_after_seconds)
