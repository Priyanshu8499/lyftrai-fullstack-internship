"""Application settings loaded from environment variables."""
from __future__ import annotations

import os
from functools import lru_cache
from typing import List, Optional

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Comma-separated Gemini API keys
    llm_api_keys: str = ""

    # SQLite database path extracted from DATABASE_URL
    database_url: str = "sqlite:////data/app.db"

    # CORS origins
    allowed_origins: str = "http://localhost:3000"

    # Whether failure simulation via header is enabled
    enable_failure_simulation: bool = False

    # Default system prompt
    default_system_prompt: Optional[str] = "You are a helpful assistant."

    # LiteLLM model name
    llm_model: str = "gemini/gemini-2.0-flash"

    # Optional Groq credentials, kept separate from Gemini credentials.
    # GROQ_API_KEY remains supported for existing deployments.
    groq_api_keys: str = ""
    groq_api_key: str = ""
    groq_model: str = "groq/openai/gpt-oss-20b"

    # Gemini Interactions API media models (can use the existing Gemini keys).
    gemini_image_model: str = "gemini-3.1-flash-image"
    gemini_video_model: str = "gemini-omni-1.2-flash"
    media_dir: str = "/data/media"
    media_daily_limit: int = 8
    media_per_ip_daily_limit: int = 3

    @property
    def key_pool(self) -> List[tuple[str, str]]:
        """Return [(key_id, api_key), ...] from LLM_API_KEYS env var."""
        if not self.llm_api_keys.strip():
            return []
        raw_keys = [k.strip() for k in self.llm_api_keys.split(",") if k.strip()]
        return [(f"key_{i + 1}", key) for i, key in enumerate(raw_keys)]

    @property
    def groq_key_pool(self) -> List[tuple[str, str]]:
        """Return configured Groq keys, with legacy single-key compatibility."""
        raw_keys = [
            key.strip()
            for value in (self.groq_api_keys, self.groq_api_key)
            for key in value.split(",")
            if key.strip()
        ]
        unique_keys = list(dict.fromkeys(raw_keys))
        return [(f"groq_key_{i + 1}", key) for i, key in enumerate(unique_keys)]

    @property
    def configured_key_count(self) -> int:
        """Count configured credentials across providers."""
        return len(self.key_pool) + len(self.groq_key_pool)

    @property
    def db_path(self) -> str:
        """Extract filesystem path from DATABASE_URL (strips sqlite://// prefix)."""
        url = self.database_url
        if url.startswith("sqlite:////"):
            return "/" + url[len("sqlite:////"):]
        if url.startswith("sqlite:///"):
            return url[len("sqlite:///"):]
        return url

    @property
    def origins_list(self) -> List[str]:
        return [o.strip() for o in self.allowed_origins.split(",") if o.strip()]


@lru_cache()
def get_settings() -> Settings:
    return Settings()
