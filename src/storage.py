from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class LeadRecord:
    source: str
    message_id: int
    link: str
    text: str
    score: int
    keywords: tuple[str, ...]
    message_date: str


@dataclass(frozen=True)
class SourceRecord:
    source_id: int
    source_type: str  # 'tg' | 'rss'
    handle: str | None
    url: str | None
    title: str
    enabled: bool


class Storage:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(path)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS leads (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source TEXT NOT NULL,
                message_id INTEGER NOT NULL,
                link TEXT NOT NULL,
                text TEXT NOT NULL,
                score INTEGER NOT NULL,
                keywords_json TEXT NOT NULL,
                message_date TEXT NOT NULL,
                notified_at TEXT,
                created_at TEXT NOT NULL,
                UNIQUE(source, message_id)
            );

            CREATE TABLE IF NOT EXISTS config (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS keywords (
                word TEXT PRIMARY KEY,
                weight INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS stop_words (
                word TEXT PRIMARY KEY
            );

            CREATE TABLE IF NOT EXISTS sources (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_type TEXT NOT NULL CHECK(source_type IN ('tg', 'rss')),
                handle TEXT,
                url TEXT,
                title TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1
            );
            """
        )
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def record_or_should_retry(self, lead: LeadRecord) -> bool:
        existing = self._conn.execute(
            "SELECT notified_at FROM leads WHERE source = ? AND message_id = ?",
            (lead.source, lead.message_id),
        ).fetchone()
        if existing:
            return existing["notified_at"] is None

        self._conn.execute(
            """
            INSERT INTO leads(
                source, message_id, link, text, score, keywords_json,
                message_date, notified_at, created_at
            )
            VALUES(?, ?, ?, ?, ?, ?, ?, NULL, ?)
            """,
            (
                lead.source,
                lead.message_id,
                lead.link,
                lead.text,
                lead.score,
                json.dumps(list(lead.keywords), ensure_ascii=False),
                lead.message_date,
                utc_now(),
            ),
        )
        self._conn.commit()
        return True

    def mark_notified(self, source: str, message_id: int) -> None:
        self._conn.execute(
            "UPDATE leads SET notified_at = ? WHERE source = ? AND message_id = ?",
            (utc_now(), source, message_id),
        )
        self._conn.commit()

    def stats(self) -> dict[str, int]:
        lead_count = self._conn.execute("SELECT COUNT(*) AS count FROM leads").fetchone()["count"]
        pending_count = self._conn.execute(
            "SELECT COUNT(*) AS count FROM leads WHERE notified_at IS NULL"
        ).fetchone()["count"]
        return {
            "leads": int(lead_count),
            "pending": int(pending_count),
        }

    # Config
    def get_config(self, key: str) -> str | None:
        row = self._conn.execute(
            "SELECT value FROM config WHERE key = ?", (key,)
        ).fetchone()
        return row["value"] if row else None

    def set_config(self, key: str, value: str) -> None:
        self._conn.execute(
            "INSERT INTO config(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        self._conn.commit()

    # Keywords
    def get_keywords(self) -> dict[str, int]:
        rows = self._conn.execute("SELECT word, weight FROM keywords ORDER BY word").fetchall()
        return {row["word"]: row["weight"] for row in rows}

    def set_keyword(self, word: str, weight: int) -> None:
        self._conn.execute(
            "INSERT INTO keywords(word, weight) VALUES(?, ?) ON CONFLICT(word) DO UPDATE SET weight = excluded.weight",
            (word, weight),
        )
        self._conn.commit()

    def delete_keyword(self, word: str) -> None:
        self._conn.execute("DELETE FROM keywords WHERE word = ?", (word,))
        self._conn.commit()

    # Stop words
    def get_stop_words(self) -> list[str]:
        rows = self._conn.execute("SELECT word FROM stop_words ORDER BY word").fetchall()
        return [row["word"] for row in rows]

    def set_stop_word(self, word: str) -> None:
        self._conn.execute(
            "INSERT INTO stop_words(word) VALUES(?) ON CONFLICT(word) DO NOTHING",
            (word,),
        )
        self._conn.commit()

    def delete_stop_word(self, word: str) -> None:
        self._conn.execute("DELETE FROM stop_words WHERE word = ?", (word,))
        self._conn.commit()

    # Sources
    def get_sources(self) -> list[SourceRecord]:
        rows = self._conn.execute(
            "SELECT id, source_type, handle, url, title, enabled FROM sources ORDER BY id"
        ).fetchall()
        return [
            SourceRecord(
                source_id=row["id"],
                source_type=row["source_type"],
                handle=row["handle"],
                url=row["url"],
                title=row["title"],
                enabled=bool(row["enabled"]),
            )
            for row in rows
        ]

    def add_source(self, source_type: str, handle: str | None, url: str | None, title: str) -> int:
        cursor = self._conn.execute(
            "INSERT INTO sources(source_type, handle, url, title) VALUES(?, ?, ?, ?)",
            (source_type, handle, url, title),
        )
        self._conn.commit()
        return cursor.lastrowid

    def delete_source(self, id: int) -> None:
        self._conn.execute("DELETE FROM sources WHERE id = ?", (id,))
        self._conn.commit()

    def toggle_source(self, id: int) -> bool:
        self._conn.execute(
            "UPDATE sources SET enabled = CASE WHEN enabled THEN 0 ELSE 1 END WHERE id = ?",
            (id,),
        )
        self._conn.commit()
        row = self._conn.execute("SELECT enabled FROM sources WHERE id = ?", (id,)).fetchone()
        return bool(row["enabled"]) if row else False
