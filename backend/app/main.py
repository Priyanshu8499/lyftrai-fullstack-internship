"""FastAPI application entry point."""
from __future__ import annotations

import asyncio
import hashlib
import re
import secrets
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path
from re import fullmatch
from typing import Optional

from fastapi import FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

from app.config import get_settings
from app.database import check_db, delete_session_messages, get_media_asset, get_session_message_page, get_session_messages, init_db, remove_media_asset, reserve_media_generation, save_media_asset, save_messages
from app.llm import (
    AllProvidersUnavailable,
    call_with_fallback,
    extract_tokens,
    is_cache_hit,
    parse_simulate_header,
)
from app.models import (
    ChatRequest,
    ChatResponse,
    HealthResponse,
    MessageItem,
    MediaRequest,
    MediaResponse,
    SessionMessagesResponse,
)
from app.media import MediaGenerationError, generate_image, generate_video

# ---------------------------------------------------------------------------
# App setup
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(_: FastAPI):
    await init_db()
    yield


app = FastAPI(
    title="AI Chat API",
    version="1.0.0",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=lifespan,
)

settings = get_settings()

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.origins_list,
    allow_credentials=False,
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["Content-Type", "X-Simulate-Failure"],
)

_request_times = defaultdict(deque)
_media_request_times = defaultdict(deque)
_rate_window_seconds = 60
_rate_limit = 20
_media_rate_limit = 2
_max_request_bytes = 16 * 1024


def add_security_headers(response: Response) -> Response:
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    response.headers.setdefault("Cache-Control", "no-store")
    response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response


@app.middleware("http")
async def protect_api(request: Request, call_next):
    """Add baseline browser protections and bound public chat traffic."""
    if request.method == "POST" and request.url.path in {"/chat", "/media/image", "/media/video"}:
        try:
            if int(request.headers.get("content-length", "0")) > _max_request_bytes:
                return add_security_headers(JSONResponse(status_code=413, content={"detail": "request too large"}))
        except ValueError:
            return add_security_headers(JSONResponse(status_code=400, content={"detail": "invalid content length"}))

        client_ip = request.client.host if request.client else "unknown"
        now = time.monotonic()
        attempts = _request_times[client_ip]
        while attempts and now - attempts[0] >= _rate_window_seconds:
            attempts.popleft()
        if len(attempts) >= _rate_limit:
            return add_security_headers(JSONResponse(
                status_code=429,
                headers={"Retry-After": str(_rate_window_seconds)},
                content={"detail": "too many chat requests; try again shortly"},
            ))
        attempts.append(now)

        if request.url.path.startswith("/media/"):
            media_attempts = _media_request_times[client_ip]
            while media_attempts and now - media_attempts[0] >= _rate_window_seconds:
                media_attempts.popleft()
            if len(media_attempts) >= _media_rate_limit:
                return add_security_headers(JSONResponse(
                    status_code=429,
                    headers={"Retry-After": str(_rate_window_seconds)},
                    content={"detail": "media generation is limited; please try again shortly"},
                ))
            media_attempts.append(now)

    return add_security_headers(await call_next(request))


def validate_session_token(session_id: str) -> None:
    if not fullmatch(r"s-[0-9a-f]{64}", session_id):
        raise HTTPException(status_code=404, detail="session not found")


# ---------------------------------------------------------------------------
# Exception handlers — ensure no stack traces or HTML leak out
# ---------------------------------------------------------------------------


@app.exception_handler(Exception)
async def generic_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(status_code=500, content={"detail": "internal server error"})


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@app.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    await check_db()
    key_count = get_settings().configured_key_count
    if key_count < 2:
        raise HTTPException(
            status_code=503,
            detail="at least two provider API keys are required",
        )
    return HealthResponse(
        status="ok",
        keys_configured=key_count,
        cache_enabled=True,  # LiteLLM cache is always enabled
    )


@app.post("/chat", response_model=ChatResponse)
async def chat(
    body: ChatRequest,
    x_simulate_failure: Optional[str] = Header(default=None),
) -> ChatResponse:
    cfg = get_settings()

    # Parse failure simulation header (only when feature flag is on)
    simulate_failures = None
    if cfg.enable_failure_simulation and x_simulate_failure:
        simulate_failures = parse_simulate_header(x_simulate_failure)

    # Build messages list
    # Keep model context and database work bounded on long-running chats.
    history = await get_session_messages(body.session_id, limit=40)

    system_prompt = body.system_prompt or cfg.default_system_prompt
    llm_messages = []
    if system_prompt:
        llm_messages.append({"role": "system", "content": system_prompt})
    # Add history (only role + content for LLM context)
    for h in history:
        llm_messages.append({"role": h["role"], "content": h["content"]})
    # Append new user message
    llm_messages.append({"role": "user", "content": body.message})

    # Call LLM with failover
    start_time = time.monotonic()
    try:
        response, used_key_id, fallback_attempts, used_model = await asyncio.wait_for(
            call_with_fallback(
                messages=llm_messages,
                simulate_failures=simulate_failures,
            ),
            timeout=80,
        )
    except AllProvidersUnavailable:
        raise HTTPException(status_code=503, detail="all providers unavailable")
    except asyncio.TimeoutError:
        raise HTTPException(status_code=504, detail="the AI request timed out; please try again")

    latency_ms = int((time.monotonic() - start_time) * 1000)

    # Determine if this was a cache hit
    hit = is_cache_hit(response)
    resolution_source = "LLM_CACHE" if hit else "LIVE_INFERENCE"
    key_id_out = None if hit else used_key_id
    fa_out = 0 if hit else fallback_attempts

    # Extract reply text
    reply_text = response.choices[0].message.content
    if not isinstance(reply_text, str) or not reply_text.strip():
        raise HTTPException(status_code=503, detail="all providers unavailable")

    # Extract token counts
    input_tokens, output_tokens = extract_tokens(response)

    # Build metadata for storage
    assistant_meta = {
        "resolution_source": resolution_source,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
    }

    # Persist to DB
    await save_messages(
        session_id=body.session_id,
        user_content=body.message,
        assistant_content=reply_text,
        assistant_metadata=assistant_meta,
    )
    return ChatResponse(
        session_id=body.session_id,
        reply=reply_text,
        metadata={
            "resolution_source": resolution_source,
            "model": used_model,
            "latency_ms": latency_ms,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "key_id": key_id_out,
            "fallback_attempts": fa_out,
        },
    )


async def _generate_and_save_media(body: MediaRequest, media_type: str, client_ip: str) -> MediaResponse:
    settings = get_settings()
    client_hash = hashlib.sha256(client_ip.encode("utf-8")).hexdigest()
    allowed = await reserve_media_generation(
        client_hash,
        daily_limit=settings.media_daily_limit,
        ip_daily_limit=settings.media_per_ip_daily_limit,
    )
    if not allowed:
        raise HTTPException(status_code=429, detail="Jimmy has reached its daily media limit. Please try again tomorrow.")
    generator = generate_image if media_type == "image" else generate_video
    try:
        data, mime_type = await generator(body.prompt, body.aspect_ratio)
    except MediaGenerationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    except asyncio.TimeoutError as exc:
        raise HTTPException(status_code=504, detail="Media generation took too long. Please try again.") from exc

    allowed_types = {"image/png": ".png", "image/jpeg": ".jpg", "video/mp4": ".mp4"}
    extension = allowed_types.get(mime_type)
    if extension is None or (media_type == "video") != (mime_type == "video/mp4"):
        raise HTTPException(status_code=502, detail="The provider returned an unsupported media format.")

    asset_id = secrets.token_urlsafe(32)
    file_name = f"{asset_id}{extension}"
    media_dir = Path(settings.media_dir)
    file_path = media_dir / file_name
    try:
        await asyncio.to_thread(media_dir.mkdir, parents=True, exist_ok=True)
        await asyncio.to_thread(file_path.write_bytes, data)
        await save_media_asset(asset_id, body.session_id, file_name, mime_type)
        reply = "Image created." if media_type == "image" else "Video created."
        await save_messages(
            session_id=body.session_id,
            user_content=body.prompt,
            assistant_content=reply,
            assistant_metadata={
                "media_url": f"/media/{asset_id}",
                "media_type": media_type,
                "media_mime_type": mime_type,
            },
        )
    except Exception as exc:
        try:
            await asyncio.to_thread(file_path.unlink, missing_ok=True)
            await remove_media_asset(asset_id)
        except Exception:
            pass
        raise HTTPException(status_code=503, detail="Jimmy could not store this media file.") from exc
    return MediaResponse(
        session_id=body.session_id,
        reply=reply,
        media_url=f"/media/{asset_id}",
        media_type=media_type,
        media_mime_type=mime_type,
    )


@app.post("/media/image", response_model=MediaResponse)
async def create_image(body: MediaRequest, request: Request) -> MediaResponse:
    validate_session_token(body.session_id)
    client_ip = request.client.host if request.client else "unknown"
    return await _generate_and_save_media(body, "image", client_ip)


@app.post("/media/video", response_model=MediaResponse)
async def create_video(body: MediaRequest, request: Request) -> MediaResponse:
    validate_session_token(body.session_id)
    client_ip = request.client.host if request.client else "unknown"
    return await _generate_and_save_media(body, "video", client_ip)


@app.get("/media/{asset_id}")
async def get_media(asset_id: str) -> Response:
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", asset_id):
        raise HTTPException(status_code=404, detail="media not found")
    asset = await get_media_asset(asset_id)
    if not asset:
        raise HTTPException(status_code=404, detail="media not found")
    file_path = Path(get_settings().media_dir) / asset["file_name"]
    if not file_path.is_file():
        raise HTTPException(status_code=404, detail="media not found")
    return FileResponse(
        file_path,
        media_type=asset["mime_type"],
        headers={"Cache-Control": "private, max-age=3600"},
    )

@app.get("/sessions/{session_id}/messages", response_model=SessionMessagesResponse)
async def get_session(
    session_id: str,
    before_id: Optional[int] = Query(default=None, ge=1),
    limit: int = Query(default=100, ge=1, le=100),
) -> SessionMessagesResponse:
    validate_session_token(session_id)
    messages, next_before_id = await get_session_message_page(
        session_id, before_id=before_id, limit=limit
    )
    if not messages:
        raise HTTPException(status_code=404, detail="session not found")
    items = [MessageItem(**m) for m in messages]
    return SessionMessagesResponse(
        session_id=session_id, messages=items, next_before_id=next_before_id
    )


@app.delete("/sessions/{session_id}", status_code=204)
async def delete_session(session_id: str) -> Response:
    validate_session_token(session_id)
    deleted = await delete_session_messages(session_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="session not found")
    return Response(status_code=204)
