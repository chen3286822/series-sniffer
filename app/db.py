import json
import sqlite3
import time
from pathlib import Path
from typing import Dict, List, Optional

from config import DATA_DIR

DB_PATH = DATA_DIR / "series.db"


def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with get_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS tracked_series (
                series_key TEXT PRIMARY KEY,
                source TEXT DEFAULT 'plex',
                title TEXT NOT NULL,
                original_title TEXT DEFAULT '',
                cn_title TEXT DEFAULT '',
                folder_name TEXT DEFAULT '',
                plex_rating_key TEXT DEFAULT '',
                tmdb_id INTEGER DEFAULT 0,
                poster_url TEXT DEFAULT '',
                status TEXT DEFAULT '',
                local_max_season INTEGER DEFAULT 0,
                local_seasons_json TEXT DEFAULT '[]',
                plex_viewed_count INTEGER DEFAULT 0,
                plex_leaf_count INTEGER DEFAULT 0,
                tmdb_latest_season INTEGER DEFAULT 0,
                next_air_date TEXT DEFAULT '',
                last_air_date TEXT DEFAULT '',
                has_new_season INTEGER DEFAULT 0,
                genres_json TEXT DEFAULT '[]',
                networks_json TEXT DEFAULT '[]',
                vote_average REAL DEFAULT 0.0,
                overview TEXT DEFAULT '',
                muted INTEGER DEFAULT 0,
                manual_tmdb INTEGER DEFAULT 0,
                updated_at INTEGER DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS dismissed_discover (
                tmdb_id INTEGER PRIMARY KEY,
                title TEXT DEFAULT '',
                created_at INTEGER DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS watchlist (
                tmdb_id INTEGER PRIMARY KEY,
                title TEXT NOT NULL,
                cn_title TEXT DEFAULT '',
                poster_url TEXT DEFAULT '',
                first_air_date TEXT DEFAULT '',
                vote_average REAL DEFAULT 0.0,
                genres_json TEXT DEFAULT '[]',
                networks_json TEXT DEFAULT '[]',
                overview TEXT DEFAULT '',
                created_at INTEGER DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS notify_log (
                dedup_key TEXT PRIMARY KEY,
                message TEXT DEFAULT '',
                sent_at INTEGER DEFAULT 0
            );
            """
        )


def list_tracked_series() -> List[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT * FROM tracked_series
            ORDER BY has_new_season DESC, muted ASC,
                     CASE WHEN status = 'Returning Series' THEN 0 ELSE 1 END,
                     title COLLATE NOCASE ASC
            """
        ).fetchall()
    result = []
    for r in rows:
        d = dict(r)
        d["local_seasons"] = json.loads(d.pop("local_seasons_json", "[]") or "[]")
        d["genres"] = json.loads(d.pop("genres_json", "[]") or "[]")
        d["networks"] = json.loads(d.pop("networks_json", "[]") or "[]")
        d["has_new_season"] = bool(d["has_new_season"])
        d["muted"] = bool(d["muted"])
        d["manual_tmdb"] = bool(d["manual_tmdb"])
        result.append(d)
    return result


def get_tracked_by_key(series_key: str) -> Optional[dict]:
    with get_conn() as conn:
        r = conn.execute("SELECT * FROM tracked_series WHERE series_key = ?", (series_key,)).fetchone()
    if not r:
        return None
    d = dict(r)
    d["local_seasons"] = json.loads(d.pop("local_seasons_json", "[]") or "[]")
    d["genres"] = json.loads(d.pop("genres_json", "[]") or "[]")
    d["networks"] = json.loads(d.pop("networks_json", "[]") or "[]")
    return d


def upsert_tracked_series(item: dict) -> None:
    now = int(time.time())
    with get_conn() as conn:
        existing = conn.execute(
            "SELECT muted, manual_tmdb, tmdb_id FROM tracked_series WHERE series_key = ?",
            (item["series_key"],),
        ).fetchone()
        muted = existing["muted"] if existing else 0
        manual_tmdb = existing["manual_tmdb"] if existing else int(item.get("manual_tmdb", 0))
        tmdb_id = existing["tmdb_id"] if (existing and existing["manual_tmdb"] and not item.get("force_tmdb")) else int(item.get("tmdb_id", 0))

        conn.execute(
            """
            INSERT INTO tracked_series (
                series_key, source, title, original_title, cn_title, folder_name,
                plex_rating_key, tmdb_id, poster_url, status, local_max_season,
                local_seasons_json, plex_viewed_count, plex_leaf_count,
                tmdb_latest_season, next_air_date, last_air_date, has_new_season,
                genres_json, networks_json, vote_average, overview,
                muted, manual_tmdb, updated_at
            ) VALUES (
                ?, ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?,
                ?, ?, ?,
                ?, ?, ?, ?,
                ?, ?, ?, ?,
                ?, ?, ?
            )
            ON CONFLICT(series_key) DO UPDATE SET
                source = excluded.source,
                title = excluded.title,
                original_title = excluded.original_title,
                cn_title = CASE WHEN excluded.cn_title != '' THEN excluded.cn_title ELSE tracked_series.cn_title END,
                folder_name = CASE WHEN excluded.folder_name != '' THEN excluded.folder_name ELSE tracked_series.folder_name END,
                plex_rating_key = CASE WHEN excluded.plex_rating_key != '' THEN excluded.plex_rating_key ELSE tracked_series.plex_rating_key END,
                tmdb_id = excluded.tmdb_id,
                poster_url = CASE WHEN excluded.poster_url != '' THEN excluded.poster_url ELSE tracked_series.poster_url END,
                status = CASE WHEN excluded.status != '' THEN excluded.status ELSE tracked_series.status END,
                local_max_season = excluded.local_max_season,
                local_seasons_json = excluded.local_seasons_json,
                plex_viewed_count = excluded.plex_viewed_count,
                plex_leaf_count = excluded.plex_leaf_count,
                tmdb_latest_season = excluded.tmdb_latest_season,
                next_air_date = excluded.next_air_date,
                last_air_date = excluded.last_air_date,
                has_new_season = excluded.has_new_season,
                genres_json = excluded.genres_json,
                networks_json = excluded.networks_json,
                vote_average = excluded.vote_average,
                overview = CASE WHEN excluded.overview != '' THEN excluded.overview ELSE tracked_series.overview END,
                manual_tmdb = excluded.manual_tmdb,
                updated_at = excluded.updated_at
            """,
            (
                item["series_key"],
                item.get("source", "plex"),
                item.get("title", ""),
                item.get("original_title", ""),
                item.get("cn_title", ""),
                item.get("folder_name", ""),
                str(item.get("plex_rating_key", "")),
                tmdb_id,
                item.get("poster_url", ""),
                item.get("status", ""),
                int(item.get("local_max_season", 0)),
                json.dumps(item.get("local_seasons", []), ensure_ascii=False),
                int(item.get("plex_viewed_count", 0)),
                int(item.get("plex_leaf_count", 0)),
                int(item.get("tmdb_latest_season", 0)),
                item.get("next_air_date", ""),
                item.get("last_air_date", ""),
                1 if item.get("has_new_season") else 0,
                json.dumps(item.get("genres", []), ensure_ascii=False),
                json.dumps(item.get("networks", []), ensure_ascii=False),
                float(item.get("vote_average", 0.0)),
                item.get("overview", ""),
                muted,
                manual_tmdb,
                now,
            ),
        )


def set_series_muted(series_key: str, muted: bool) -> None:
    with get_conn() as conn:
        conn.execute(
            "UPDATE tracked_series SET muted = ? WHERE series_key = ?",
            (1 if muted else 0, series_key),
        )


def delete_tracked_series(series_key: str) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM tracked_series WHERE series_key = ?", (series_key,))


def get_dismissed_ids() -> set:
    with get_conn() as conn:
        rows = conn.execute("SELECT tmdb_id FROM dismissed_discover").fetchall()
    return {int(r["tmdb_id"]) for r in rows}


def dismiss_discover_item(tmdb_id: int, title: str = "") -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO dismissed_discover (tmdb_id, title, created_at) VALUES (?, ?, ?)",
            (int(tmdb_id), title, int(time.time())),
        )


def list_watchlist() -> List[dict]:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM watchlist ORDER BY created_at DESC").fetchall()
    result = []
    for r in rows:
        d = dict(r)
        d["genres"] = json.loads(d.pop("genres_json", "[]") or "[]")
        d["networks"] = json.loads(d.pop("networks_json", "[]") or "[]")
        result.append(d)
    return result


def add_to_watchlist(item: dict) -> None:
    with get_conn() as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO watchlist (
                tmdb_id, title, cn_title, poster_url, first_air_date,
                vote_average, genres_json, networks_json, overview, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                int(item["tmdb_id"]),
                item.get("title", ""),
                item.get("cn_title", ""),
                item.get("poster_url", ""),
                item.get("first_air_date", ""),
                float(item.get("vote_average", 0.0)),
                json.dumps(item.get("genres", []), ensure_ascii=False),
                json.dumps(item.get("networks", []), ensure_ascii=False),
                item.get("overview", ""),
                int(time.time()),
            ),
        )


def remove_from_watchlist(tmdb_id: int) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM watchlist WHERE tmdb_id = ?", (int(tmdb_id),))


def was_notified(dedup_key: str) -> bool:
    with get_conn() as conn:
        r = conn.execute("SELECT 1 FROM notify_log WHERE dedup_key = ?", (dedup_key,)).fetchone()
    return r is not None


def mark_notified(dedup_key: str, message: str = "") -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO notify_log (dedup_key, message, sent_at) VALUES (?, ?, ?)",
            (dedup_key, message, int(time.time())),
        )
