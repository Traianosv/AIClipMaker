"""Tiny SQLite layer. JSON columns are stored as text and decoded on read."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from typing import Any

from .settings import DB_PATH

_lock = threading.RLock()
_conn = sqlite3.connect(DB_PATH, check_same_thread=False, isolation_level=None)
_conn.row_factory = sqlite3.Row
_conn.execute("PRAGMA journal_mode=WAL")

JSON_COLS = {"scores", "risks", "platform_fit", "edits", "layout", "options", "hashtags", "keywords", "stages", "moments", "meta"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
  id TEXT PRIMARY KEY, origin TEXT, name TEXT, path TEXT, youtube_url TEXT,
  duration_s REAL, fps REAL, width INTEGER, height INTEGER, language TEXT,
  rights_attested_at REAL, moments TEXT, created_at REAL
);
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY, source_id TEXT, status TEXT, stage TEXT, progress REAL,
  stages TEXT, options TEXT, error TEXT, message TEXT, created_at REAL, finished_at REAL
);
CREATE TABLE IF NOT EXISTS candidates (
  id TEXT PRIMARY KEY, job_id TEXT, start REAL, end REAL, scores TEXT, total REAL,
  confidence REAL, why TEXT, risks TEXT, hook_line TEXT, title TEXT,
  on_screen_hook_text TEXT, hashtags TEXT, keywords TEXT, platform_fit TEXT,
  rank INTEGER, status TEXT
);
CREATE TABLE IF NOT EXISTS clips (
  id TEXT PRIMARY KEY, job_id TEXT, candidate_id TEXT, source_id TEXT,
  start REAL, end REAL, caption_style TEXT, caption_lang TEXT, edits TEXT,
  layout TEXT, status TEXT, preview_start REAL, preview_end REAL,
  preview_status TEXT, rank INTEGER, meta TEXT, review TEXT
);
CREATE TABLE IF NOT EXISTS renders (
  id TEXT PRIMARY KEY, clip_id TEXT, preset TEXT, status TEXT, progress REAL,
  path TEXT, kit_path TEXT, duration_s REAL, size_bytes INTEGER, error TEXT, created_at REAL
);
CREATE TABLE IF NOT EXISTS posts (
  id TEXT PRIMARY KEY, render_id TEXT, clip_id TEXT, platform TEXT, status TEXT, progress REAL,
  url TEXT, error TEXT, created_at REAL, due_at REAL, published_at REAL, title TEXT, caption TEXT, privacy TEXT,
  remote_id TEXT, attempts INTEGER, retry_at REAL, meta TEXT, views INTEGER, likes INTEGER, comments INTEGER,
  shares INTEGER, stats_at REAL, gone INTEGER
);
CREATE TABLE IF NOT EXISTS post_stats (
  post_id TEXT, at REAL, views INTEGER, likes INTEGER, comments INTEGER, shares INTEGER
);
CREATE TABLE IF NOT EXISTS channels (
  id TEXT PRIMARY KEY, url TEXT, platform TEXT, handle TEXT, name TEXT, avatar TEXT, options TEXT,
  live INTEGER, enabled INTEGER, is_live INTEGER, fails INTEGER, error TEXT, checked_at REAL,
  rights_attested_at REAL, created_at REAL
);
CREATE TABLE IF NOT EXISTS channel_videos (
  id TEXT PRIMARY KEY, channel_id TEXT, url TEXT, title TEXT, duration_s REAL, state TEXT, note TEXT,
  job_id TEXT, attempts INTEGER, found_at REAL
);
"""
with _lock:
    _conn.executescript(SCHEMA)
    for _table, _cols in {      # columns added after the first release
        "renders": ["saved_to TEXT"],
        "clips": ["review TEXT"],
        "posts": ["due_at REAL", "published_at REAL", "title TEXT", "caption TEXT", "privacy TEXT", "remote_id TEXT", "attempts INTEGER",
                  "retry_at REAL", "meta TEXT", "views INTEGER", "likes INTEGER", "comments INTEGER", "shares INTEGER", "stats_at REAL", "gone INTEGER"],
    }.items():
        for _col in _cols:
            try:
                _conn.execute(f"ALTER TABLE {_table} ADD COLUMN {_col}")
            except sqlite3.OperationalError:
                pass  # column already exists


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def _decode(row: sqlite3.Row | None) -> dict | None:
    if row is None:
        return None
    d = dict(row)
    for k in d:
        if k in JSON_COLS and isinstance(d[k], str):
            try:
                d[k] = json.loads(d[k])
            except ValueError:
                pass
    return d


def _encode(values: dict) -> dict:
    return {k: (json.dumps(v, ensure_ascii=False) if k in JSON_COLS and v is not None else v) for k, v in values.items()}


def insert(table: str, values: dict) -> dict:
    v = _encode(values)
    with _lock:
        _conn.execute(
            f"INSERT INTO {table} ({','.join(v)}) VALUES ({','.join('?' * len(v))})", list(v.values())
        )
    return values


def update(table: str, id_: str, **values: Any) -> None:
    if not values:
        return
    v = _encode(values)
    with _lock:
        _conn.execute(f"UPDATE {table} SET {','.join(k + '=?' for k in v)} WHERE id=?", [*v.values(), id_])


def claim(table: str, id_: str, was: str, **values: Any) -> bool:
    """Change a row only while its status is still `was`. False when someone else was faster."""
    v = _encode(values)
    with _lock:
        cur = _conn.execute(f"UPDATE {table} SET {','.join(k + '=?' for k in v)} WHERE id=? AND status=?", [*v.values(), id_, was])
        return cur.rowcount == 1


def get(table: str, id_: str) -> dict | None:
    with _lock:
        return _decode(_conn.execute(f"SELECT * FROM {table} WHERE id=?", [id_]).fetchone())


def query(sql: str, args: list | tuple = ()) -> list[dict]:
    with _lock:
        return [_decode(r) for r in _conn.execute(sql, args).fetchall()]


def delete(table: str, where: str, args: list | tuple) -> None:
    with _lock:
        _conn.execute(f"DELETE FROM {table} WHERE {where}", args)


def now() -> float:
    return time.time()
