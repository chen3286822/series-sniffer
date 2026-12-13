import re
from typing import Dict, List, Optional

import httpx
from fastapi import HTTPException


def _plex_headers(token: str) -> dict:
    return {
        "X-Plex-Token": token.strip(),
        "Accept": "application/json",
    }


def _parse_guids(guids: list) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for g in guids or []:
        gid = g.get("id", "") if isinstance(g, dict) else str(g)
        if gid.startswith("tmdb://"):
            out["tmdb"] = gid.split("://", 1)[1].split("?")[0]
        elif gid.startswith("imdb://"):
            out["imdb"] = gid.split("://", 1)[1].split("?")[0]
        elif gid.startswith("tvdb://"):
            out["tvdb"] = gid.split("://", 1)[1].split("?")[0]
    return out


async def test_plex_connection(cfg: dict) -> dict:
    url = (cfg.get("plex_url") or "").rstrip("/")
    token = (cfg.get("plex_token") or "").strip()
    if not url or not token:
        raise HTTPException(status_code=400, detail="请先填写 Plex 地址和 X-Plex-Token")
    try:
        async with httpx.AsyncClient(timeout=10.0, verify=False) as client:
            r = await client.get(f"{url}/library/sections", headers=_plex_headers(token))
            if r.status_code == 401:
                raise HTTPException(status_code=401, detail="Plex Token 无效（401 Unauthorized）")
            r.raise_for_status()
            data = r.json()
            dirs = data.get("MediaContainer", {}).get("Directory", [])
            tv_sections = [
                {"key": d.get("key"), "title": d.get("title")}
                for d in dirs
                if d.get("type") == "show"
            ]
            return {"ok": True, "tv_sections": tv_sections}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"连接 Plex 失败：{type(e).__name__}: {e}")


async def fetch_plex_shows(cfg: dict) -> List[dict]:
    """Fetch all TV shows from Plex with GUIDs (tmdb/imdb/tvdb), seasons, and watch stats."""
    url = (cfg.get("plex_url") or "").rstrip("/")
    token = (cfg.get("plex_token") or "").strip()
    if not url or not token:
        return []

    headers = _plex_headers(token)
    shows: List[dict] = []

    async with httpx.AsyncClient(timeout=20.0, verify=False) as client:
        sec_r = await client.get(f"{url}/library/sections", headers=headers)
        sec_r.raise_for_status()
        dirs = sec_r.json().get("MediaContainer", {}).get("Directory", [])
        tv_keys = [d["key"] for d in dirs if d.get("type") == "show"]

        for sec_key in tv_keys:
            all_r = await client.get(
                f"{url}/library/sections/{sec_key}/all",
                params={"includeGuids": 1},
                headers=headers,
            )
            all_r.raise_for_status()
            metadata_list = all_r.json().get("MediaContainer", {}).get("Metadata", [])

            for m in metadata_list:
                rating_key = str(m.get("ratingKey", ""))
                guids = _parse_guids(m.get("Guid", []))

                # Fetch seasons (children) to know exact local seasons in Plex
                seasons = []
                try:
                    ch_r = await client.get(f"{url}/library/metadata/{rating_key}/children", headers=headers)
                    if ch_r.status_code == 200:
                        for ch in ch_r.json().get("MediaContainer", {}).get("Metadata", []):
                            idx = ch.get("index")
                            if isinstance(idx, int) and idx > 0:
                                seasons.append(idx)
                except Exception:
                    pass

                # If Guid wasn't included in /all, try single metadata fetch
                if not guids and rating_key:
                    try:
                        meta_r = await client.get(
                            f"{url}/library/metadata/{rating_key}",
                            params={"includeGuids": 1},
                            headers=headers,
                        )
                        if meta_r.status_code == 200:
                            ml = meta_r.json().get("MediaContainer", {}).get("Metadata", [])
                            if ml:
                                guids = _parse_guids(ml[0].get("Guid", []))
                    except Exception:
                        pass

                sorted_seasons = sorted(set(seasons))
                title = (m.get("title") or "").strip()
                orig_title = (m.get("originalTitle") or "").strip()

                # Try to derive a clean English title if originalTitle exists
                en_title = orig_title if re.search(r"[A-Za-z]", orig_title) else title
                cn_title = title if re.search(r"[\u4e00-\u9fff]", title) else ""

                tmdb_id = 0
                if guids.get("tmdb") and guids["tmdb"].isdigit():
                    tmdb_id = int(guids["tmdb"])

                shows.append({
                    "series_key": f"plex:{rating_key}",
                    "source": "plex",
                    "plex_rating_key": rating_key,
                    "title": en_title or title,
                    "original_title": orig_title or title,
                    "cn_title": cn_title,
                    "tmdb_id": tmdb_id,
                    "imdb_id": guids.get("imdb", ""),
                    "tvdb_id": guids.get("tvdb", ""),
                    "local_seasons": sorted_seasons,
                    "local_max_season": sorted_seasons[-1] if sorted_seasons else 0,
                    "plex_viewed_count": int(m.get("viewedLeafCount", 0) or 0),
                    "plex_leaf_count": int(m.get("leafCount", 0) or 0),
                    "year": m.get("year") or "",
                })

    return shows
