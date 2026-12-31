"""Opt-in C5 runner for the existing attested zero-spend test binding.

Only Core and the isolated Inferway HTTP route are real. No Discord connection,
no other providers, no redirects, no retry on transport errors. State is
synthetic and disposable. Baseline and candidate run in separate processes.
"""
import argparse
import asyncio
from contextvars import ContextVar
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
import os
import re
import socket
from unittest.mock import patch
from pathlib import Path
import sys
import tempfile
from time import perf_counter

import httpx

from c5_dm_offline import LiveDeliveryError, run

EXPECTED_MODEL = "qwen/qwen4-35b-a3b-uncensored"
ENDPOINT = "https://api.inferway.ai/v1/chat/completions"
TEST_BINDING = "AMORA_TEST_INFERWAY_API_KEY"
APPROVED_CORPUS_SHA256 = "50f551f5716d3ad034f24e010d28f6a8391fc42952002940467492576beef5b7"
BASE_REVISION = "540c8b86e8daf01faae0259b373736c3611da2b3"
CANDIDATE_REVISION = "e211501ef0dfe10c2b58c572f4cce31451c6b605"
APPROVED_REVISIONS = frozenset({BASE_REVISION, CANDIDATE_REVISION})
_ALLOWED_HTTP = ContextVar("allowed_inferway_egress", default=False)


def provider_integer(token):
    # Keep signed zero distinguishable so a negative cost signal cannot
    # silently become native integer 0 during JSON decoding.
    return Decimal(token) if token == "-0" else int(token)


def reject_json_constant(_token):
    raise ValueError("invalid JSON number")


def network_guard(event, _args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto"} and not _ALLOWED_HTTP.get():
        raise RuntimeError("non-Inferway network forbidden in C5")


class LiveTransportError(RuntimeError):
    """A controlled stop from the pinned transport, without response content."""


class InferwayOnly:
    expected_model = EXPECTED_MODEL

    def __init__(self, send, budget, *, require_explicit_zero=False, case_ids=None, allow_rewrite=False, defer_free_ledger=False):
        self.send = send
        self.require_explicit_zero = require_explicit_zero
        self.defer_free_ledger = defer_free_ledger
        self.case_ids = frozenset(case_ids) if case_ids is not None else None
        self.allow_rewrite = allow_rewrite
        self.case_attempts = {}
        self.budget = budget
        self.failure = None
        self.attempts = 0
        self.receipts = []
        self.response_diagnostics = []
        self.interrupted_dispatch = None
        self.completed_cases = []
        self.seen_request_ids = set()

    def stop(self, reason):
        self.failure = reason
        raise LiveTransportError(reason)

    def require_healthy(self):
        if self.failure:
            raise LiveTransportError(self.failure)

    async def post(self, url, *, headers, payload, case_id=None, attempt=None):
        self.require_healthy()
        if url != ENDPOINT or payload.get("model") != EXPECTED_MODEL:
            self.stop("route or model changed before dispatch")
        if self.budget <= 0:
            self.stop("C5 request ceiling reached")
        if self.case_ids is not None:
            if not isinstance(case_id, str) or case_id not in self.case_ids:
                self.stop("C5 case request sequence rejected before dispatch")
            previous = self.case_attempts.get(case_id, 0)
            if previous == 0:
                allowed = "initial"
            elif previous == 1 and self.allow_rewrite:
                allowed = "rewrite"
            else:
                allowed = None
            if allowed is None or attempt != allowed:
                self.stop("C5 case request sequence rejected before dispatch")
            self.case_attempts[case_id] = previous + 1
        self.budget -= 1
        self.attempts += 1
        marker = _ALLOWED_HTTP.set(True)
        started = perf_counter()
        try:
            # Qwen4 thinks by default; keep the same small dialogue budget
            # and realization contract on both arms with reasoning disabled.
            response = await self.send(url, headers=headers, json={**payload, "reasoning_effort": "none"})
        except asyncio.CancelledError:
            # A Core timeout may cancel the HTTP await before a receipt exists.
            # Preserve the case and attempt, but never infer the remote outcome.
            self.interrupted_dispatch = {"case_id": case_id, "attempt": attempt,
                                         "elapsed_ms": (perf_counter() - started) * 1000}
            self.failure = "Inferway dispatch cancelled before receipt; no retry"
            raise
        except httpx.HTTPError:
            self.stop("Inferway transport failed; no retry")
        finally:
            _ALLOWED_HTTP.reset(marker)
        if response.status_code != 200:
            delay = response.headers.get("Retry-After", "")
            delay_note = f"; Retry-After {delay}s" if delay.isdecimal() else ""
            self.stop(f"Inferway HTTP {response.status_code}{delay_note}; no retry")
        try:
            body = response.json(parse_float=Decimal, parse_int=provider_integer,
                                 parse_constant=reject_json_constant, object_pairs_hook=unique_json_fields)
        except (ValueError, InvalidOperation, RecursionError):
            self.stop("Inferway response not JSON")
        if not isinstance(body, dict) or body.get("error") or body.get("model") != EXPECTED_MODEL:
            self.stop("Inferway payload error or model mismatch")
        usage = body.get("usage")
        if not isinstance(usage, dict):
            self.stop("Inferway usage metadata missing")
        cost_confirmed = False
        for value in (response.headers.get("X-Inferway-Cost"), body.get("cost"), usage.get("cost")):
            if value is not None:
                try:
                    amount = Decimal(str(value))
                    valid = amount.is_zero() and not amount.is_signed()
                except InvalidOperation:
                    valid = False
                if not valid:
                    self.stop("nonzero or unreadable Inferway cost metadata")
                cost_confirmed = True
        # The single control may be reconciled afterward by request ID.
        # Once the batch starts, missing cost must stop further dispatches.
        request_id = response.headers.get("X-Request-ID") or body.get("id")
        if not isinstance(request_id, str) or not re.fullmatch(r"[^\s\x00-\x1f\x7f\ud800-\udfff]+", request_id):
            request_id = None
        record = {"request_id": request_id, "model": EXPECTED_MODEL, "status": response.status_code}
        if case_id is not None:
            record["case_id"] = case_id
        if attempt is not None:
            record["attempt"] = attempt
        if cost_confirmed:
            record["cost_signal"] = 0
        self.receipts.append(record)
        # Diagnose shape only; never copy returned content or reasoning into evidence.
        choices = body.get("choices")
        choice = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
        message = choice.get("message")
        message = message if isinstance(message, dict) else {}
        finish = choice.get("finish_reason")
        role = message.get("role")
        content = message.get("content")
        has_content = isinstance(content, str) and bool(content.strip())
        frame_shape = None
        structured = False
        if has_content:
            try:
                decoded = json.loads(content)
                structured = isinstance(decoded, dict)
                if structured:
                    moves = decoded.get("moves")
                    closing = decoded.get("closing")
                    if isinstance(moves, list) and 1 <= len(moves) <= 5 and all(
                        isinstance(m, dict) and isinstance(m.get("text"), str) and len(m["text"]) <= 1200 for m in moves
                    ):
                        from amora.cognition.realization import genuine_questions
                        text = " ".join(m["text"].strip() for m in moves)
                        frame_shape = {
                            "closing": closing if closing in ("none", "statement", "question") else "other",
                            "question_count": max(len(genuine_questions(text)), sum(len(genuine_questions(m["text"])) for m in moves)),
                            "question_move_count": sum(m.get("kind") in ("ask_followup", "ask_question", "request_more") for m in moves),
                            "last_move_has_question": bool(genuine_questions(moves[-1]["text"])),
                        }
            except (ValueError, RecursionError):
                pass
        self.response_diagnostics.append({
            "finish": finish if finish in ("stop", "length", "content_filter", "tool_calls") else "other",
            "role": role if role in ("assistant", "tool") else "other",
            "content_present": has_content,
            "json_object": structured,
            **({"frame_shape": frame_shape} if frame_shape is not None else {}),
        })
        if self.require_explicit_zero or self.defer_free_ledger:
            if not cost_confirmed and not self.defer_free_ledger:
                self.stop("Inferway batch cost metadata missing; no retry")
            if request_id is None:
                self.stop("Inferway batch request ID missing or invalid; no retry")
            if request_id in self.seen_request_ids:
                self.stop("Inferway batch request ID repeated; no retry")
            self.seen_request_ids.add(request_id)
        return response


def binding_present(env):
    return TEST_BINDING in env and bool(env[TEST_BINDING])


def write_failed_evidence(args, transport, error):
    """Preserve successful earlier receipts, without admitting a failed run."""
    base = args.out.name + ".failed"
    path = args.out.with_name(base + ".json")
    try:
        stream = open(path, "x", encoding="utf-8",
                      opener=lambda name, flags: os.open(name, flags, 0o600))
    except FileExistsError:
        stream = tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=args.out.parent,
            prefix=base + ".", suffix=".json", delete=False,
        )
    with stream:
        evidence = {"released": False,
                    "reason": transport.failure or (error.reason if isinstance(error, LiveDeliveryError) else str(error)),
                    "http_attempts": transport.attempts,
                    "private_receipts": [{**r, "revision": args.revision}
                                         for r in transport.receipts]}
        if transport.response_diagnostics:
            evidence["response_diagnostics"] = transport.response_diagnostics
        if isinstance(error, LiveDeliveryError) and error.delivery_diagnostics is not None:
            evidence["delivery_diagnostics"] = error.delivery_diagnostics
        if transport.interrupted_dispatch is not None:
            evidence["interrupted_dispatch"] = transport.interrupted_dispatch
        if transport.completed_cases:
            evidence["partial_cases"] = transport.completed_cases
            evidence["revision"] = args.revision
        json.dump(evidence, stream)


def require_rewrite_scope(args):
    if getattr(args, "defer_free_ledger", False) and args.control_verdict is None:
        raise ValueError("--defer-free-ledger requires the reconciled real control and free-only binding")
    control_rewrite = getattr(args, "candidate_control_rewrite", False)
    if control_rewrite:
        if (not args.rewrite or canonical_revision(args.revision) != CANDIDATE_REVISION
                or (args.control_verdict is None and getattr(args, "case", None) != "casual-01")
                or (args.control_verdict is not None and getattr(args, "case", None) is not None)):
            raise ValueError("candidate control rewrite requires the explicitly authorized candidate and control case")
    elif args.rewrite and (args.control_verdict is None or canonical_revision(args.revision) != CANDIDATE_REVISION):
        raise ValueError("--rewrite is only allowed for the admitted candidate batch")


async def send_with_scoped_dns(send, *args, **kwargs):
    """Propagate the existing egress permission into the DNS worker only.

    asyncio's default getaddrinfo uses run_in_executor without copying
    ContextVars; the audit hook would otherwise block the approved request.
    Other tasks still have their own (denied) context.
    """
    loop = asyncio.get_running_loop()
    async def contextual_getaddrinfo(host, port, *, family=0, type=0, proto=0, flags=0):
        return await asyncio.to_thread(socket.getaddrinfo, host, port, family, type, proto, flags)
    with patch.object(loop, "getaddrinfo", contextual_getaddrinfo):
        return await send(*args, **kwargs)


async def execute(args, cases):
    require_rewrite_scope(args)
    if getattr(args, "candidate_control_rewrite", False) and args.control_verdict is None:
        if [c.get("id") for c in cases] != ["casual-01"]:
            raise ValueError("candidate control rewrite accepts exactly the pinned control case")
    # The original method bypasses the probe's HTTP interception exactly once.
    direct_post = httpx.AsyncClient.post
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=40) as client:
        async def send(*a, **kw):
            return await send_with_scoped_dns(direct_post, client, *a, **kw)

        transport = InferwayOnly(
            send,
            len(cases) * (2 if args.rewrite else 1),
            require_explicit_zero=args.control_verdict is not None,
            case_ids=[case["id"] for case in cases],
            allow_rewrite=args.rewrite,
            defer_free_ledger=getattr(args, "defer_free_ledger", False),
        )
        try:
            with tempfile.TemporaryDirectory(prefix="c5-live-private-") as root:
                data = await run(cases, Path(root), 1, live_transport=transport)
            transport.require_healthy()
        except (LiveDeliveryError, LiveTransportError) as exc:
            if isinstance(exc, LiveDeliveryError) and transport.failure:
                exc.add_note(transport.failure)
            try:
                write_failed_evidence(args, transport, exc)
            except OSError:
                # A diagnostic write must never hide the real failure.
                exc.add_note("C5 failed evidence could not be written")
            raise
        data["private_receipts"] = transport.receipts
        return data


def unique_json_fields(pairs):
    fields = {}
    for key, value in pairs:
        if key in fields:
            raise ValueError("duplicate JSON field")
        fields[key] = value
    return fields


def canonical_revision(revision):
    if not isinstance(revision, str) or not re.fullmatch(r"[a-f0-9]{7,40}", revision):
        raise ValueError("invalid C5 revision")
    matches = [approved for approved in APPROVED_REVISIONS if approved.startswith(revision)]
    if len(matches) != 1:
        raise ValueError("C5 revision is not one of the approved commits")
    return matches[0]


def require_control_verdict(verdict_file, corpus, revision, *, allow_candidate_control_rewrite=False):
    """Consume only the verdict produced by the offline receipt reconciler."""
    try:
        verdict = json.loads(verdict_file.read_text(encoding="utf-8"), object_pairs_hook=unique_json_fields)
        if (not isinstance(verdict, dict) or verdict.get("fictional", False) is not False
                or verdict.get("released") is not True or verdict.get("reasons") != []):
            raise ValueError
        summary = verdict["summary"]
        revisions = summary["revisions"]
        if (not isinstance(revisions, list) or len(revisions) != 2
                or {canonical_revision(r) for r in revisions} != APPROVED_REVISIONS):
            raise ValueError
        canonical_revision(revision)
        counted = summary["control_receipts"]
        control_ok = type(counted) is int and (counted == 2 or (
            allow_candidate_control_rewrite and counted == 3
            and summary.get("control_rewrite_authorized") is True
            and type(summary.get("candidate_control_rewrites")) is int
            and summary["candidate_control_rewrites"] == 1))
        if (summary["model"] != EXPECTED_MODEL or not control_ok
                or summary["expected_pairs"] != 28 or summary["expected_initial_calls"] != 56
                or summary["max_rewrites"] != 28 or summary["cost_zero_explicit"] is not True
                or summary["control_case_id"] not in {case["id"] for case in corpus["cases"]}):
            raise ValueError
    except (KeyError, TypeError, ValueError, OSError) as exc:
        raise ValueError("live batch not admitted: provide the offline verdict for two real zero-cost control receipts") from exc


def require_technical_control(receipt_file, corpus, *, allow_candidate_control_rewrite=False):
    """Owner-approved free-only execution; never treats missing cost as zero."""
    try:
        rows = json.loads(receipt_file.read_text(encoding="utf-8"), object_pairs_hook=unique_json_fields)
        if not isinstance(rows, list) or len(rows) not in ((2, 3) if allow_candidate_control_rewrite else (2,)):
            raise ValueError
        revisions = set()
        ids = set()
        cases = set()
        attempts = []
        for row in rows:
            if not isinstance(row, dict) or set(row) - {
                "request_id", "model", "status", "case_id", "revision", "attempt", "cost_signal"
            }:
                raise ValueError
            if row.get("status") != 200 or row.get("model") != EXPECTED_MODEL:
                raise ValueError
            request_id = row["request_id"]
            if not isinstance(request_id, str) or not re.fullmatch(r"[^\s\x00-\x1f\x7f\ud800-\udfff]+", request_id):
                raise ValueError
            if "cost_signal" in row and (type(row["cost_signal"]) is not int or row["cost_signal"] != 0):
                raise ValueError
            ids.add(request_id)
            revision = canonical_revision(row["revision"])
            revisions.add(revision)
            attempts.append((revision, row.get("attempt")))
            cases.add(row["case_id"])
        if revisions != APPROVED_REVISIONS or len(ids) != len(rows) or len(cases) != 1 or not cases <= {c["id"] for c in corpus["cases"]}:
            raise ValueError
        if len(rows) == 2:
            if set(attempts) != {(BASE_REVISION, "initial"), (CANDIDATE_REVISION, "initial")}:
                raise ValueError
        elif attempts != [(BASE_REVISION, "initial"), (CANDIDATE_REVISION, "initial"), (CANDIDATE_REVISION, "rewrite")] or cases != {"casual-01"}:
            raise ValueError
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise ValueError("technical control missing or invalid; no live batch") from exc


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("corpus", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--case", help="one corpus ID for control")
    p.add_argument("--attested-test-binding", action="store_true")
    p.add_argument("--control-verdict", type=Path, help="metadata-only verdict from the offline reconciler")
    p.add_argument("--revision", required=True, help="Git revision of this isolated Core checkout")
    p.add_argument("--rewrite", action="store_true")
    p.add_argument("--candidate-control-rewrite", action="store_true", help="explicitly authorized candidate-only control, at most one rewrite; same receipt policy")
    p.add_argument("--defer-free-ledger", action="store_true", help="owner-authorized free-only key: retain missing cost as pending until exact per-ID ledger reconciliation")
    a = p.parse_args()
    if not a.attested_test_binding or not binding_present(os.environ):
        p.error("restored, verified zero-spend test binding required before network")
    if (a.case is None) == (a.control_verdict is None):
        p.error("run either a single control case or the full corpus after confirming both receipts")
    try:
        a.revision = canonical_revision(a.revision)
    except ValueError:
        p.error("--revision must match one of the two approved C5 commits before network")
    try:
        require_rewrite_scope(a)
    except ValueError as exc:
        p.error(str(exc))
    if a.out.exists():
        p.error("refusing to overwrite a result")
    try:
        corpus_bytes = a.corpus.read_bytes()
    except OSError:
        p.error("unable to read the approved corpus")
    corpus_id = sha256(corpus_bytes).hexdigest()
    if corpus_id != APPROVED_CORPUS_SHA256:
        p.error("approved corpus does not match the pinned C5 fixture; no network")
    corpus = json.loads(corpus_bytes.decode("utf-8"))
    cases = corpus["cases"]
    if corpus.get("corpus") != "c5_blind" or len(cases) != 28:
        p.error("C5 live accepts only the 28-case synthetic review corpus")
    if a.case is not None:
        cases = [c for c in cases if c["id"] == a.case]
        if len(cases) != 1:
            p.error("unknown or duplicate control case")
    else:
        try:
            if a.defer_free_ledger:
                require_technical_control(a.control_verdict, corpus, allow_candidate_control_rewrite=a.candidate_control_rewrite)
            else:
                require_control_verdict(a.control_verdict, corpus, a.revision, allow_candidate_control_rewrite=a.candidate_control_rewrite)
        except ValueError as exc:
            p.error(str(exc))
    for name in tuple(os.environ):
        if name not in {"PATH", "HOME", "LANG", "LC_ALL", "TZ", "TMPDIR", "PYTHONPATH", TEST_BINDING}:
            del os.environ[name]
    os.environ.update(AMORA_MODE="local", AMORA_STORAGE_BACKEND="sqlite",
                      AMORA_SECRET_INFERWAY_API_KEY=os.environ[TEST_BINDING],
                      AMORA_C5_INFERWAY_RETRY="1" if a.rewrite else "0")
    sys.addaudithook(network_guard)
    result = asyncio.run(execute(a, cases))
    result["run"]["revision"] = a.revision
    result["run"]["corpus_sha256"] = corpus_id
    if a.defer_free_ledger:
        result["run"]["cost_evidence"] = "pending_individual_ledger"
    for receipt in result["private_receipts"]:
        receipt["revision"] = a.revision
    with a.out.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
