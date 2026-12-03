"""Authorized durable text generation: rolling inactivity and separate hard cap.

No timeout policy is granted by user metadata. No raw model output is retained.
"""
from __future__ import annotations

import asyncio
from contextvars import ContextVar
from dataclasses import dataclass
import os
import re
from time import perf_counter

from .numes_stream_diagnostics import ACTIVE_NUMES_LIVENESS, NumesConnectionLiveness


@dataclass(frozen=True)
class ActivityBudget:
    level: str
    idle_seconds: float
    deadline: float

    def remaining(self):
        return max(0.0, self.deadline - perf_counter())


ACTIVE_DURABLE_ACTIVITY: ContextVar[ActivityBudget | None] = ContextVar(
    "amora_durable_activity", default=None)


def activity_settings():
    flag = os.getenv("AMORA_DURABLE_ACTIVITY_TIMEOUT", "0").strip()
    if flag not in {"0", "1"}:
        raise ValueError("INVALID_DURABLE_ACTIVITY_FLAG")
    if flag == "0":
        return None
    raw = os.getenv("AMORA_DURABLE_ACTIVITY_MAX_SECONDS", "480").strip()
    if not raw.isdecimal() or not 180 <= int(raw) <= 900:
        raise ValueError("INVALID_DURABLE_ACTIVITY_MAX_SECONDS")
    return int(raw)


def activity_level(text):
    # Local classification, no extra model call. Explicit design/analysis
    # requests and lengthy multi-part instructions receive more tolerance.
    words = text.casefold()
    if len(text) >= 1200 or re.search(
        r"\b(?:desenvolv[ae]|arquitetura|diagn[oó]stico|an[aá]lise detalhada|"
        r"pesquisa aprofundada|documenta[cç][aã]o|especifica[cç][aã]o|"
        r"sem resumir|n[aã]o resuma|implemente)\b", words):
        return "high", 180.0
    if len(text) >= 300 or re.search(
        r"\b(?:explique|compare|planeje|analise|calcule|adicione|adiciona|"
        r"inclua|corrija|investigue|elabore)\b", words):
        return "medium", 150.0
    return "low", 120.0


def new_activity_budget(text):
    maximum = activity_settings()
    if maximum is None:
        return None
    level, idle = activity_level(text)
    return ActivityBudget(level, idle, perf_counter() + maximum)


class ActivityTimeout(asyncio.TimeoutError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def next_deadline(*, started, last_progress, idle_seconds, hard_deadline):
    # Keepalive/header/empty delta are not model progress.
    return min(hard_deadline, (last_progress if last_progress is not None else started)
               + idle_seconds)


async def await_active_numes(awaitable, *, idle_seconds, absolute_seconds):
    """Wait on the SAME task; a stale timer always rechecks recent progress.

    Only the authorized dispatcher invokes this policy. No repeated request,
    no extra fallback reservation, no heartbeat-only deadline extension.
    """
    liveness = NumesConnectionLiveness()
    liveness.activity_read_timeout = idle_seconds + 5.0
    started = perf_counter()
    hard_deadline = started + absolute_seconds
    marker = ACTIVE_NUMES_LIVENESS.set(liveness)
    try:
        task = asyncio.create_task(awaitable)
    finally:
        ACTIVE_NUMES_LIVENESS.reset(marker)
    try:
        while True:
            if task.done():
                return task.result()
            now = perf_counter()
            if now >= hard_deadline:
                raise ActivityTimeout("PROVIDER_ABSOLUTE_TIMEOUT")
            deadline = next_deadline(started=started, last_progress=liveness.last_progress,
                idle_seconds=idle_seconds, hard_deadline=hard_deadline)
            if now >= deadline:
                raise ActivityTimeout("PROVIDER_IDLE_TIMEOUT")
            # asyncio.wait does not cancel the task on timeout. Progress
            # received while this wait is pending is checked on the next loop.
            await asyncio.wait({task}, timeout=deadline - now)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
