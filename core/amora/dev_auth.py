from __future__ import annotations

import hmac
import os
import re
import secrets


DEV_MASTER_KEY_ENV = "AMORA_DEV_MASTER_KEY"
DEV_MASTER_KEY_MIN_BYTES = 32
DEV_MASTER_KEY_MAX_BYTES = 512


def _equal(first: str, second: str) -> bool:
    return hmac.compare_digest(first.encode("utf-8"), second.encode("utf-8"))


def configured_dev_master_key() -> str | None:
    value = os.getenv(DEV_MASTER_KEY_ENV)
    if value is None or value == "":
        return None
    return value


def validate_dev_master_key(primary_secret: str, *, cloud: bool) -> str | None:
    """Return the configured BK master key after strict runtime validation.

    The key is an authentication root only. It is never accepted as a Bearer
    credential itself; browser credentials are HMAC-signed with it locally.
    """
    key = configured_dev_master_key()
    if key is None:
        return None
    encoded = key.encode("utf-8")
    if len(encoded) < DEV_MASTER_KEY_MIN_BYTES:
        raise ValueError("AMORA_DEV_MASTER_KEY must contain at least 32 bytes")
    if len(encoded) > DEV_MASTER_KEY_MAX_BYTES:
        raise ValueError("AMORA_DEV_MASTER_KEY must contain at most 512 bytes")
    if any(ord(char) < 32 or ord(char) == 127 for char in key):
        raise ValueError("AMORA_DEV_MASTER_KEY must not contain control characters")
    if not primary_secret:
        if cloud:
            raise ValueError("AMORA_DEV_MASTER_KEY requires AMORA_SECRET_LOCAL_API_TOKEN in cloud")
        return key

    distinct = {
        "Core admin token": primary_secret,
        "messaging service token": os.getenv("AMORA_MESSAGING_SERVICE_TOKEN", ""),
        "voice service token": os.getenv("AMORA_VOICE_SERVICE_TOKEN", ""),
    }
    for label, other in distinct.items():
        if other and _equal(key, other):
            raise ValueError(f"AMORA_DEV_MASTER_KEY must differ from the {label}")
    return key


def signing_secrets(primary_secret: str) -> tuple[str, ...]:
    """Secrets accepted only for signed browser credential verification."""
    master = validate_dev_master_key(
        primary_secret,
        cloud=os.getenv("AMORA_MODE", "local") == "cloud",
    )
    bk = bk_session_secret(primary_secret)
    return tuple(value for value in (primary_secret, master, bk) if value is not None)


def configured_bk_login(primary_secret: str) -> tuple[bytes, str] | None:
    """Server-only session root. A leaked browser token cannot verify PIN guesses."""
    pin = os.getenv("BK_PASSCODE", "")
    if not (len(pin) >= 6 and pin.isascii() and pin.isdecimal()):
        return None
    master = validate_dev_master_key(primary_secret, cloud=os.getenv("AMORA_MODE") == "cloud")
    if not master:
        return None  # enroll with a master key first; never make a PIN a trust root
    secret = hmac.digest(master.encode(), b"amora.bk-passcode.v1\0" + pin.encode(), "sha256")
    return secret, pin


def bk_session_secret(primary_secret: str) -> str | None:
    configured = configured_bk_login(primary_secret)
    if configured is None:
        return None
    return hmac.digest(configured[0], b"session", "sha256").hex()


BK_PREVIEW_COOKIE = "__Secure-amora-bk-preview"


def mint_bk_preview(root: bytes, now: int) -> str:
    payload = f"{now + 900}.{secrets.token_hex(16)}"
    mac = hmac.digest(root, b"preview\0" + payload.encode(), "sha256").hex()
    return payload + "." + mac


def bk_preview_ok(cookie: str, primary_secret: str, now: int) -> bool:
    match = re.fullmatch(r"(\d{1,12}\.[a-f0-9]{32})\.([a-f0-9]{64})", cookie, flags=re.ASCII)
    if not match or not (0 < int(match[1].split(".", 1)[0]) - now <= 900):
        return False
    configured = configured_bk_login(primary_secret)
    if not configured:
        return False
    expected = hmac.digest(configured[0], b"preview\0" + match[1].encode(), "sha256").hex()
    return hmac.compare_digest(expected, match[2])
