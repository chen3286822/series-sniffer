import asyncio
import json
from typing import Dict, List

import httpx
from fastapi import HTTPException

TRACKER_SOURCES = [
    "https://cf.trackerslist.com/all.txt",
    "https://raw.githubusercontent.com/ngosang/trackerslist/master/trackers_all.txt",
    "https://cdn.jsdelivr.net/gh/XIU2/TrackersListCollection/all.txt",
    "https://cf.trackerslist.com/best.txt",
]


async def qb_login(client: httpx.AsyncClient, cfg: dict) -> None:
    if not cfg.get("qb_url"):
        raise HTTPException(status_code=400, detail="请先配置 qBittorrent 地址")
    qb_headers = {
        "Referer": f"{cfg['qb_url']}/",
        "Origin": cfg["qb_url"],
    }
    client.headers.update(qb_headers)
    resp = await client.post(
        f"{cfg['qb_url']}/api/v2/auth/login",
        data={"username": cfg["qb_user"], "password": cfg["qb_pass"]},
    )
    ok = (resp.status_code == 204) or (resp.status_code == 200 and resp.text.strip() == "Ok.")
    if not ok:
        raise HTTPException(
            status_code=401,
            detail=f"qBittorrent 登录失败（状态 {resp.status_code}：{resp.text.strip()}），请检查用户名/密码",
        )


async def fetch_qb_torrents_map(cfg: dict) -> Dict[str, dict]:
    if not cfg.get("qb_url"):
        return {}
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            await qb_login(client, cfg)
            resp = await client.get(f"{cfg['qb_url']}/api/v2/torrents/info")
            if resp.status_code != 200:
                return {}
            result = {}
            for t in resp.json():
                h = (t.get("hash") or "").lower()
                if h:
                    result[h] = {
                        "state": t.get("state", ""),
                        "progress": float(t.get("progress", 0.0)),
                        "name": t.get("name", ""),
                    }
            return result
    except Exception:
        return {}


async def test_qb_connection(cfg: dict) -> dict:
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            await qb_login(client, cfg)
            ver = await client.get(f"{cfg['qb_url']}/api/v2/app/version")
            return {"ok": True, "version": ver.text.strip()}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"无法连接 qBittorrent：{type(e).__name__}: {e}")


async def add_magnets_to_qb(cfg: dict, buckets: Dict[str, list]) -> None:
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            await qb_login(client, cfg)
            for target_path, magnets in buckets.items():
                resp = await client.post(
                    f"{cfg['qb_url']}/api/v2/torrents/add",
                    data={
                        "urls": "\n".join(magnets),
                        "savepath": target_path,
                        "category": "电视剧",
                    },
                )
                body_text = resp.text.strip()
                add_ok = resp.status_code == 200 and body_text == "Ok."
                if resp.status_code == 200 and not add_ok:
                    try:
                        j = resp.json()
                        add_ok = j.get("failure_count", 1) == 0 and (
                            j.get("success_count", 0) > 0 or j.get("pending_count", 0) > 0
                        )
                    except Exception:
                        pass
                if not add_ok:
                    raise HTTPException(status_code=500, detail=f"推送下载失败：{resp.text}")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"推送到 qBittorrent 出错：{e}")


async def _fetch_one_tracker_list(client: httpx.AsyncClient, url: str) -> List[str]:
    try:
        r = await client.get(url)
        if r.status_code == 200 and "://" in r.text:
            return [
                line.strip()
                for line in r.text.splitlines()
                if line.strip() and "://" in line and not line.strip().startswith("#")
            ]
    except Exception:
        pass
    return []


async def sync_public_trackers(cfg: dict) -> dict:
    """Fetch & merge full public tracker lists, update qBittorrent preferences (with DHT/PEX/LSD),
    inject trackers into all currently incomplete torrents, and force reannounce."""
    async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
        lists = await asyncio.gather(*[_fetch_one_tracker_list(client, src) for src in TRACKER_SOURCES])

    seen = set()
    trackers: List[str] = []
    for arr in lists:
        for t in arr:
            if t not in seen:
                seen.add(t)
                trackers.append(t)

    if not trackers:
        raise HTTPException(status_code=502, detail="拉取全量公共 Tracker 列表失败，请检查 NAS 网络")

    tracker_blob = "\n".join(trackers)
    prefs = {
        "add_trackers_enabled": True,
        "add_trackers": tracker_blob,
        "add_trackers_from_url_enabled": True,
        "add_trackers_from_url": "https://cf.trackerslist.com/all.txt",
        "dht": True,
        "pex": True,
        "lsd": True,
    }

    injected_torrents = 0
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            await qb_login(client, cfg)
            resp = await client.post(
                f"{cfg['qb_url']}/api/v2/app/setPreferences",
                data={"json": json.dumps(prefs)},
            )
            if resp.status_code != 200:
                raise HTTPException(status_code=500, detail=f"写入 Tracker 失败：{resp.text}")

            # Also inject all trackers into every currently incomplete torrent & force reannounce
            info_r = await client.get(f"{cfg['qb_url']}/api/v2/torrents/info")
            if info_r.status_code == 200:
                incomplete_hashes = [
                    t["hash"]
                    for t in info_r.json()
                    if t.get("hash") and float(t.get("progress", 0.0)) < 1.0
                ]
                for h in incomplete_hashes:
                    try:
                        ar = await client.post(
                            f"{cfg['qb_url']}/api/v2/torrents/addTrackers",
                            data={"hash": h, "urls": tracker_blob},
                        )
                        if ar.status_code == 200:
                            injected_torrents += 1
                    except Exception:
                        pass
                if incomplete_hashes:
                    try:
                        await client.post(
                            f"{cfg['qb_url']}/api/v2/torrents/reannounce",
                            data={"hashes": "|".join(incomplete_hashes)},
                        )
                    except Exception:
                        pass

            return {
                "ok": True,
                "count": len(trackers),
                "injected_torrents": injected_torrents,
            }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"更新 qBittorrent Tracker 出错：{e}")
