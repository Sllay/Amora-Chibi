"""Run Core and optionally the single production Discord Gateway in one app."""
from __future__ import annotations

import http.client
import json
import os
import secrets
from pathlib import Path
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Mapping

CORE_CMD = ("amora", "serve")
DISCORD_CMD = ("node", "workers/discord/entrypoint.mjs")
ACTIVATE = "NORTHFLANK_DISCORD_STOPPED"
WORKER_ONLY_DISCORD_KEYS = {
    "DISCORD_BOT_TOKEN", "DISCORD_APPLICATION_ID", "AMORA_DISCORD_CLEANUP_RECEIPTS_PATH",
}
# The Core uses the same test-guild ID as the Gateway to enforce voice scope.
# This ID is not a credential; the Discord bot token remains worker-only.
WORKER_KEYS = WORKER_ONLY_DISCORD_KEYS | {
    "DISCORD_TEST_GUILD_ID",
    "PATH", "HOME", "LANG", "TZ", "AMORA_BUILD_SHA",
    "AMORA_MESSAGING_SERVICE_TOKEN", "AMORA_PLATFORM_ACCOUNT_SCOPE",
    "AMORA_PLATFORM_REMOTE_PROCESSING",
}
WORKER_PREFIXES = ("AMORA_DISCORD_", "AMORA_WEB_SCREENSHOT")
START_TIMEOUT = 120.0
STOP_TIMEOUT = 12.0
RPG_PILOT_PORT = 18765


class ConfigError(ValueError):
    """Stable code only; never include secret values."""


def resolve_port(environment: Mapping[str, str]) -> int:
    value = environment.get("PORT") or environment.get("SERVER_PORT") or "8765"
    if not value.isascii() or not value.isdecimal() or len(value) > 5:
        raise ConfigError("BUNDLE_PORT_INVALID")
    port = int(value)
    if not 1 <= port <= 65535:
        raise ConfigError("BUNDLE_PORT_INVALID")
    return port


def prepare(environment: Mapping[str, str]) -> tuple[int, dict[str, str], dict[str, str] | None]:
    port = resolve_port(environment)
    mode = environment.get("AMORA_BUNDLE_MODE", "staging")
    activation = environment.get("AMORA_BUNDLE_DISCORD_ACTIVATION", "")
    if mode not in {"staging", "production"}:
        raise ConfigError("BUNDLE_MODE_INVALID")
    if environment.get("AMORA_IMAGE_ENV_PRIVATE_KEY"):
        raise ConfigError("BUNDLE_SEALED_KEY_DENIED")
    if mode == "staging" and (
        activation or environment.get("DISCORD_BOT_TOKEN")
        or environment.get("AMORA_PG_PRODUCTION_APPROVAL")
    ):
        raise ConfigError("BUNDLE_STAGING_PRODUCTION_CONFIG_DENIED")
    if mode == "production" and activation not in {"", ACTIVATE}:
        raise ConfigError("BUNDLE_DISCORD_ACTIVATION_INVALID")
    # A supplied token alone must never start the Gateway; do not keep it
    # present when testing or starting the Core before the planned handoff.
    if mode == "production" and not activation and environment.get("DISCORD_BOT_TOKEN"):
        raise ConfigError("BUNDLE_UNARMED_DISCORD_TOKEN_DENIED")
    if mode == "production" and environment.get("AMORA_MODE", "cloud") != "cloud":
        raise ConfigError("BUNDLE_PRODUCTION_REQUIRES_CLOUD")

    core = {key: value for key, value in environment.items()
            if key not in WORKER_ONLY_DISCORD_KEYS and not key.startswith(("AMORA_BUNDLE_", "AMORA_DISCORD_POLLINATIONS_"))
            and key != "AMORA_IMAGE_ENV_PRIVATE_KEY"
            and not key.startswith("AMORA_RPG_PILOT_")}
    core["PORT"] = str(port)
    if not activation:
        return port, core, None

    if not environment.get("DISCORD_BOT_TOKEN", "").strip():
        raise ConfigError("BUNDLE_DISCORD_TOKEN_REQUIRED")
    if len(environment.get("AMORA_MESSAGING_SERVICE_TOKEN", "").strip()) < 32:
        raise ConfigError("BUNDLE_MESSAGING_TOKEN_REQUIRED")
    worker = {key: value for key, value in environment.items()
              if key in WORKER_KEYS or key.startswith(WORKER_PREFIXES)}
    worker.update(NODE_ENV="production", AMORA_CORE_URL=f"http://127.0.0.1:{port}")
    # Deliberately exclude PORT and AMORA_WORKER_HEALTH_PORT. The Core owns the
    # only HTTP port; the supervisor supervises both process lifetimes.
    return port, core, worker


def prepare_pilot(environment: Mapping[str, str], port: int, token: str) -> dict[str, str] | None:
    if environment.get("AMORA_RPG_PILOT_ENABLED") != "1":
        return None
    home = Path("/data/amora-rpg-pilot-v1").resolve()
    live_home = Path(environment.get("AMORA_HOME", "~/.amora")).expanduser().resolve()
    if port == RPG_PILOT_PORT or home == live_home or home in live_home.parents:
        raise ConfigError("RPG_PILOT_CONFIG_DENIED")
    if not environment.get("AMORA_DEV_MASTER_KEY", "").strip():
        raise ConfigError("RPG_PILOT_DEV_UNLOCK_NOT_CONFIGURED")
    key = environment.get("AMORA_SECRET_INFERWAY_API_KEY", "").strip()
    if not key:
        raise ConfigError("RPG_PILOT_PROVIDER_NOT_CONFIGURED")
    pilot = {k: environment[k] for k in ("PATH", "LANG", "TZ", "AMORA_BUILD_SHA")
             if k in environment}
    # No inheritance of the production database, media, messaging credentials,
    # browser session, or remote memory settings. Reuse only the configured
    # Inferway credential, never any other production provider credential.
    pilot.update(HOME=str(home), AMORA_HOME=str(home), AMORA_MODE="local",
                 AMORA_RPG_PILOT_TABLE_CHILD="1",
                 AMORA_STORAGE_BACKEND="sqlite", AMORA_ASSET_STORAGE="files",
                 AMORA_CONTINUITY_LOCAL_V1="1", AMORA_CONTINUITY_WEB_V1="1",
                 AMORA_CONTINUITY_PROVIDER_V1="1", AMORA_CONTINUITY_WEB_PROVIDER="inferway",
                 AMORA_SECRET_INFERWAY_API_KEY=key, AMORA_SECRET_LOCAL_API_TOKEN=token,
                 AMORA_HOST="127.0.0.1", PORT=str(RPG_PILOT_PORT),
                 AMORA_WEB_ROOT=environment.get("AMORA_WEB_ROOT", "/opt/amora/web"))
    return pilot


def ready(port: int) -> bool:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        conn.request("GET", "/ready")
        response = conn.getresponse()
        if response.status != 200:
            return False
        payload = json.loads(response.read(4096))
        return isinstance(payload, dict) and payload.get("status") == "ready"
    except (OSError, ValueError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def log(code: str) -> None:
    print(f"[amora-bundle] {code}", flush=True)


def signal_groups(processes: list[subprocess.Popen], signum: int) -> None:
    for proc in reversed(processes):
        # Signal the group even if its leader exited: Node may own a worker,
        # and that worker may have a native audio subprocess still running.
        try:
            os.killpg(proc.pid, signum)
        except ProcessLookupError:
            pass


def stop(processes: list[subprocess.Popen]) -> None:
    signal_groups(processes, signal.SIGTERM)
    deadline = time.monotonic() + STOP_TIMEOUT
    for process in reversed(processes):
        try:
            process.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            break
    # Clean up orphaned group descendants even when leaders exited promptly.
    signal_groups(processes, signal.SIGKILL)
    for process in processes:
        process.wait()


def supervise(
    environment: Mapping[str, str],
    *,
    core_cmd: tuple[str, ...] = CORE_CMD,
    discord_cmd: tuple[str, ...] = DISCORD_CMD,
    readiness: Callable[[int], bool] = ready,
    stopping: Callable[[], bool],
    timeout: float = START_TIMEOUT,
    interval: float = 2.0,
) -> int:
    port, core_env, discord_env = prepare(environment)
    children = []
    gateway_children = []
    pilot_proc = None
    token = secrets.token_urlsafe(36) if environment.get("AMORA_RPG_PILOT_ENABLED") == "1" else ""
    try:
        pilot_env = prepare_pilot(environment, port, token)
    except ConfigError as exc:
        log(str(exc))
        pilot_env = None
    if pilot_env is not None:
        core_env["AMORA_RPG_PILOT_INTERNAL_TOKEN"] = token
    if stopping():
        return 0
    try:
        core = subprocess.Popen(core_cmd, env=core_env, start_new_session=True)
        children.append(core)
        gateway_children.append(core)
        deadline = time.monotonic() + timeout
        while not stopping():
            if core.poll() is not None:
                log("BUNDLE_CORE_EXIT_BEFORE_READY")
                return 1
            if readiness(port):
                break
            if time.monotonic() >= deadline:
                log("BUNDLE_CORE_NOT_READY")
                return 1
            time.sleep(interval)
        if stopping():
            return 0
        if core.poll() is not None:
            log("BUNDLE_CORE_EXIT_BEFORE_WORKER")
            return 1
        log("BUNDLE_CORE_READY")
        if discord_env is not None:
            children.append(subprocess.Popen(discord_cmd, env=discord_env, start_new_session=True))
            gateway_children.append(children[-1])
            log("BUNDLE_DISCORD_STARTED")
        else:
            log("BUNDLE_DISCORD_DISABLED")
        if pilot_env is not None:
            try:
                pilot_proc = subprocess.Popen(core_cmd, env=pilot_env, start_new_session=True)
                children.append(pilot_proc)
                log("RPG_PILOT_STARTING")
            except OSError:
                log("RPG_PILOT_START_FAILED")
        while not stopping():
            if pilot_proc is not None and pilot_proc.poll() is not None:
                log("RPG_PILOT_EXIT")
                pilot_proc = None
            for child, label in zip(gateway_children, ("CORE", "DISCORD")):
                if child.poll() is not None:
                    log(f"BUNDLE_{label}_EXIT")
                    return 1
            time.sleep(min(interval, 0.25))
        return 0
    except OSError:
        log("BUNDLE_PROCESS_START_FAILED")
        return 1
    finally:
        stop(children)


def main() -> int:
    try:
        if sys.argv[1:] == ["--probe"]:
            return 0 if ready(resolve_port(os.environ)) else 1
        if sys.argv[1:]:
            raise ConfigError("BUNDLE_ARGUMENTS_INVALID")
        shutdown = False

        def on_signal(_signum: int, _frame: object) -> None:
            nonlocal shutdown
            shutdown = True

        signal.signal(signal.SIGTERM, on_signal)
        signal.signal(signal.SIGINT, on_signal)
        return supervise(os.environ, stopping=lambda: shutdown)
    except ConfigError as error:
        log(str(error))
        return 78


if __name__ == "__main__":
    raise SystemExit(main())
