# Jimmy — AI Chat

Jimmy is a full-stack AI chat application with a LiteLLM gateway, response caching, automatic key failover, and multi-turn conversation support.

## 1. Live URLs

- **Frontend**: https://lyftrai-chat-frontend.onrender.com
- **Backend**: https://lyftrai-chat-backend.onrender.com
- **Health Check**: https://lyftrai-chat-backend.onrender.com/health

## 2. Run locally: with Docker and without

### With Docker (recommended)

Prerequisites: Docker, Docker Compose, make

1. Clone the repository
2. Copy `.env.example` to `.env` and configure provider keys. Gemini keys go in `LLM_API_KEYS`; optional Groq keys go in `GROQ_API_KEYS` (comma-separated). The legacy single-key variable `GROQ_API_KEY` remains supported.
3. Run:
```bash
make up
```
- Frontend: http://localhost:3000
- Backend: http://localhost:8000

To stop:
```bash
make down
```

**Backend tests:** install `backend/requirements-dev.txt`, then run `python -m pytest -q` from `backend/`.

### Without Docker

**Backend:**
```bash
cd backend
pip install -r requirements.txt
export LLM_API_KEYS=your_key1,your_key2
export DATABASE_URL=sqlite:///./app.db
export ALLOWED_ORIGINS=http://localhost:3000
export ENABLE_FAILURE_SIMULATION=true
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

**Frontend:**
```bash
cd frontend
npm install
echo "VITE_API_URL=http://localhost:8000" > .env
npm run dev
```

## 3. Design decisions: key fallback, caching, SQLite session storage

### Key Fallback
The backend keeps each provider key paired with its own model. If `GROQ_API_KEYS` (or legacy `GROQ_API_KEY`) is configured, Groq providers are tried first using `GROQ_MODEL`; Gemini keys from `LLM_API_KEYS` follow using `LLM_MODEL`. A key is never sent to another provider. If a provider returns an invalid-key, 429/quota, or 5xx error, the system tries the next configured credential. Rejected Groq credentials are skipped for later requests until restart or reconfiguration. `fallback_attempts` reports how many attempts failed before success. Health reports the total configured credential count and requires at least two.

### Image and video creation
The composer can create 1K images with Gemini 3.1 Flash Image and six-second, 720p clips with Gemini Omni Flash 1.2 through the Gemini Interactions API. These features use the Gemini keys from `LLM_API_KEYS`; Groq keys are never sent to Google. Media creation is limited per IP and globally each day (defaults: three per IP and eight across the service), plus a two-request-per-minute burst limit and two simultaneous provider calls per backend process. Video generation requires Gemini API paid-tier access and incurs provider usage charges. Output files are written to `MEDIA_DIR` (default `/data/media`) and are removed when their conversation is cleared. Configure persistent storage at that path if generated media must survive deploys; the current free Render service uses ephemeral storage.

This is implemented manually (not using LiteLLM's Router) to give precise control over which key succeeded and to properly report `key_id` and `fallback_attempts` in the response metadata. The service health check requires at least two configured keys.

### Caching
LiteLLM's built-in in-memory cache is used. The cache key is derived from the model name + the full message list (system prompt + conversation history + new message). This means:
- The same question asked with the same conversation context will return a cached response
- A cache hit is detected via `response._hidden_params.get('cache_hit')` 
- Cache hits report `resolution_source: "LLM_CACHE"`, `key_id: null`, and are significantly faster

The cache lives in-memory, so it resets on backend restart. For persistence, a disk cache under `/data/litellm_cache` could be used.

### SQLite Session Storage
Session history is stored in SQLite in a `messages` table. Each message records its `session_id`, `role`, `content`, optional `metadata` (JSON), and `created_at` timestamp. The database file is stored at `/data/app.db`. Docker Compose mounts a named volume locally so history survives container restarts. The selected Render free service has ephemeral storage, so hosted history resets when the service restarts or redeploys.

The schema is created automatically on startup. Using aiosqlite for async compatibility with FastAPI.

## 4. Verification: how to see failover, cache hits and per-message token usage

### Cache Hit
1. Send a message: "What is the capital of France?"
2. Open a new session and send the same first message again. The cache key includes the full message list, so reusing a session after its history changes is a different request.
3. The second response shows `resolution_source: LLM_CACHE` and much lower latency

### Failover with X-Simulate-Failure
Test key_1 failing over to key_2:
```bash
curl -X POST https://lyftrai-chat-backend.onrender.com/chat \
  -H "Content-Type: application/json" \
  -H "X-Simulate-Failure: key_1=429" \
  -d '{"session_id": "test-1", "message": "Hello"}'
# Response: key_id = "key_2", fallback_attempts = 1
```

Test all keys failing:
```bash
curl -X POST https://lyftrai-chat-backend.onrender.com/chat \
  -H "Content-Type: application/json" \
  -H "X-Simulate-Failure: *=429" \
  -d '{"session_id": "test-2", "message": "Hello"}'
# Response: 503 {"detail": "all providers unavailable"}
```

The supported simulated statuses are `429`, `500`, `502`, and `503`. A failed request is not written to session history.

### Per-Message Token Usage
Every response includes `input_tokens` and `output_tokens`. These are per-request values (not cumulative). Two identical first messages in separate sessions will report approximately the same token counts.

### Health Check
```bash
curl https://lyftrai-chat-backend.onrender.com/health
# {"status": "ok", "keys_configured": 2, "cache_enabled": true}
```

### Session history

```bash
curl https://lyftrai-chat-backend.onrender.com/sessions/test-1/messages
```

The endpoint returns user and assistant messages oldest first. Unknown sessions return `404` with a JSON `detail` field.

## 5. Setup Used: your editor and AI tools

- **Editor**: VS Code with GitHub Copilot
- **AI Tools**: Antigravity (Google DeepMind) for code generation and architecture guidance
- **LLM Integration**: LiteLLM for unified API access, caching, and fallback
- **Models**: Google Gemini 2.0 Flash

## 6. Bonus features

- **Failure simulation hook**: The `X-Simulate-Failure` header can be used from any API client to demonstrate failover without consuming provider quota.
- **Session persistence display**: Session ID shown in UI so users can share/restore conversations
- **Cache hit visual indicator**: Cache hits highlighted differently in the UI for clear visual feedback
- **System prompt override**: Per-session system prompt configuration
