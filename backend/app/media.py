"""Provider-backed image and short-video generation using Gemini Interactions."""
from __future__ import annotations

import asyncio
import base64
import binascii
import re
from typing import Any, Dict, Tuple
from urllib.parse import parse_qs, urlparse

import httpx

from app.config import get_settings

GEMINI_INTERACTIONS_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
_media_semaphore = asyncio.Semaphore(2)
_disabled_media_keys: set[str] = set()
_MAX_IMAGE_BYTES = 12 * 1024 * 1024
_MAX_VIDEO_BYTES = 24 * 1024 * 1024


class MediaGenerationError(Exception):
    """Safe-to-display media error that does not include provider details."""

    def __init__(self, message: str, status_code: int = 502):
        self.status_code = status_code
        super().__init__(message)


async def _media_from_interaction(
    payload: Dict[str, Any], target: str, client: httpx.AsyncClient, api_key: str
) -> Tuple[bytes, str]:
    """Extract generated media, including videos returned through the Files API."""
    for step in payload.get("steps", []):
        if step.get("type") != "model_output":
            continue
        for item in step.get("content", []):
            if item.get("type") == target and item.get("data"):
                encoded = item["data"]
                try:
                    data = base64.b64decode(encoded, validate=True)
                except (binascii.Error, ValueError, TypeError) as exc:
                    raise MediaGenerationError("The media provider returned an invalid file.") from exc
                mime_type = item.get("mime_type") or ("image/png" if target == "image" else "video/mp4")
                return data, mime_type
            if item.get("type") == target and item.get("uri"):
                uri = item["uri"]
                parsed = urlparse(uri)
                if (
                    parsed.scheme != "https"
                    or parsed.hostname != "generativelanguage.googleapis.com"
                    or parsed.username
                    or parsed.password
                    or not re.fullmatch(r"/v1beta/files/[A-Za-z0-9_-]+(?::download)?", parsed.path)
                    or any(key != "alt" or values != ["media"] for key, values in parse_qs(parsed.query).items())
                ):
                    raise MediaGenerationError("The media provider returned an invalid download link.")
                download_url = uri
                if not parsed.path.endswith(":download"):
                    download_url = f"{uri.rstrip('/').split('?')[0]}:download?alt=media"
                try:
                    download = await client.get(
                        download_url,
                        headers={"x-goog-api-key": api_key},
                    )
                except httpx.HTTPError as exc:
                    raise MediaGenerationError("Jimmy could not download the generated media.") from exc
                if not download.is_success:
                    raise MediaGenerationError("Jimmy could not download the generated media.")
                data = download.content
                mime_type = item.get("mime_type") or download.headers.get("content-type", "").split(";")[0]
                mime_type = mime_type or ("image/png" if target == "image" else "video/mp4")
                return data, mime_type
    raise MediaGenerationError(
        "The provider did not return a media file. Try a different prompt.", 422
    )


def _is_auth_error(status: int) -> bool:
    return status in (401, 403)


async def _request_interaction(
    model: str, prompt: str, response_format: Dict[str, str], output_type: str
) -> Tuple[bytes, str]:
    keys = get_settings().key_pool
    if not keys:
        raise MediaGenerationError(
            "Media generation is not configured. Add a Gemini API key to the deployment.",
            503,
        )

    last_status = 502
    async with _media_semaphore:
        timeout = httpx.Timeout(150.0, connect=10.0)
        async with httpx.AsyncClient(timeout=timeout) as client:
            for key_id, api_key in keys:
                if key_id in _disabled_media_keys:
                    continue
                try:
                    response = await client.post(
                        GEMINI_INTERACTIONS_URL,
                        headers={
                            "x-goog-api-key": api_key,
                            "Content-Type": "application/json",
                        },
                        json={
                            "model": model,
                            "input": [{"type": "text", "text": prompt}],
                            "response_format": response_format,
                        },
                    )
                except httpx.TimeoutException:
                    last_status = 504
                    continue
                except httpx.HTTPError:
                    last_status = 502
                    continue

                if response.is_success:
                    try:
                        payload = response.json()
                    except ValueError as exc:
                        raise MediaGenerationError("The media provider returned an invalid response.") from exc
                    data, mime_type = await _media_from_interaction(
                        payload, output_type, client, api_key
                    )
                    byte_limit = _MAX_IMAGE_BYTES if output_type == "image" else _MAX_VIDEO_BYTES
                    if len(data) > byte_limit:
                        raise MediaGenerationError("The generated file is too large to attach.", 413)
                    return data, mime_type

                last_status = response.status_code
                if _is_auth_error(response.status_code):
                    _disabled_media_keys.add(key_id)
                # Try another configured credential for quota, permissions,
                # provider availability, and transient server errors.
                if response.status_code in (401, 403, 404, 429) or response.status_code >= 500:
                    continue
                break

    if last_status == 504:
        raise MediaGenerationError("Media generation took too long. Please try again.", 504)
    if last_status == 402:
        raise MediaGenerationError(
            "This Gemini project needs paid API billing enabled for media generation.", 503
        )
    if last_status in (401, 403, 404):
        raise MediaGenerationError(
            "Your Gemini project does not have access to this media model yet.", 503
        )
    if last_status == 429:
        raise MediaGenerationError(
            "Media generation is temporarily at its provider limit. Please try again soon.", 429
        )
    raise MediaGenerationError(
        "Media generation is temporarily unavailable. Please try again.", 503
    )


async def generate_image(prompt: str, aspect_ratio: str) -> Tuple[bytes, str]:
    return await _request_interaction(
        get_settings().gemini_image_model,
        prompt,
        {
            "type": "image",
            "mime_type": "image/png",
            "aspect_ratio": aspect_ratio,
            "image_size": "1K",
        },
        "image",
    )


async def generate_video(prompt: str, aspect_ratio: str) -> Tuple[bytes, str]:
    return await _request_interaction(
        get_settings().gemini_video_model,
        prompt,
        {
            "type": "video",
            "duration": "6s",
            "resolution": "720p",
            "aspect_ratio": aspect_ratio,
        },
        "video",
    )
