"""Offline combined Altare handoff audit. No provider, database or host calls.

Production candidate values exist only in memory. This module cannot apply,
export, arm a Gateway, upload a secret, or enable production PostgreSQL.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import hmac
import json
import os
import re
from urllib.parse import urlsplit

from tools.ops.altare_env_handoff import (
    DISCORD_ALLOWED,
    EnvHandoffError,
    MAX_ALTARE_ENV_BYTES,
    MAX_ALTARE_VARIABLES,
    MAX_BYTES,
    NOT_PORTABLE,
    NOT_PORTABLE_PREFIXES,
    REQUIRED,
    parse_source,
)

# Independently checked in the Altare console for this installation. Names
# such as amora-slot-preflight are not identities; they can be renamed/reused.
APP_UUID = "1cbe59b2-5e37-4f9c-867e-527f186fffbd"
TEAM_UUID = "d555966d-8b53-470a-8d67-a287c96bb76b"
PRIVATE_ORIGIN = "https://localhost"  # Cloud origin policy, never a public URL.
_CANONICAL_ORIGIN = re.compile(r"https://[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.go\.altare\.global\Z")

# Exact overrides reviewed against worker.mjs, discord/voice-call.mjs
# (including dynamically constructed pilot keys), and platform worker config.
DISCORD_FEATURE_KEYS = frozenset({
    "AMORA_DISCORD_CURRENT_STICKER_VISION",
    "AMORA_DISCORD_DM_AUDIO", "AMORA_DISCORD_DM_AUDIO_OWNER_ID",
    "AMORA_DISCORD_DM_STICKER_VISION", "AMORA_DISCORD_IMAGE_VISION",
    "AMORA_DISCORD_OWNER_VOICE", "AMORA_DISCORD_QUOTED_STICKER_VISION",
    "AMORA_DISCORD_REALTIME", "AMORA_DISCORD_TYPING_PROGRESS",
    "AMORA_DISCORD_VOICE_PILOT_ENABLED", "AMORA_DISCORD_VOICE_PILOT_GUILD_ID",
    "AMORA_DISCORD_VOICE_PILOT_CHANNEL_ID", "AMORA_DISCORD_VOICE_PILOT_OWNER_ID",
    "AMORA_DISCORD_VOICE_PILOT_FOLLOW_OWNER", "AMORA_DISCORD_VOICE_PILOT_LIVE_ENABLED",
    "AMORA_DISCORD_VOICE_PILOT_PLAYBACK_ENABLED",
    "DISCORD_TEST_GUILD_ID", "AMORA_PLATFORM_REMOTE_PROCESSING",
})
CORE_VOICE_KEYS = frozenset({
    "AMORA_DISCORD_DM_AUDIO", "AMORA_DISCORD_DM_FISH_S3_PILOT",
    "AMORA_DISCORD_OWNER_VOICE", "AMORA_DISCORD_VOICE_PILOT_ENABLED",
    "AMORA_DISCORD_VOICE_PILOT_GUILD_ID", "AMORA_DISCORD_VOICE_PILOT_CHANNEL_ID",
    "AMORA_DISCORD_VOICE_PILOT_OWNER_ID", "AMORA_DISCORD_VOICE_PILOT_LIVE_ENABLED",
    "AMORA_DISCORD_VOICE_PILOT_PLAYBACK_ENABLED",
})
CORE_DISCORD_KEYS = CORE_VOICE_KEYS | {
    "AMORA_DISCORD_CURRENT_STICKER_VISION", "AMORA_DISCORD_DM_STICKER_VISION",
    "AMORA_DISCORD_EARLY_DETAIL_SECTION", "AMORA_DISCORD_IMAGE_VISION",
    "AMORA_DISCORD_QUOTED_STICKER_VISION",
}
BROWSER_HOST_KEYS = frozenset({
    "AMORA_WEB_BROWSER_TOKEN", "AMORA_WEB_SCREENSHOT_BROWSER_PRIVATE_HTTP",
    "AMORA_WEB_SCREENSHOT_BROWSER_TOKEN", "AMORA_WEB_SCREENSHOT_BROWSER_URL",
    "AMORA_WEB_SCREENSHOT_BACKEND",
})
DISCORD_CANDIDATE_KEYS = DISCORD_ALLOWED | DISCORD_FEATURE_KEYS
PIN_KEYS = frozenset({
    "AMORA_STAGING_EXPECTED_HOST", "AMORA_STAGING_EXPECTED_PORT",
    "AMORA_STAGING_EXPECTED_DATABASE",
})
_REBOUND = NOT_PORTABLE | BROWSER_HOST_KEYS | {
    "AMORA_PG_STAGING_APPROVAL", "AMORA_PG_PRODUCTION_APPROVAL",
    "AMORA_IMAGE_ENV_PRIVATE_KEY", "AMORA_BUILD_SHA", "GIT_SHA",
    "AMORA_DEPLOYMENT_PROFILE", "AMORA_MODE", "AMORA_STORAGE_BACKEND",
    "AMORA_ASSET_STORAGE",
}
_CORE_PREFIXES = (
    "AMORA_", "GROQ_", "INFERWAY_", "GEMINI_", "FISH_", "OPENROUTER_",
    "NVIDIA_", "NUMES_", "MISTRAL_", "ONEAIAPIKEY_", "BRAVE_", "TAVILY_",
    "SERPER_", "POLLI_", "POLLINATIONS_", "MICROLINK_", "OPENAI_",
)


@dataclass(frozen=True)
class Prepared:
    core_candidate: dict[str, str] = field(repr=False)
    # Never copied into the Core or emitted; transfer needs a separate later
    # cutover process whose Gateway fencing is independently verified.
    discord_candidate: dict[str, str] = field(repr=False)
    smoke: dict[str, str] = field(repr=False)
    discord_features_present: tuple[str, ...]
    discord_features_missing: tuple[str, ...]
    core_voice_present: tuple[str, ...]
    core_voice_missing: tuple[str, ...]
    aiven_pins_missing: tuple[str, ...]
    core_only_discord_features: tuple[str, ...]


def destination_origin(app_uuid: str, team_uuid: str, *, public_origin: str = "",
                       verified_public_origin: str = "") -> str:
    if (app_uuid, team_uuid) != (APP_UUID, TEAM_UUID):
        raise EnvHandoffError("ALTARE_COMBINED_DESTINATION_NOT_VERIFIED")
    if not public_origin:
        return PRIVATE_ORIGIN
    if not verified_public_origin or public_origin != verified_public_origin:
        raise EnvHandoffError("ALTARE_COMBINED_ORIGIN_NOT_PINNED")
    if not _CANONICAL_ORIGIN.fullmatch(public_origin):
        raise EnvHandoffError("ALTARE_COMBINED_ORIGIN_NOT_CANONICAL")
    return public_origin


def _duplicates_forbidden(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise EnvHandoffError("ALTARE_COMBINED_DUPLICATE_JSON_KEY")
        result[key] = value
    return result


def _parse(raw: str) -> dict[str, str]:
    if not raw.strip():
        raise EnvHandoffError("ALTARE_COMBINED_BUNDLE_MISSING")
    # The legacy normalized parser is kept for compatibility; preflight JSON
    # separately to reject ambiguous duplicate values instead of last-wins.
    if raw.lstrip().startswith("{"):
        if len(raw.encode()) > MAX_BYTES:
            raise EnvHandoffError("ALTARE_COMBINED_BUNDLE_TOO_LARGE")
        try:
            json.loads(raw, object_pairs_hook=_duplicates_forbidden)
        except json.JSONDecodeError:
            raise EnvHandoffError("ALTARE_COMBINED_BUNDLE_INVALID") from None
    return parse_source(raw)


def _portable(name: str) -> bool:
    return (
        name not in _REBOUND
        and not name.startswith((*NOT_PORTABLE_PREFIXES, "AMORA_BUNDLE_"))
        and "_NF_" not in name
        and "NORTHFLANK" not in name
    )


def _present(source: dict[str, str], keys: frozenset[str]) -> tuple[str, ...]:
    return tuple(sorted(key for key in keys if source.get(key, "").strip()))


def _limits(values: dict[str, str]) -> None:
    if any("\n" in v for v in values.values()):
        raise EnvHandoffError("ALTARE_COMBINED_MULTILINE_REQUIRES_SECRET_FILE")
    if len(values) > MAX_ALTARE_VARIABLES or sum(
        len(k.encode()) + len(v.encode()) + 2 for k, v in values.items()
    ) > MAX_ALTARE_ENV_BYTES:
        raise EnvHandoffError("ALTARE_COMBINED_ENV_LIMIT")


def _validate_aiven_pin_shape(core: dict[str, str]) -> None:
    missing = set(PIN_KEYS) - set(_present(core, PIN_KEYS))
    if missing:
        return  # Report exact missing names. No activation or fallback.
    try:
        dsn = urlsplit(core["AMORA_POSTGRES_DSN"])
        port = int(core["AMORA_STAGING_EXPECTED_PORT"])
        database = core["AMORA_STAGING_EXPECTED_DATABASE"]
        valid = (
            dsn.scheme in {"postgresql", "postgres"}
            and dsn.hostname == core["AMORA_STAGING_EXPECTED_HOST"]
            and dsn.port == port
            and dsn.path == "/" + database
            and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", database)
            and not dsn.fragment
        )
    except (KeyError, ValueError):
        valid = False
    if not valid:
        raise EnvHandoffError("ALTARE_COMBINED_AIVEN_PIN_MISMATCH")


def prepare_combined(
    core_bundle: str, discord_bundle: str, *, app_uuid: str, team_uuid: str,
    public_origin: str = "", verified_public_origin: str = "",
) -> Prepared:
    origin = destination_origin(app_uuid, team_uuid, public_origin=public_origin,
                                verified_public_origin=verified_public_origin)
    core, discord = _parse(core_bundle), _parse(discord_bundle)
    for service, source in (("CORE", core), ("DISCORD", discord)):
        required = REQUIRED[service.lower()]
        missing = sorted(set(required) - set(_present(source, frozenset(required))))
        if missing:
            raise EnvHandoffError("ALTARE_COMBINED_" + service + "_MISSING:" + ",".join(missing))
    messaging_token = core["AMORA_MESSAGING_SERVICE_TOKEN"]
    worker_token = discord["AMORA_MESSAGING_SERVICE_TOKEN"]
    if (len(messaging_token) < 32 or messaging_token != messaging_token.strip()
            or not hmac.compare_digest(messaging_token.encode(), worker_token.encode())):
        raise EnvHandoffError("ALTARE_COMBINED_SHARED_TOKEN_MISMATCH_OR_TOO_SHORT")
    admin_token = core["AMORA_SECRET_LOCAL_API_TOKEN"]
    if len(admin_token.encode()) < 32 or admin_token == messaging_token:
        raise EnvHandoffError("ALTARE_COMBINED_ADMIN_TOKEN_NOT_SEPARATE_OR_TOO_SHORT")
    # Duplicated features would have one value on a combined app but two on
    # Northflank. Never expand or silently pick one when the profiles differ.
    worker = {k: v for k, v in discord.items() if k in DISCORD_CANDIDATE_KEYS and _portable(k)}
    for name in DISCORD_FEATURE_KEYS & CORE_DISCORD_KEYS:
        if name in core and name in worker and core[name] != worker[name]:
            raise EnvHandoffError("ALTARE_COMBINED_SHARED_FEATURE_CONFIG_MISMATCH:" + name)

    _validate_aiven_pin_shape(core)
    core_candidate = {
        k: v for k, v in core.items()
        if _portable(k) and k.startswith(_CORE_PREFIXES)
        and (not k.startswith("AMORA_DISCORD_") or k in CORE_DISCORD_KEYS)
    }
    core_candidate.update(
        AMORA_BUNDLE_MODE="staging", AMORA_MODE="cloud",
        AMORA_HOST="0.0.0.0" if public_origin else "127.0.0.1",
        AMORA_STORAGE_BACKEND="postgres", AMORA_ASSET_STORAGE="database",
        AMORA_PUBLIC_ORIGINS=origin,
    )
    # The host CA path and approval are intentionally absent. The real DB
    # settings are a review candidate, and this dictionary is not deployable.
    for settings in (core_candidate, worker, core_candidate | worker):
        _limits(settings)

    # A private loopback bootstrap should work with no real credentials, no
    # production disk, no egress-dependent provider and no Gateway.
    smoke = {
        "AMORA_BUNDLE_MODE": "staging",
        "AMORA_MODE": "local",
        "AMORA_HOST": "127.0.0.1",
        "AMORA_HOME": "/tmp/amora-altare-smoke",
        "AMORA_STORAGE_BACKEND": "sqlite",
        "AMORA_PCS4_DEV_ENABLED": "0",
    }
    return Prepared(
        core_candidate, worker, smoke,
        _present(discord, DISCORD_FEATURE_KEYS),
        tuple(sorted(DISCORD_FEATURE_KEYS - set(_present(discord, DISCORD_FEATURE_KEYS)))),
        _present(core, CORE_VOICE_KEYS),
        tuple(sorted(CORE_VOICE_KEYS - set(_present(core, CORE_VOICE_KEYS)))),
        tuple(sorted(PIN_KEYS - set(_present(core, PIN_KEYS)))),
        tuple(sorted(set(_present(core, DISCORD_FEATURE_KEYS))
                     - set(_present(discord, DISCORD_FEATURE_KEYS)))),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Audit combined Altare input in memory only")
    parser.add_argument("--app-uuid", required=True)
    parser.add_argument("--team-uuid", required=True)
    parser.add_argument("--public-origin", default="")
    args = parser.parse_args(argv)
    try:
        candidate = prepare_combined(
            os.environ.get("AMORA_CORE_BUNDLE", ""), os.environ.get("AMORA_DISCORD_BUNDLE", ""),
            app_uuid=args.app_uuid, team_uuid=args.team_uuid, public_origin=args.public_origin,
            verified_public_origin=os.environ.get("ALTARE_COMBINED_VERIFIED_ORIGIN", ""),
        )
    except (EnvHandoffError, UnicodeError, RecursionError) as error:
        # Only stable messages and compile-time names may leave the checker.
        code = str(error) if isinstance(error, EnvHandoffError) else ""
        print(code if re.fullmatch(r"[A-Z0-9_:,]+", code) else "ALTARE_COMBINED_CHECK_BLOCKED")
        return 2
    for label, names in (
        ("DISCORD_FEATURE_NAMES_PRESENT", candidate.discord_features_present),
        ("DISCORD_FEATURE_NAMES_ABSENT", candidate.discord_features_missing),
        ("CORE_VOICE_NAMES_PRESENT", candidate.core_voice_present),
        ("CORE_VOICE_NAMES_ABSENT", candidate.core_voice_missing),
        ("CORE_ONLY_DISCORD_FEATURE_NAMES", candidate.core_only_discord_features),
        ("AIVEN_PIN_NAMES_ABSENT", candidate.aiven_pins_missing),
    ):
        print("ALTARE_COMBINED_" + label + "=" + (",".join(names) or "none"))
    print("ALTARE_COMBINED_PRIVATE_SMOKE_HAS_NO_CREDENTIALS")
    print("ALTARE_COMBINED_INPUT_AUDIT_PASS_NO_CONFIG_APPLIED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
