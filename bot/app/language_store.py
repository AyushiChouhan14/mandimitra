"""SQLite store: Telegram chat_id → preferred UI language (default Hindi)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from app.config import DEFAULT_LANGUAGE
from app.copy import normalize_language


class LanguageStore:
    def __init__(self, db_path: Path) -> None:
        self._path = db_path
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS user_language (
                    chat_id INTEGER PRIMARY KEY,
                    language TEXT NOT NULL DEFAULT 'hi',
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.commit()

    def get_language(self, chat_id: int) -> str:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT language FROM user_language WHERE chat_id = ?",
                (chat_id,),
            ).fetchone()
        if row is None:
            return DEFAULT_LANGUAGE
        return normalize_language(str(row["language"]))

    def set_language(self, chat_id: int, language: str) -> str:
        code = normalize_language(language)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO user_language (chat_id, language, updated_at)
                VALUES (?, ?, datetime('now'))
                ON CONFLICT(chat_id) DO UPDATE SET
                    language = excluded.language,
                    updated_at = excluded.updated_at
                """,
                (chat_id, code),
            )
            conn.commit()
        return code
