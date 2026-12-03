"""Async SQLite helpers using aiosqlite."""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import aiosqlite

from app.config import get_settings

CREATE_MESSAGES_TABLE = """
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT NOT NULL,
  role TEXT NOT NULL,
  content TEXT NOT NULL,
  metadata TEXT,
  created_at TEXT NOT NULL
);
"""

CREATE_SESSION_INDEX = """
CREATE INDEX IF NOT EXISTS idx_session_id ON messages(session_id);
"""

CREATE_MEDIA_TABLE = """
CREATE TABLE IF NOT EXISTS media_assets (
  id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL,
  file_name TEXT NOT NULL,
  mime_type TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_media_session_id ON media_assets(session_id);
CREATE TABLE IF NOT EXISTS media_daily_usage (
  usage_date TEXT NOT NULL,
  client_hash TEXT NOT NULL,
  generated_count INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (usage_date, client_hash)
);
"""


def _db_path() -> str:
    settings = get_settings()
    path = settings.db_path
    # Ensure the directory exists
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    return path


async def check_db() -> bool:
    """Verify the SQLite database is reachable."""
    async with aiosqlite.connect(_db_path()) as db:
        await db.execute("SELECT 1")
    return True


async def init_db() -> None:
    """Initialize the SQLite database (create tables if they don't exist)."""
    async with aiosqlite.connect(_db_path()) as db:
        await db.execute(CREATE_MESSAGES_TABLE)
        await db.execute(CREATE_SESSION_INDEX)
        await db.executescript(CREATE_MEDIA_TABLE)
        await db.commit()


async def save_media_asset(asset_id: str, session_id: str, file_name: str, mime_type: str) -> None:
    now = datetime.now(timezone.utc).isoformat()
    async with aiosqlite.connect(_db_path()) as db:
        await db.execute(
            "INSERT INTO media_assets (id, session_id, file_name, mime_type, created_at) VALUES (?, ?, ?, ?, ?)",
            (asset_id, session_id, file_name, mime_type, now),
        )
        await db.commit()


async def get_media_asset(asset_id: str) -> Optional[Dict[str, str]]:
    async with aiosqlite.connect(_db_path()) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            "SELECT file_name, mime_type FROM media_assets WHERE id = ?", (asset_id,)
        )
        async with cursor:
            row = await cursor.fetchone()
    return dict(row) if row else None


async def remove_media_asset(asset_id: str) -> None:
    async with aiosqlite.connect(_db_path()) as db:
        await db.execute("DELETE FROM media_assets WHERE id = ?", (asset_id,))
        await db.commit()


async def reserve_media_generation(client_hash: str, daily_limit: int, ip_daily_limit: int) -> bool:
    """Atomically reserve one daily media generation for an IP and the service."""
    today = datetime.now(timezone.utc).date().isoformat()
    async with aiosqlite.connect(_db_path()) as db:
        await db.execute("BEGIN IMMEDIATE")
        cursor = await db.execute(
            "SELECT generated_count FROM media_daily_usage WHERE usage_date = ? AND client_hash = ?",
            (today, client_hash),
        )
        async with cursor:
            client_row = await cursor.fetchone()
        cursor = await db.execute(
            "SELECT generated_count FROM media_daily_usage WHERE usage_date = ? AND client_hash = 'global'",
            (today,),
        )
        async with cursor:
            global_row = await cursor.fetchone()
        if (client_row and client_row[0] >= ip_daily_limit) or (
            global_row and global_row[0] >= daily_limit
        ):
            await db.rollback()
            return False
        for key in (client_hash, "global"):
            await db.execute(
                "INSERT INTO media_daily_usage (usage_date, client_hash, generated_count) VALUES (?, ?, 1) "
                "ON CONFLICT(usage_date, client_hash) DO UPDATE SET generated_count = generated_count + 1",
                (today, key),
            )
        await db.commit()
    return True


def _message_from_row(row: aiosqlite.Row) -> Dict[str, Any]:
    item: Dict[str, Any] = {
        "id": row["id"],
        "role": row["role"],
        "content": row["content"],
    }
    if row["metadata"]:
        item["metadata"] = json.loads(row["metadata"])
    return item


async def get_session_messages(
    session_id: str, limit: Optional[int] = None
) -> List[Dict[str, Any]]:
    """Return session messages in chronological order, optionally bounded to the latest rows."""
    async with aiosqlite.connect(_db_path()) as db:
        db.row_factory = aiosqlite.Row
        if limit is None:
            cursor = await db.execute(
                "SELECT id, role, content, metadata FROM messages WHERE session_id = ? ORDER BY id ASC",
                (session_id,),
            )
        else:
            cursor = await db.execute(
                "SELECT id, role, content, metadata FROM messages WHERE session_id = ? ORDER BY id DESC LIMIT ?",
                (session_id, limit),
            )
        async with cursor:
            rows = await cursor.fetchall()
    if limit is not None:
        rows.reverse()
    return [_message_from_row(row) for row in rows]


async def get_session_message_page(
    session_id: str, before_id: Optional[int] = None, limit: int = 100
) -> tuple[List[Dict[str, Any]], Optional[int]]:
    """Return the latest page before a stable message cursor and the next older cursor."""
    async with aiosqlite.connect(_db_path()) as db:
        db.row_factory = aiosqlite.Row
        if before_id is None:
            cursor = await db.execute(
                "SELECT id, role, content, metadata FROM messages WHERE session_id = ? ORDER BY id DESC LIMIT ?",
                (session_id, limit + 1),
            )
        else:
            cursor = await db.execute(
                "SELECT id, role, content, metadata FROM messages WHERE session_id = ? AND id < ? ORDER BY id DESC LIMIT ?",
                (session_id, before_id, limit + 1),
            )
        async with cursor:
            rows = await cursor.fetchall()

    has_more = len(rows) > limit
    page = rows[:limit]
    next_before_id = page[-1]["id"] if has_more else None
    page.reverse()
    return [_message_from_row(row) for row in page], next_before_id


async def delete_session_messages(session_id: str) -> bool:
    """Delete all stored messages for a session. Return whether it existed."""
    async with aiosqlite.connect(_db_path()) as db:
        async with db.execute(
            "DELETE FROM messages WHERE session_id = ?",
            (session_id,),
        ) as cursor:
            deleted = cursor.rowcount > 0
        await db.commit()
        cursor = await db.execute(
            "SELECT file_name FROM media_assets WHERE session_id = ?", (session_id,)
        )
        async with cursor:
            media_files = [row[0] for row in await cursor.fetchall()]
        await db.execute("DELETE FROM media_assets WHERE session_id = ?", (session_id,))
        await db.commit()
    for file_name in media_files:
        try:
            os.remove(os.path.join(get_settings().media_dir, file_name))
        except OSError:
            pass
    return deleted


async def save_messages(
    session_id: str,
    user_content: str,
    assistant_content: str,
    assistant_metadata: Dict[str, Any],
) -> None:
    """Persist the user message and assistant reply to the database."""
    now = datetime.now(timezone.utc).isoformat()
    async with aiosqlite.connect(_db_path()) as db:
        await db.execute(
            "INSERT INTO messages (session_id, role, content, metadata, created_at) VALUES (?, ?, ?, ?, ?)",
            (session_id, "user", user_content, None, now),
        )
        await db.execute(
            "INSERT INTO messages (session_id, role, content, metadata, created_at) VALUES (?, ?, ?, ?, ?)",
            (
                session_id,
                "assistant",
                assistant_content,
                json.dumps(assistant_metadata),
                now,
            ),
        )
        await db.commit()
