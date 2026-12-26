import asyncio
from collections import defaultdict
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Dict, List, Optional

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from config import load_config, save_config
from db import (
    add_to_watchlist,
    delete_tracked_series,
    dismiss_discover_item,
    get_dismissed_ids,
    get_tracked_by_key,
    init_db,
    list_tracked_series,
    list_watchlist,
    mark_notified,
    remove_from_watchlist,
    set_series_muted,
    upsert_tracked_series,
    was_notified,
)
from notifier import send_notifications
from plex_client import fetch_plex_shows, test_plex_connection
from qb_client import (
    add_magnets_to_qb,
    fetch_qb_torrents_map,
    sync_public_trackers,
    test_qb_connection,
)
from sniffer import (
    evaluate_items_status,
    fetch_and_parse_page,
    sanitize_folder_name,
    scan_local_library_folders,
    search_all_sites,
)
from tmdb_client import (
    discover_new_series,
    find_tmdb_id_by_external,
    get_tmdb_tv_details,
    search_tmdb_tv,
    test_tmdb_connection,
)

STATIC_DIR = Path(__file__).parent / "static"


async def run_library_sync_and_check(send_push: bool = False) -> dict:
    """Sync shows from Plex (primary) + local read-only /downloads/电视剧 (fallback),
    enrich with TMDB details, detect new seasons, and optionally notify."""
    cfg = load_config()
    tmdb_key = (cfg.get("tmdb_api_key") or "").strip()
    plex_shows = []
    plex_error = ""

    if cfg.get("plex_url") and cfg.get("plex_token"):
        try:
            plex_shows = await fetch_plex_shows(cfg)
        except Exception as e:
            plex_error = str(e)

    local_folders = scan_local_library_folders(cfg.get("save_path") or "/downloads/电视剧")

    # Merge Plex shows & local folders (avoid duplicates by normalized title)
    merged_list: List[dict] = []
    seen_titles = set()
    local_by_lower = {f["folder_name"].lower(): f for f in local_folders}

    for ps in plex_shows:
        t_low = (ps["title"] or "").lower()
        o_low = (ps["original_title"] or "").lower()
        c_low = (ps["cn_title"] or "").lower()
        # Supplement local folder season count if disk has newer season than Plex
        matched_local = local_by_lower.get(t_low) or local_by_lower.get(o_low) or local_by_lower.get(c_low)
        if matched_local:
            ps["folder_name"] = matched_local["folder_name"]
            combined_seasons = sorted(set(ps["local_seasons"]) | set(matched_local["local_seasons"]))
            ps["local_seasons"] = combined_seasons
            ps["local_max_season"] = combined_seasons[-1] if combined_seasons else ps["local_max_season"]
            seen_titles.add(matched_local["folder_name"].lower())
        seen_titles.update({x for x in (t_low, o_low, c_low) if x})
        merged_list.append(ps)

    for lf in local_folders:
        if lf["folder_name"].lower() in seen_titles:
            continue
        merged_list.append({
            "series_key": f"disk:{lf['folder_name'].lower()}",
            "source": "disk",
            "title": lf["folder_name"],
            "original_title": lf["folder_name"],
            "cn_title": "",
            "folder_name": lf["folder_name"],
            "plex_rating_key": "",
            "tmdb_id": 0,
            "imdb_id": "",
            "tvdb_id": "",
            "local_seasons": lf["local_seasons"],
            "local_max_season": lf["local_max_season"],
            "plex_viewed_count": 0,
            "plex_leaf_count": 0,
        })

    new_season_alerts: List[dict] = []
    tmdb_matched = 0

    async with httpx.AsyncClient(timeout=15.0) as client:
        for item in merged_list:
            existing = get_tracked_by_key(item["series_key"])
            # Preserve manually bound tmdb_id if set
            tmdb_id = (
                int(existing["tmdb_id"])
                if (existing and existing.get("manual_tmdb") and existing.get("tmdb_id"))
                else int(item.get("tmdb_id") or (existing.get("tmdb_id") if existing else 0) or 0)
            )

            if tmdb_key:
                if not tmdb_id and item.get("imdb_id"):
                    tmdb_id = await find_tmdb_id_by_external(client, tmdb_key, item["imdb_id"], "imdb_id")
                if not tmdb_id and item.get("tvdb_id"):
                    tmdb_id = await find_tmdb_id_by_external(client, tmdb_key, item["tvdb_id"], "tvdb_id")
                if not tmdb_id:
                    # Fallback title search on TMDB
                    try:
                        candidates = await search_tmdb_tv(tmdb_key, item["title"], limit=1)
                        if candidates:
                            tmdb_id = candidates[0]["tmdb_id"]
                    except Exception:
                        pass

                if tmdb_id:
                    try:
                        det = await get_tmdb_tv_details(client, tmdb_key, tmdb_id)
                        item["tmdb_id"] = tmdb_id
                        item["cn_title"] = det["cn_title"] or item.get("cn_title", "")
                        item["original_title"] = det["original_title"] or item.get("original_title", "")
                        item["status"] = det["status"]
                        item["tmdb_latest_season"] = det["tmdb_latest_season"]
                        item["next_air_date"] = det["next_air_date"]
                        item["last_air_date"] = det["last_air_date"]
                        item["genres"] = det["genres"]
                        item["networks"] = det["networks"]
                        item["vote_average"] = det["vote_average"]
                        item["poster_url"] = det["poster_url"]
                        item["overview"] = det["overview"]
                        tmdb_matched += 1
                    except Exception:
                        pass

            local_max = int(item.get("local_max_season") or 0)
            tmdb_latest = int(item.get("tmdb_latest_season") or 0)
            has_new = tmdb_latest > local_max and local_max > 0
            item["has_new_season"] = has_new
            upsert_tracked_series(item)

            is_muted = bool(existing and existing.get("muted"))
            if has_new and not is_muted and item.get("tmdb_id"):
                dedup_key = f"new_season:{item['tmdb_id']}:S{tmdb_latest}"
                if send_push and not was_notified(dedup_key):
                    display = item.get("cn_title") or item["title"]
                    new_season_alerts.append({
                        "dedup_key": dedup_key,
                        "text": f"- 《{display}》({item['title']}) 已出到第 {tmdb_latest} 季（本地到 S{local_max:02d}）",
                    })

    push_results = []
    if send_push and new_season_alerts:
        body = "\n".join(a["text"] for a in new_season_alerts)
        push_results = await send_notifications(
            cfg,
            title=f"追剧提醒：发现 {len(new_season_alerts)} 部老剧出了新一季！",
            content=body,
        )
        if any(r.get("ok") for r in push_results):
            for a in new_season_alerts:
                mark_notified(a["dedup_key"], a["text"])

    return {
        "ok": True,
        "total": len(merged_list),
        "plex_count": len(plex_shows),
        "disk_count": len(local_folders),
        "tmdb_matched": tmdb_matched,
        "new_season_count": sum(1 for x in merged_list if x.get("has_new_season")),
        "plex_error": plex_error,
        "push_results": push_results,
    }


async def _background_scheduler() -> None:
    await asyncio.sleep(30)
    while True:
        cfg = load_config()
        hours = int(cfg.get("auto_check_hours", 12) or 0)
        if hours > 0 and cfg.get("tmdb_api_key"):
            try:
                await run_library_sync_and_check(send_push=True)
            except Exception:
                pass
            await asyncio.sleep(max(1, hours) * 3600)
        else:
            await asyncio.sleep(1800)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    task = asyncio.create_task(_background_scheduler())
    try:
        yield
    finally:
        task.cancel()


app = FastAPI(title="Series Sniffer", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


# ---------- Pydantic Models ----------

class ConfigUpdate(BaseModel):
    qb_url: Optional[str] = None
    qb_user: Optional[str] = None
    qb_pass: Optional[str] = None
    save_path: Optional[str] = None
    meijutt_domain: Optional[str] = None
    xingfan_domain: Optional[str] = None
    hao6v_domain: Optional[str] = None
    dygang_domain: Optional[str] = None
    plex_url: Optional[str] = None
    plex_token: Optional[str] = None
    tmdb_api_key: Optional[str] = None
    app_base_url: Optional[str] = None
    notify_pushplus_token: Optional[str] = None
    notify_bark_url: Optional[str] = None
    notify_webhook_url: Optional[str] = None
    auto_check_hours: Optional[int] = None


class SniffRequest(BaseModel):
    url: str


class SearchRequest(BaseModel):
    keyword: str
    site: Optional[str] = "all"


class MagnetItem(BaseModel):
    magnet: str
    season: Optional[str] = ""
    episode: Optional[str] = ""
    name: Optional[str] = ""


class CheckStatusRequest(BaseModel):
    show_name: Optional[str] = ""
    season_override: Optional[str] = ""
    items: List[MagnetItem]


class DownloadRequest(BaseModel):
    items: List[MagnetItem]
    show_name: Optional[str] = ""
    season_override: Optional[str] = ""
    skip_existing: bool = True


class BindTmdbRequest(BaseModel):
    series_key: str
    tmdb_id: int


class MuteRequest(BaseModel):
    series_key: str
    muted: bool


class DismissRequest(BaseModel):
    tmdb_id: int
    title: Optional[str] = ""


class WatchlistItemRequest(BaseModel):
    tmdb_id: int
    title: str
    cn_title: Optional[str] = ""
    poster_url: Optional[str] = ""
    first_air_date: Optional[str] = ""
    vote_average: Optional[float] = 0.0
    genres: List[str] = []
    networks: List[str] = []
    overview: Optional[str] = ""


# ---------- Static & PWA Routes ----------

@app.get("/")
async def index():
    return FileResponse(str(STATIC_DIR / "index.html"), headers={"Cache-Control": "no-cache"})


@app.get("/manifest.json")
async def manifest():
    return FileResponse(str(STATIC_DIR / "manifest.json"), media_type="application/manifest+json")


@app.get("/sw.js")
async def service_worker():
    return FileResponse(str(STATIC_DIR / "sw.js"), media_type="application/javascript")


# ---------- Config & Service Tests ----------

@app.get("/api/config")
async def get_config():
    cfg = load_config()
    return {**cfg, "has_pass": bool(cfg.get("qb_pass"))}


@app.post("/api/config")
async def update_config(body: ConfigUpdate):
    patch = {k: v for k, v in body.model_dump().items() if v is not None}
    saved = save_config(patch)
    return {"ok": True, "config": saved}


@app.post("/api/qb/test")
async def api_test_qb():
    return await test_qb_connection(load_config())


@app.post("/api/qb/sync-trackers")
async def api_sync_trackers():
    return await sync_public_trackers(load_config())


@app.post("/api/plex/test")
async def api_test_plex():
    return await test_plex_connection(load_config())


@app.post("/api/tmdb/test")
async def api_test_tmdb():
    cfg = load_config()
    return await test_tmdb_connection(cfg.get("tmdb_api_key", ""))


@app.post("/api/notify/test")
async def api_test_notify():
    cfg = load_config()
    results = await send_notifications(
        cfg,
        title="Series Sniffer 测试通知",
        content="恭喜！你的 NAS 追剧推送通道已配置成功，有新季或高分新美剧时会第一时间提醒你。",
    )
    if not results:
        raise HTTPException(status_code=400, detail="请至少填写一种推送通道（PushPlus / Bark / Webhook）并保存")
    return {"ok": any(r["ok"] for r in results), "results": results}


# ---------- Sniffer & Search & Download ----------

@app.post("/api/search")
async def api_search_site(body: SearchRequest):
    cfg = load_config()
    data = await search_all_sites(body.keyword, cfg, site_filter=body.site or "all")
    return {"ok": True, **data}


@app.post("/api/sniff")
async def api_sniff(body: SniffRequest):
    result = await fetch_and_parse_page(body.url)
    cfg = load_config()
    qb_map = await fetch_qb_torrents_map(cfg)
    for group in result["groups"]:
        st_list = evaluate_items_status(
            group["items"], cfg, result["show_title"], result["season"], qb_map
        )
        for item, st in zip(group["items"], st_list):
            item.update(st)
    return result


@app.post("/api/check-status")
async def api_check_status(body: CheckStatusRequest):
    cfg = load_config()
    qb_map = await fetch_qb_torrents_map(cfg)
    raw_items = [it.model_dump() for it in body.items]
    statuses = evaluate_items_status(
        raw_items, cfg, body.show_name or "", body.season_override or "", qb_map
    )
    return {"ok": True, "statuses": statuses}


@app.post("/api/qb/add")
async def api_add_to_qb(body: DownloadRequest):
    if not body.items:
        raise HTTPException(status_code=400, detail="请至少选择一条磁力链接")
    cfg = load_config()
    base_path = (cfg.get("save_path") or "/downloads/电视剧").rstrip("/")
    folder = sanitize_folder_name(body.show_name or "")
    override = sanitize_folder_name(body.season_override or "")

    skipped = 0
    to_add = body.items
    if body.skip_existing:
        qb_map = await fetch_qb_torrents_map(cfg)
        raw_items = [it.model_dump() for it in body.items]
        statuses = evaluate_items_status(raw_items, cfg, folder, override, qb_map)
        filtered = []
        for it, st in zip(body.items, statuses):
            if st["exists"]:
                skipped += 1
            else:
                filtered.append(it)
        to_add = filtered

    if not to_add:
        return {
            "ok": True,
            "count": 0,
            "skipped": skipped,
            "savepaths": [],
            "message": f"选中的 {skipped} 集均已存在或正在下载，已自动跳过",
        }

    buckets: Dict[str, List[str]] = defaultdict(list)
    for item in to_add:
        season_dir = override or sanitize_folder_name(item.season or "")
        parts = [p for p in [base_path, folder, season_dir] if p]
        buckets["/".join(parts)].append(item.magnet)

    await add_magnets_to_qb(cfg, buckets)
    return {
        "ok": True,
        "count": len(to_add),
        "skipped": skipped,
        "savepaths": list(buckets.keys()),
    }


# ---------- Library Tracking (Plex + Disk + TMDB) ----------

@app.get("/api/library")
async def api_get_library():
    return {"ok": True, "items": list_tracked_series()}


@app.get("/api/library/detail")
async def api_library_detail(series_key: str):
    item = get_tracked_by_key(series_key)
    if not item:
        raise HTTPException(status_code=404, detail="未找到该剧集")
    cfg = load_config()

    # 1. Read-only scan local episodes grouped by season (S01 -> [filenames])
    from sniffer import find_existing_show_dir, scan_disk_directory, extract_season_code
    base_dir = Path((cfg.get("save_path") or "/downloads/电视剧").rstrip("/"))
    local_episodes: Dict[str, List[str]] = defaultdict(list)
    candidate_names = [
        item.get("folder_name") or "",
        item.get("title") or "",
        item.get("original_title") or "",
        item.get("cn_title") or "",
    ]
    found_dir = None
    for cand in candidate_names:
        if not cand:
            continue
        d = find_existing_show_dir(base_dir, cand)
        if d.exists() and d.is_dir():
            found_dir = d
            break

    if found_dir:
        ep_map, name_map = scan_disk_directory(found_dir)
        for fname in sorted(name_map.values()):
            sc = extract_season_code(fname) or "其他"
            local_episodes[sc].append(fname)

    # 2. Fetch TMDB season list if tmdb_id + api_key exist
    tmdb_seasons = []
    tmdb_key = (cfg.get("tmdb_api_key") or "").strip()
    if tmdb_key and item.get("tmdb_id"):
        try:
            from tmdb_client import _tmdb_get, TMDB_IMG_BASE
            async with httpx.AsyncClient(timeout=12.0) as client:
                data = await _tmdb_get(client, tmdb_key, f"/tv/{item['tmdb_id']}", {"language": "zh-CN"})
                item["overview"] = data.get("overview") or item.get("overview", "")
                item["genres"] = [g["name"] for g in data.get("genres", []) if g.get("name")] or item.get("genres", [])
                item["networks"] = [n["name"] for n in data.get("networks", []) if n.get("name")] or item.get("networks", [])
                item["vote_average"] = round(float(data.get("vote_average") or item.get("vote_average") or 0.0), 1)
                for s in data.get("seasons", []):
                    snum = s.get("season_number")
                    if not isinstance(snum, int) or snum <= 0:
                        continue
                    scode = f"S{snum:02d}"
                    has_local = (snum in (item.get("local_seasons") or [])) or (scode in local_episodes)
                    tmdb_seasons.append({
                        "season_number": snum,
                        "code": scode,
                        "name": s.get("name") or f"第 {snum} 季",
                        "air_date": s.get("air_date") or "",
                        "episode_count": int(s.get("episode_count") or 0),
                        "overview": (s.get("overview") or "")[:160],
                        "poster_url": f"{TMDB_IMG_BASE}{s['poster_path']}" if s.get("poster_path") else "",
                        "has_local": has_local,
                        "is_new": (not has_local) and (snum > int(item.get("local_max_season") or 0)),
                        "local_files": local_episodes.get(scode, []),
                    })
        except Exception:
            pass

    return {
        "ok": True,
        "item": item,
        "local_dir": str(found_dir) if found_dir else "",
        "local_episodes": dict(local_episodes),
        "tmdb_seasons": tmdb_seasons,
    }


@app.post("/api/library/sync")
async def api_sync_library(notify: bool = False):
    return await run_library_sync_and_check(send_push=notify)


@app.post("/api/library/tmdb-search")
async def api_tmdb_search(body: SearchRequest):
    cfg = load_config()
    items = await search_tmdb_tv(cfg.get("tmdb_api_key", ""), body.keyword)
    return {"ok": True, "items": items}


@app.post("/api/library/bind-tmdb")
async def api_bind_tmdb(body: BindTmdbRequest):
    item = get_tracked_by_key(body.series_key)
    if not item:
        raise HTTPException(status_code=404, detail="未找到该剧集记录")
    cfg = load_config()
    tmdb_key = cfg.get("tmdb_api_key", "")
    async with httpx.AsyncClient(timeout=15.0) as client:
        det = await get_tmdb_tv_details(client, tmdb_key, body.tmdb_id)
    item.update(det)
    item["manual_tmdb"] = 1
    item["force_tmdb"] = True
    local_max = int(item.get("local_max_season") or 0)
    item["has_new_season"] = det["tmdb_latest_season"] > local_max and local_max > 0
    upsert_tracked_series(item)
    return {"ok": True, "item": get_tracked_by_key(body.series_key)}


@app.post("/api/library/mute")
async def api_mute_series(body: MuteRequest):
    set_series_muted(body.series_key, body.muted)
    return {"ok": True}


@app.delete("/api/library/{series_key:path}")
async def api_delete_series(series_key: str):
    delete_tracked_series(series_key)
    return {"ok": True}


# ---------- New Series Radar (Discover + Watchlist) ----------

@app.get("/api/discover")
async def api_discover():
    cfg = load_config()
    tmdb_key = (cfg.get("tmdb_api_key") or "").strip()
    if not tmdb_key:
        raise HTTPException(status_code=400, detail="请先在「设置」中填写 TMDB API Key 以开启新剧推荐雷达")
    tracked = list_tracked_series()
    dismissed = get_dismissed_ids()
    wl = list_watchlist()
    wl_ids = {int(w["tmdb_id"]) for w in wl}
    data = await discover_new_series(tmdb_key, tracked, dismissed, wl_ids)
    return {"ok": True, **data, "watchlist": wl}


@app.post("/api/discover/dismiss")
async def api_dismiss(body: DismissRequest):
    dismiss_discover_item(body.tmdb_id, body.title or "")
    return {"ok": True}


@app.get("/api/watchlist")
async def api_get_watchlist():
    return {"ok": True, "items": list_watchlist()}


@app.post("/api/watchlist")
async def api_add_watchlist(body: WatchlistItemRequest):
    add_to_watchlist(body.model_dump())
    return {"ok": True}


@app.delete("/api/watchlist/{tmdb_id}")
async def api_remove_watchlist(tmdb_id: int):
    remove_from_watchlist(tmdb_id)
    return {"ok": True}
