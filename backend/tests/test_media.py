"""Tests for the Gemini media provider integration."""
from __future__ import annotations

import base64
from unittest.mock import patch

import pytest


class FakeResponse:
    def __init__(self, status_code, payload=None, content=b"", headers=None):
        self.status_code = status_code
        self.is_success = 200 <= status_code < 300
        self._payload = payload or {}
        self.content = content
        self.headers = headers or {}

    def json(self):
        return self._payload


class FakeClient:
    def __init__(self, responses, downloads=None):
        self.responses = iter(responses)
        self.downloads = iter(downloads or [])
        self.requests = []
        self.download_requests = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return None

    async def post(self, url, *, headers, json):
        self.requests.append((url, headers, json))
        return next(self.responses)

    async def get(self, url, *, headers):
        self.download_requests.append((url, headers))
        return next(self.downloads)


@pytest.fixture(autouse=True)
def media_settings(monkeypatch):
    monkeypatch.setenv("LLM_API_KEYS", "expired_gemini_key,valid_gemini_key")
    from app.config import get_settings
    from app.media import _disabled_media_keys

    get_settings.cache_clear()
    _disabled_media_keys.clear()
    yield
    _disabled_media_keys.clear()
    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_image_generation_uses_gemini_keys_and_falls_back_on_auth():
    image_bytes = b"image-bytes"
    client = FakeClient([
        FakeResponse(403, {"error": {"message": "permission denied"}}),
        FakeResponse(200, {
            "steps": [{
                "type": "model_output",
                "content": [{
                    "type": "image",
                    "data": base64.b64encode(image_bytes).decode(),
                    "mime_type": "image/png",
                }],
            }],
        }),
    ])
    with patch("app.media.httpx.AsyncClient", return_value=client):
        from app.media import generate_image
        data, mime_type = await generate_image("A calm forest at sunrise", "1:1")

    assert (data, mime_type) == (image_bytes, "image/png")
    assert [request[1]["x-goog-api-key"] for request in client.requests] == [
        "expired_gemini_key",
        "valid_gemini_key",
    ]
    assert client.requests[0][2]["model"] == "gemini-3.1-flash-image"
    assert client.requests[0][2]["response_format"]["image_size"] == "1K"


@pytest.mark.asyncio
async def test_video_generation_uses_six_second_paid_tier_format():
    video_bytes = b"video-bytes"
    client = FakeClient([
        FakeResponse(200, {
            "steps": [{
                "type": "model_output",
                "content": [{
                    "type": "video",
                    "data": base64.b64encode(video_bytes).decode(),
                    "mime_type": "video/mp4",
                }],
            }],
        }),
    ])
    with patch("app.media.httpx.AsyncClient", return_value=client):
        from app.media import generate_video
        data, mime_type = await generate_video("A paper plane glides over a lake", "16:9")

    assert (data, mime_type) == (video_bytes, "video/mp4")
    request = client.requests[0][2]
    assert request["model"] == "gemini-omni-1.2-flash"
    assert request["response_format"] == {
        "type": "video",
        "duration": "6s",
        "resolution": "720p",
        "aspect_ratio": "16:9",
    }


@pytest.mark.asyncio
async def test_video_generation_downloads_google_files_uri():
    video_bytes = b"downloaded-video-bytes"
    client = FakeClient(
        [FakeResponse(200, {
            "steps": [{
                "type": "model_output",
                "content": [{
                    "type": "video",
                    "uri": "https://generativelanguage.googleapis.com/v1beta/files/abc123:download?alt=media",
                    "mime_type": "video/mp4",
                }],
            }],
        })],
        [FakeResponse(200, content=video_bytes, headers={"content-type": "video/mp4"})],
    )
    with patch("app.media.httpx.AsyncClient", return_value=client):
        from app.media import generate_video
        data, mime_type = await generate_video("A paper plane glides over a lake", "16:9")

    assert (data, mime_type) == (video_bytes, "video/mp4")
    assert client.download_requests == [(
        "https://generativelanguage.googleapis.com/v1beta/files/abc123:download?alt=media",
        {"x-goog-api-key": "expired_gemini_key"},
    )]


@pytest.mark.asyncio
async def test_media_rejects_non_google_download_uri():
    client = FakeClient([FakeResponse(200, {
        "steps": [{
            "type": "model_output",
            "content": [{"type": "video", "uri": "https://example.com/video.mp4"}],
        }],
    })])
    with patch("app.media.httpx.AsyncClient", return_value=client):
        from app.media import MediaGenerationError, generate_video
        with pytest.raises(MediaGenerationError, match="invalid download link"):
            await generate_video("A paper plane glides over a lake", "16:9")

    assert client.download_requests == []
