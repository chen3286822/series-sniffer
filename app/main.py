import base64
import json
import os
import re
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import parse_qs, unquote, urlparse

import httpx
from bs4 import BeautifulSoup
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

DATA_DIR = Path(os.getenv("DATA_DIR", "/data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)
CONFIG_FILE = DATA_DIR / "config.json"

DEFAULT_CONFIG = {
    "qb_url": os.getenv("DEFAULT_QB_URL", "http://127.0.0.1:8085"),
    "qb_user": "admin",
    "qb_pass": "",
    "save_path": os.getenv("DEFAULT_SAVE_PATH", "/downloads/电视剧"),
}

VIDEO_EXTS = {".mkv", ".mp4", ".avi", ".ts", ".mov", ".wmv", ".m4v", ".rmvb", ".flv"}

BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Upgrade-Insecure-Requests": "1",
}

TRACKER_SOURCES = [
    "https://cf.trackerslist.com/best.txt",
    "https://raw.githubusercontent.com/ngosang/trackerslist/master/trackers_best.txt",
]

app = FastAPI(title="Series Sniffer")
STATIC_DIR = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def load_config() -> dict:
    if CONFIG_FILE.exists():
        try:
            saved = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            return {**DEFAULT_CONFIG, **saved}
        except Exception:
            pass
    return dict(DEFAULT_CONFIG)


def save_config(cfg: dict) -> dict:
    merged = {**DEFAULT_CONFIG, **cfg}
    merged["qb_url"] = merged["qb_url"].rstrip("/")
    CONFIG_FILE.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
    return merged


class SniffRequest(BaseModel):
    url: str


class ConfigModel(BaseModel):
    qb_url: str
    qb_user: str
    qb_pass: str
    save_path: str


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


def sanitize_folder_name(name: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|]+', "", name).strip()
    return cleaned[:80]


def normalize_episode_code(text: str) -> str:
    m = re.search(r"S(\d{1,2})E(\d{1,3})", text, re.IGNORECASE)
    if not m:
        return ""
    return f"S{int(m.group(1)):02d}E{int(m.group(2)):02d}"


def extract_season_code(text: str) -> str:
    m = re.search(r"S(\d{1,2})E\d{1,3}", text, re.IGNORECASE)
    if m:
        return f"S{int(m.group(1)):02d}"
    m2 = re.search(r"\bS(\d{1,2})\b", text, re.IGNORECASE)
    if m2:
        return f"S{int(m2.group(1)):02d}"
    return ""


def extract_infohash(magnet: str) -> str:
    m = re.search(r"btih:([a-zA-Z0-9]+)", magnet, re.IGNORECASE)
    if not m:
        return ""
    raw = m.group(1).strip()
    if len(raw) == 40:
        return raw.lower()
    if len(raw) == 32:
        try:
            return base64.b32decode(raw.upper()).hex().lower()
        except Exception:
            return raw.lower()
    return raw.lower()


def extract_english_show_name(filename: str) -> str:
    m = re.search(r"([A-Za-z0-9][A-Za-z0-9.\-_']+)\.S\d{1,2}E\d{1,3}", filename)
    if not m:
        return ""
    raw = m.group(1)
    parts = [p for p in re.split(r"[._]+", raw) if p]
    en_parts = []
    for p in reversed(parts):
        if re.fullmatch(r"[A-Za-z0-9']+", p) and not re.fullmatch(r"S\d{1,2}E\d{1,3}", p, re.I):
            en_parts.append(p)
        else:
            break
    if not en_parts:
        return ""
    en_parts.reverse()
    return sanitize_folder_name(" ".join(en_parts).title())


def extract_show_title(soup: BeautifulSoup) -> str:
    h1 = soup.find("h1")
    raw = h1.get_text(" ", strip=True) if h1 else (soup.title.get_text(" ", strip=True) if soup.title else "")
    m = re.search(r"《([^》]+)》", raw)
    if m:
        return sanitize_folder_name(m.group(1))
    raw = re.split(r"[-_|｜]", raw)[0].strip()
    return sanitize_folder_name(raw)


def parse_magnet_name(magnet: str) -> str:
    try:
        qs = parse_qs(urlparse(magnet).query)
        if "dn" in qs and qs["dn"]:
            return unquote(qs["dn"][0])
    except Exception:
        pass
    return magnet[:60]


def scan_disk_directory(target_dir: Path) -> Tuple[Dict[str, str], Dict[str, str]]:
    """Read-only scan of existing video files in target_dir.
    Returns (episode_map: {'S03E01': filename}, filename_map: {lower_name: filename}).
    """
    ep_map: Dict[str, str] = {}
    name_map: Dict[str, str] = {}
    if not target_dir.exists() or not target_dir.is_dir():
        return ep_map, name_map
    try:
        for entry in target_dir.rglob("*"):
            if not entry.is_file():
                continue
            if entry.suffix.lower() not in VIDEO_EXTS:
                continue
            fname = entry.name
            name_map[fname.lower()] = fname
            ep = normalize_episode_code(fname)
            if ep and ep not in ep_map:
                ep_map[ep] = fname
    except Exception:
        pass
    return ep_map, name_map


def find_existing_show_dir(base_dir: Path, show_name: str) -> Path:
    """Case-insensitive lookup for an existing show folder inside base_dir."""
    exact = base_dir / show_name
    if exact.exists():
        return exact
    if base_dir.exists() and base_dir.is_dir() and show_name:
        target_lower = show_name.lower()
        try:
            for child in base_dir.iterdir():
                if child.is_dir() and child.name.lower() == target_lower:
                    return child
        except Exception:
            pass
    return exact


def parse_meijutt_page(html: str) -> dict:
    soup = BeautifulSoup(html, "html.parser")
    fallback_title = extract_show_title(soup)
    detected_en_title = ""
    detected_seasons = set()

    tab_labels = {}
    for a in soup.select('a[data-toggle="tab"], ul.nav-tabs a, .nav a[href^="#"]'):
        href = (a.get("href") or "").strip()
        if href.startswith("#") and len(href) > 1:
            tab_labels[href[1:]] = a.get_text(" ", strip=True)

    groups = []
    seen_magnets = set()

    for pane in soup.select("div.tab-pane, div.downlist"):
        pane_id = pane.get("id") or ""
        label = tab_labels.get(pane_id, pane_id or "磁力资源")
        items = []
        for box in pane.select(".copy_text[data-clipboard-text]"):
            magnet = (box.get("data-clipboard-text") or "").strip()
            if not magnet.startswith("magnet:?xt=") or magnet in seen_magnets:
                continue
            seen_magnets.add(magnet)

            link = box.select_one("a.z-down1") or box.find("a")
            if link:
                for sp in link.select("span"):
                    sp.decompose()
                name = link.get_text(" ", strip=True)
            else:
                name = parse_magnet_name(magnet)

            ep_code = normalize_episode_code(name)
            season = extract_season_code(name)
            if season:
                detected_seasons.add(season)
            if not detected_en_title:
                detected_en_title = extract_english_show_name(name)

            items.append({
                "name": name or parse_magnet_name(magnet),
                "magnet": magnet,
                "episode": ep_code,
                "season": season,
            })

        if items:
            items.sort(key=lambda x: x["episode"] or x["name"])
            groups.append({"id": pane_id or label, "label": label, "items": items})

    if not groups:
        fallback_items = []
        for m in re.findall(r'magnet:\?xt=urn:btih:[a-zA-Z0-9]+[^\s"\'<>]*', html):
            clean_m = m.replace("&amp;", "&")
            if clean_m in seen_magnets:
                continue
            seen_magnets.add(clean_m)
            name = parse_magnet_name(clean_m)
            ep_code = normalize_episode_code(name)
            season = extract_season_code(name)
            if season:
                detected_seasons.add(season)
            if not detected_en_title:
                detected_en_title = extract_english_show_name(name)
            fallback_items.append({
                "name": name,
                "magnet": clean_m,
                "episode": ep_code,
                "season": season,
            })
        if fallback_items:
            fallback_items.sort(key=lambda x: x["episode"] or x["name"])
            groups.append({"id": "all", "label": "嗅探到的磁力链接", "items": fallback_items})

    return {
        "show_title": detected_en_title or fallback_title,
        "season": sorted(detected_seasons)[0] if len(detected_seasons) == 1 else "",
        "groups": groups,
    }


async def qb_login(client: httpx.AsyncClient, cfg: dict) -> None:
    if not cfg["qb_url"]:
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
    """Fetch existing qBittorrent torrents keyed by lowercase infohash. Safe on error."""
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


def evaluate_items_status(
    items: List[dict],
    cfg: dict,
    show_name: str,
    season_override: str,
    qb_map: Dict[str, dict],
) -> List[dict]:
    base_dir = Path((cfg.get("save_path") or "/downloads/电视剧").rstrip("/"))
    folder = sanitize_folder_name(show_name or "")
    override = sanitize_folder_name(season_override or "")
    show_dir = find_existing_show_dir(base_dir, folder) if folder else base_dir

    # Cache scanned season dirs to avoid repeated disk walks
    scan_cache: Dict[str, Tuple[Dict[str, str], Dict[str, str]]] = {}

    def get_disk_maps(season_dir_name: str) -> Tuple[Dict[str, str], Dict[str, str]]:
        key = season_dir_name or "__root__"
        if key not in scan_cache:
            target = (show_dir / season_dir_name) if season_dir_name else show_dir
            scan_cache[key] = scan_disk_directory(target)
        return scan_cache[key]

    statuses = []
    for item in items:
        magnet = item.get("magnet", "")
        name = item.get("name", "") or parse_magnet_name(magnet)
        ep = normalize_episode_code(item.get("episode", "") or name)
        season_dir = override or sanitize_folder_name(item.get("season", "") or extract_season_code(name))

        # 1. Check qBittorrent by infohash
        ih = extract_infohash(magnet)
        qb_info = qb_map.get(ih) if ih else None

        # 2. Read-only check on local disk (/downloads/电视剧/<剧名>/<S0x>/)
        ep_map, name_map = get_disk_maps(season_dir)
        disk_file = ""
        if ep and ep in ep_map:
            disk_file = ep_map[ep]
        elif name and name.lower() in name_map:
            disk_file = name_map[name.lower()]

        if qb_info:
            pct = int(round(qb_info["progress"] * 100))
            if pct >= 100:
                status = "qb_done"
                status_text = "qB 已完成"
            else:
                status = "qb_downloading"
                status_text = f"下载中 {pct}%"
        elif disk_file:
            status = "exists_disk"
            status_text = "硬盘已有"
        else:
            status = "new"
            status_text = "未下载"

        statuses.append({
            "status": status,
            "status_text": status_text,
            "disk_file": disk_file,
            "exists": status != "new",
        })
    return statuses


@app.get("/")
async def index():
    return FileResponse(str(STATIC_DIR / "index.html"))


@app.get("/api/config")
async def get_config():
    cfg = load_config()
    return {**cfg, "has_pass": bool(cfg.get("qb_pass"))}


@app.post("/api/config")
async def update_config(body: ConfigModel):
    saved = save_config(body.model_dump())
    return {"ok": True, "config": saved}


@app.post("/api/sniff")
async def sniff(body: SniffRequest):
    url = body.url.strip()
    if not url.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="请输入完整的 http/https 网址")

    try:
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=True, verify=False) as client:
            resp = await client.get(url, headers=BROWSER_HEADERS)
            resp.raise_for_status()
            if not resp.charset_encoding:
                resp.encoding = "utf-8"
            html = resp.text
    except httpx.HTTPError as e:
        raise HTTPException(status_code=502, detail=f"抓取页面失败：{e}")

    result = parse_meijutt_page(html)
    if not result["groups"]:
        raise HTTPException(status_code=404, detail="页面里没有嗅探到任何 magnet 磁力链接")

    # Enrich items with dedup status (qBittorrent + read-only disk scan)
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
async def check_status(body: CheckStatusRequest):
    cfg = load_config()
    qb_map = await fetch_qb_torrents_map(cfg)
    raw_items = [it.model_dump() for it in body.items]
    statuses = evaluate_items_status(
        raw_items, cfg, body.show_name or "", body.season_override or "", qb_map
    )
    return {"ok": True, "statuses": statuses}


@app.post("/api/qb/test")
async def test_qb():
    cfg = load_config()
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            await qb_login(client, cfg)
            ver = await client.get(f"{cfg['qb_url']}/api/v2/app/version")
            return {"ok": True, "version": ver.text.strip()}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"无法连接 qBittorrent：{type(e).__name__}: {e}")


@app.post("/api/qb/add")
async def add_to_qb(body: DownloadRequest):
    if not body.items:
        raise HTTPException(status_code=400, detail="请至少选择一条磁力链接")
    cfg = load_config()
    base_path = (cfg.get("save_path") or "/downloads/电视剧").rstrip("/")
    folder = sanitize_folder_name(body.show_name or "")
    override = sanitize_folder_name(body.season_override or "")

    # Optional server-side dedup check before pushing to qBittorrent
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

    buckets = defaultdict(list)
    for item in to_add:
        season_dir = override or sanitize_folder_name(item.season or "")
        parts = [p for p in [base_path, folder, season_dir] if p]
        buckets["/".join(parts)].append(item.magnet)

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
            return {
                "ok": True,
                "count": len(to_add),
                "skipped": skipped,
                "savepaths": list(buckets.keys()),
            }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"推送到 qBittorrent 出错：{e}")


@app.post("/api/qb/sync-trackers")
async def sync_trackers():
    cfg = load_config()
    tracker_text = ""
    async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
        for src in TRACKER_SOURCES:
            try:
                r = await client.get(src)
                if r.status_code == 200 and "://" in r.text:
                    tracker_text = r.text.strip()
                    break
            except Exception:
                continue

    if not tracker_text:
        raise HTTPException(status_code=502, detail="拉取公共 Tracker 列表失败，请检查 NAS 网络")

    trackers = [line.strip() for line in tracker_text.splitlines() if line.strip()]
    prefs = {"add_trackers_enabled": True, "add_trackers": "\n".join(trackers)}

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            await qb_login(client, cfg)
            resp = await client.post(
                f"{cfg['qb_url']}/api/v2/app/setPreferences",
                data={"json": json.dumps(prefs)},
            )
            if resp.status_code != 200:
                raise HTTPException(status_code=500, detail=f"写入 Tracker 失败：{resp.text}")
            return {"ok": True, "count": len(trackers)}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"更新 qBittorrent Tracker 出错：{e}")
