import json
import os
import re
from collections import defaultdict
from pathlib import Path
from typing import List, Optional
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

app = FastAPI(title="Meiju Sniffer")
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


class DownloadRequest(BaseModel):
    items: List[MagnetItem]
    show_name: Optional[str] = ""
    season_override: Optional[str] = ""


def sanitize_folder_name(name: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|]+', "", name).strip()
    return cleaned[:80]


def extract_english_show_name(filename: str) -> str:
    # Match English dot-separated words immediately preceding S0xE0y
    m = re.search(r"([A-Za-z0-9][A-Za-z0-9.\-_']+)\.S\d{1,2}E\d{1,3}", filename)
    if not m:
        return ""
    raw = m.group(1)
    # If there's a Chinese prefix before the English title, keep only trailing English tokens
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


def extract_season_code(text: str) -> str:
    m = re.search(r"S(\d{1,2})E\d{1,3}", text, re.IGNORECASE)
    if m:
        return f"S{int(m.group(1)):02d}"
    m2 = re.search(r"\bS(\d{1,2})\b", text, re.IGNORECASE)
    if m2:
        return f"S{int(m2.group(1)):02d}"
    return ""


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

            ep_match = re.search(r"S\d{1,2}E\d{1,3}", name, re.IGNORECASE)
            season = extract_season_code(name)
            if season:
                detected_seasons.add(season)
            if not detected_en_title:
                detected_en_title = extract_english_show_name(name)

            items.append({
                "name": name or parse_magnet_name(magnet),
                "magnet": magnet,
                "episode": ep_match.group(0).upper() if ep_match else "",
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
            ep_match = re.search(r"S\d{1,2}E\d{1,3}", name, re.IGNORECASE)
            season = extract_season_code(name)
            if season:
                detected_seasons.add(season)
            if not detected_en_title:
                detected_en_title = extract_english_show_name(name)
            fallback_items.append({
                "name": name,
                "magnet": clean_m,
                "episode": ep_match.group(0).upper() if ep_match else "",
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
    return result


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

    # Group magnets by target directory: /downloads/电视剧/<英文剧名>/<S0x>
    buckets = defaultdict(list)
    for item in body.items:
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
                "count": len(body.items),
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
