from collections import Counter
from datetime import date, timedelta
from typing import Dict, List, Optional, Tuple

import httpx
from fastapi import HTTPException

TMDB_API_BASE = "https://api.themoviedb.org/3"
TMDB_IMG_BASE = "https://image.tmdb.org/t/p/w342"

# Common TMDB TV Genre ID -> Chinese name
GENRE_MAP = {
    10759: "动作冒险",
    16: "动画",
    35: "喜剧",
    80: "犯罪",
    99: "纪录片",
    18: "剧情",
    10751: "家庭",
    10762: "儿童",
    9648: "悬疑",
    10763: "新闻",
    10764: "真人秀",
    10765: "科幻奇幻",
    10766: "肥皂剧",
    10767: "脱口秀",
    10768: "战争政治",
    37: "西部",
}


def _tmdb_auth(api_key: str) -> Tuple[dict, dict]:
    """Supports both TMDB v3 API Key (short hex) and v4 Read Access Token (JWT)."""
    key = (api_key or "").strip()
    if not key:
        raise HTTPException(status_code=400, detail="请先在设置中填写 TMDB API Key（或 v4 Read Access Token）")
    if len(key) > 60 or "." in key:
        return {"Authorization": f"Bearer {key}", "Accept": "application/json"}, {}
    return {"Accept": "application/json"}, {"api_key": key}


async def _tmdb_get(client: httpx.AsyncClient, api_key: str, path: str, params: Optional[dict] = None) -> dict:
    headers, base_params = _tmdb_auth(api_key)
    merged_params = {**base_params, **(params or {})}
    resp = await client.get(f"{TMDB_API_BASE}{path}", headers=headers, params=merged_params)
    if resp.status_code == 401:
        raise HTTPException(status_code=401, detail="TMDB API Key 无效（401），请检查设置")
    resp.raise_for_status()
    return resp.json()


async def test_tmdb_connection(api_key: str) -> dict:
    try:
        async with httpx.AsyncClient(timeout=12.0) as client:
            data = await _tmdb_get(client, api_key, "/configuration")
            ok = "images" in data
            return {"ok": ok}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"连接 TMDB 失败：{type(e).__name__}: {e}")


async def find_tmdb_id_by_external(
    client: httpx.AsyncClient, api_key: str, external_id: str, source: str
) -> int:
    """source: 'imdb_id' or 'tvdb_id'."""
    if not external_id:
        return 0
    try:
        data = await _tmdb_get(client, api_key, f"/find/{external_id}", {"external_source": source})
        tv_results = data.get("tv_results", [])
        if tv_results:
            return int(tv_results[0]["id"])
    except Exception:
        pass
    return 0


async def search_tmdb_tv(api_key: str, query: str, limit: int = 8) -> List[dict]:
    q = (query or "").strip()
    if not q:
        return []
    async with httpx.AsyncClient(timeout=15.0) as client:
        data = await _tmdb_get(client, api_key, "/search/tv", {"query": q, "language": "zh-CN"})
        out = []
        for r in data.get("results", [])[:limit]:
            poster = f"{TMDB_IMG_BASE}{r['poster_path']}" if r.get("poster_path") else ""
            out.append({
                "tmdb_id": int(r["id"]),
                "cn_title": r.get("name") or "",
                "original_title": r.get("original_name") or r.get("name") or "",
                "first_air_date": r.get("first_air_date") or "",
                "vote_average": round(float(r.get("vote_average") or 0.0), 1),
                "poster_url": poster,
                "overview": (r.get("overview") or "")[:160],
            })
        return out


async def get_tmdb_tv_details(client: httpx.AsyncClient, api_key: str, tmdb_id: int) -> dict:
    data = await _tmdb_get(client, api_key, f"/tv/{tmdb_id}", {"language": "zh-CN"})
    seasons = [
        s for s in data.get("seasons", [])
        if isinstance(s.get("season_number"), int) and s["season_number"] > 0
    ]
    # Only count seasons that have already aired or have at least 1 episode and air_date <= today+14d
    today_str = (date.today() + timedelta(days=14)).isoformat()
    aired_seasons = [
        s["season_number"]
        for s in seasons
        if s.get("air_date") and s["air_date"] <= today_str and (s.get("episode_count") or 0) > 0
    ]
    latest_aired_season = max(aired_seasons) if aired_seasons else int(data.get("number_of_seasons") or 0)

    next_ep = data.get("next_episode_to_air") or {}
    last_ep = data.get("last_episode_to_air") or {}

    genres = [g.get("name") for g in data.get("genres", []) if g.get("name")]
    networks = [n.get("name") for n in data.get("networks", []) if n.get("name")]
    poster = f"{TMDB_IMG_BASE}{data['poster_path']}" if data.get("poster_path") else ""

    return {
        "tmdb_id": int(tmdb_id),
        "cn_title": data.get("name") or "",
        "original_title": data.get("original_name") or data.get("name") or "",
        "status": data.get("status") or "",
        "tmdb_latest_season": latest_aired_season,
        "next_air_date": next_ep.get("air_date") or "",
        "last_air_date": last_ep.get("air_date") or "",
        "genres": genres,
        "networks": networks,
        "vote_average": round(float(data.get("vote_average") or 0.0), 1),
        "poster_url": poster,
        "overview": (data.get("overview") or "")[:240],
    }


def build_taste_profile(tracked_series: List[dict]) -> dict:
    genre_counter: Counter = Counter()
    network_counter: Counter = Counter()
    for s in tracked_series:
        for g in s.get("genres", []):
            genre_counter[g] += 1
        for n in s.get("networks", []):
            network_counter[n] += 1
    return {
        "top_genres": [g for g, _ in genre_counter.most_common(6)],
        "top_networks": [n for n, _ in network_counter.most_common(6)],
    }


async def discover_new_series(
    api_key: str,
    tracked_series: List[dict],
    dismissed_ids: set,
    watchlist_ids: set,
) -> dict:
    """Personalized radar for recent high-rated English TV series based on user's Plex/local library."""
    taste = build_taste_profile(tracked_series)
    existing_ids = {int(s["tmdb_id"]) for s in tracked_series if s.get("tmdb_id")}
    top_genres_set = set(taste["top_genres"])
    top_networks_set = set(taste["top_networks"])

    since_date = (date.today() - timedelta(days=180)).isoformat()
    today_str = date.today().isoformat()

    candidates: Dict[int, dict] = {}
    async with httpx.AsyncClient(timeout=18.0) as client:
        # 1. Recently premiered high-rated English shows
        disc = await _tmdb_get(
            client,
            api_key,
            "/discover/tv",
            {
                "language": "zh-CN",
                "sort_by": "popularity.desc",
                "first_air_date.gte": since_date,
                "first_air_date.lte": today_str,
                "vote_average.gte": 7.0,
                "vote_count.gte": 20,
                "with_original_language": "en",
                "without_genres": "10763,10764,10767",
                "page": 1,
            },
        )
        # 2. Weekly trending TV shows (catches breakout new shows)
        trend = await _tmdb_get(client, api_key, "/trending/tv/week", {"language": "zh-CN"})

        for src_tag, rows in [("新剧热播", disc.get("results", [])), ("本周趋势", trend.get("results", []))]:
            for r in rows:
                tid = int(r.get("id") or 0)
                if not tid or tid in existing_ids or tid in dismissed_ids:
                    continue
                if r.get("original_language") != "en":
                    continue
                if float(r.get("vote_average") or 0.0) < 7.0:
                    continue
                if tid not in candidates:
                    genre_names = [GENRE_MAP.get(gid, "") for gid in r.get("genre_ids", [])]
                    genre_names = [g for g in genre_names if g]
                    candidates[tid] = {
                        "tmdb_id": tid,
                        "cn_title": r.get("name") or "",
                        "title": r.get("original_name") or r.get("name") or "",
                        "first_air_date": r.get("first_air_date") or "",
                        "vote_average": round(float(r.get("vote_average") or 0.0), 1),
                        "popularity": float(r.get("popularity") or 0.0),
                        "genres": genre_names,
                        "networks": [],
                        "poster_url": f"{TMDB_IMG_BASE}{r['poster_path']}" if r.get("poster_path") else "",
                        "overview": (r.get("overview") or "")[:200],
                        "source_tag": src_tag,
                        "in_watchlist": tid in watchlist_ids,
                    }

        # Score and pick top 18, then enrich top 12 with networks from TMDB details
        ranked = []
        for item in candidates.values():
            matched_genres = [g for g in item["genres"] if g in top_genres_set]
            score = item["vote_average"] * 2.0 + len(matched_genres) * 3.0
            if item["first_air_date"] >= since_date:
                score += 2.5
            item["_score"] = score
            item["_matched_genres"] = matched_genres
            ranked.append(item)

        ranked.sort(key=lambda x: (x["_score"], x["popularity"]), reverse=True)
        top_items = ranked[:12]

        for item in top_items:
            try:
                det = await get_tmdb_tv_details(client, api_key, item["tmdb_id"])
                item["networks"] = det.get("networks", [])
                if det.get("genres"):
                    item["genres"] = det["genres"]
            except Exception:
                pass
            matched_nets = [n for n in item["networks"] if n in top_networks_set]
            reasons = []
            if item["_matched_genres"]:
                reasons.append("匹配题材：" + " / ".join(item["_matched_genres"][:2]))
            if matched_nets:
                reasons.append("你常看平台：" + " / ".join(matched_nets[:2]))
            if not reasons:
                reasons.append(f"{item['source_tag']} · TMDB {item['vote_average']} 分")
            item["reasons"] = reasons
            item.pop("_score", None)
            item.pop("_matched_genres", None)

    return {"taste_profile": taste, "items": top_items}
