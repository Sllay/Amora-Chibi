"""Prepare a bounded inline raster for the final visual HTTP request."""
from __future__ import annotations

import asyncio
import base64
import logging
from io import BytesIO

import httpx
from PIL import Image, ImageOps

from .groq_vision import GroqVisionError
from .visual_authorization import require_visual_authorization

# Independent of the worker/Core binary envelope (2.8 MB) and CDN URL path.
# Local safety budget with room below the historical ~4 MB inline envelope;
# it is not a claim about an upstream limit or its token budget.
MAX_INLINE_HTTP_BYTES = 3_500_000
MAX_RESIZE_PIXELS = 4_194_304
MAX_RESIZE_SIDE = 8_192
_FORMATS = {"image/png": "PNG", "image/jpeg": "JPEG", "image/webp": "WEBP"}
_LOG = logging.getLogger("amora.incoming_vision")


def _size_error() -> GroqVisionError:
    return GroqVisionError("INCOMING_VISION_INLINE_BODY_LIMIT",
                           "image could not fit the local visual request budget")


def _reduce_raster(content: bytes, mime: str, max_bytes: int) -> bytes:
    # Only static inputs are eligible. Re-encoding an animation as a single
    # frame would silently change the evidence.
    try:
        with Image.open(BytesIO(content), formats=[_FORMATS[mime]]) as source:
            if (source.width * source.height > MAX_RESIZE_PIXELS
                    or max(source.size) > MAX_RESIZE_SIDE
                    or getattr(source, "is_animated", False)):
                raise _size_error()
            oriented = ImageOps.exif_transpose(source)
            # Preserve explicit alpha and indexed/colour-key transparency.
            if "transparency" in oriented.info or oriented.mode == "P":
                oriented = oriented.convert("RGBA" if "transparency" in oriented.info else "RGB")
            if mime == "image/jpeg" and oriented.mode not in {"RGB", "L", "CMYK"}:
                oriented = oriented.convert("RGB")
            has_alpha = "A" in oriented.getbands()
            oriented.info.clear()
            presets = (
                ((94, 100), (85, 100), (72, 100)) if mime == "image/png"
                else ((100, 92), (90, 90), (78, 86))
            )
            for scale, quality in presets:
                size = tuple(max(1, round(side * scale / 100)) for side in oriented.size)
                preview = oriented if size == oriented.size else oriented.resize(size, Image.Resampling.LANCZOS)
                options = {}
                if mime == "image/jpeg":
                    options = {"quality": quality, "subsampling": 0}
                elif mime == "image/webp":
                    options = {"quality": quality, "lossless": has_alpha}
                with BytesIO() as output:
                    preview.save(output, _FORMATS[mime], **options)
                    if output.tell() <= max_bytes:
                        return output.getvalue()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise _size_error() from None
    raise _size_error()


async def post_inline_visual(
    client: httpx.AsyncClient, endpoint: str, *, payload: dict,
    headers: dict[str, str], mime: str, content: bytes,
    timeout=httpx.USE_CLIENT_DEFAULT,
) -> httpx.Response:
    """Send exactly the serialized body we measured, with no oversized attempt."""
    await require_visual_authorization()
    request = client.build_request("POST", endpoint, json=payload, headers=headers, timeout=timeout)
    original_bytes = len(request.content)
    if original_bytes <= MAX_INLINE_HTTP_BYTES:
        return await client.send(request)

    image_url = payload["messages"][0]["content"][1]["image_url"]
    prefix = f"data:{mime};base64,"
    # Base64 uses ASCII unescaped in the JSON string. Reserve the exact byte
    # cost of the rest of this adapter's request, including UTF-8 and schema.
    overhead = original_bytes - len(image_url["url"]) + len(prefix)
    max_bytes = ((MAX_INLINE_HTTP_BYTES - overhead) // 4) * 3
    if max_bytes <= 0:
        raise _size_error()
    reduced = await asyncio.to_thread(_reduce_raster, content, mime, max_bytes)
    image_url["url"] = prefix + base64.b64encode(reduced).decode("ascii")
    request = client.build_request("POST", endpoint, json=payload, headers=headers, timeout=timeout)
    sent_bytes = len(request.content)
    if sent_bytes > MAX_INLINE_HTTP_BYTES:
        raise _size_error()
    # The source or consent may have changed while the local transform ran.
    await require_visual_authorization()
    _LOG.info("incoming_visual_inline_resized original_bytes=%d sent_bytes=%d",
              original_bytes, sent_bytes)
    return await client.send(request)
