import base64
import re
from pathlib import Path
from typing import Dict, List, Tuple
from urllib.parse import parse_qs, unquote, urljoin, urlparse

import httpx
from bs4 import BeautifulSoup
from fastapi import HTTPException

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


def scan_local_library_folders(base_save_path: str) -> List[dict]:
    """Read-only scan of /downloads/电视剧/<show>/<S0x> folders."""
    base_dir = Path(base_save_path.rstrip("/"))
    if not base_dir.exists() or not base_dir.is_dir():
        return []
    shows = []
    try:
        for child in sorted(base_dir.iterdir(), key=lambda p: p.name.lower()):
            if not child.is_dir() or child.name.startswith(".") or child.name.startswith("@"):
                continue
            seasons = set()
            for sub in child.iterdir():
                if sub.is_dir():
                    m = re.match(r"^(?:S|Season\s*)(\d{1,2})$", sub.name.strip(), re.IGNORECASE)
                    if m:
                        seasons.add(int(m.group(1)))
                elif sub.is_file() and sub.suffix.lower() in VIDEO_EXTS:
                    sc = extract_season_code(sub.name)
                    if sc:
                        seasons.add(int(sc[1:]))
            sorted_seasons = sorted(seasons)
            shows.append({
                "folder_name": child.name,
                "local_seasons": sorted_seasons,
                "local_max_season": sorted_seasons[-1] if sorted_seasons else 0,
            })
    except Exception:
        pass
    return shows


async def search_meijutt(keyword: str, domain: str = "https://www.meijutt.org") -> List[dict]:
    kw = keyword.strip()
    if not kw:
        return []
    base = domain.rstrip("/")
    search_url = f"{base}/vod-search.html"
    headers = {
        **BROWSER_HEADERS,
        "Sec-Fetch-Site": "same-origin",
        "Content-Type": "application/x-www-form-urlencoded",
    }
    try:
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=True, verify=False) as client:
            resp = await client.post(search_url, data={"wd": kw}, headers=headers)
            resp.raise_for_status()
            if not resp.charset_encoding:
                resp.encoding = "utf-8"
            html = resp.text
    except httpx.HTTPError as e:
        raise HTTPException(status_code=502, detail=f"搜索美剧天堂失败：{e}")

    soup = BeautifulSoup(html, "html.parser")
    results = []
    seen = set()
    for li in soup.select("ul.z-list > li"):
        pic_a = li.select_one("a.z-list_pic")
        title_a = li.select_one("h3.z-list_title a") or pic_a
        if not title_a:
            continue
        href = (title_a.get("href") or "").strip()
        if not href or href in seen:
            continue
        seen.add(href)
        full_url = urljoin(base + "/", href)
        title = (title_a.get("title") or title_a.get_text(" ", strip=True)).strip()
        poster = ""
        status_text = ""
        genre = ""
        if pic_a:
            poster = (pic_a.get("data-original") or pic_a.get("data-src") or "").strip()
            st_el = pic_a.select_one("span.z-status")
            if st_el:
                status_text = st_el.get_text(" ", strip=True)
            tp_el = pic_a.select_one("span.z-type")
            if tp_el:
                genre = tp_el.get_text(" ", strip=True)
        date_el = li.select_one("h3.z-list_title p")
        updated = date_el.get_text(" ", strip=True) if date_el else ""
        results.append({
            "title": title,
            "url": full_url,
            "poster": poster,
            "status": status_text,
            "genre": genre,
            "updated": updated,
        })
    return results


async def fetch_and_parse_page(url: str) -> dict:
    clean_url = url.strip()
    if not clean_url.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="请输入完整的 http/https 网址")
    try:
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=True, verify=False) as client:
            resp = await client.get(clean_url, headers=BROWSER_HEADERS)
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

        ih = extract_infohash(magnet)
        qb_info = qb_map.get(ih) if ih else None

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
