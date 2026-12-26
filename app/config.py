import json
import os
from pathlib import Path

DATA_DIR = Path(os.getenv("DATA_DIR", "/data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)
CONFIG_FILE = DATA_DIR / "config.json"

DEFAULT_CONFIG = {
    # qBittorrent
    "qb_url": os.getenv("DEFAULT_QB_URL", "http://127.0.0.1:8085"),
    "qb_user": "admin",
    "qb_pass": "",
    "save_path": os.getenv("DEFAULT_SAVE_PATH", "/downloads/电视剧"),
    # Sniffer sources
    "meijutt_domain": "https://www.meijutt.org",
    "xingfan_domain": "https://www.xingfan.cc",
    "hao6v_domain": "https://www.hao6v.org",
    "dygang_domain": "https://www.dygang.net",
    # Plex
    "plex_url": "http://127.0.0.1:32400",
    "plex_token": "",
    # TMDB (supports v3 API key or v4 Bearer Read Access Token)
    "tmdb_api_key": "",
    # Notifications
    "app_base_url": "http://tv.nas",
    "notify_pushplus_token": "",
    "notify_bark_url": "",
    "notify_webhook_url": "",
    # Auto check interval (hours, 0 = disabled)
    "auto_check_hours": 12,
}


def load_config() -> dict:
    if CONFIG_FILE.exists():
        try:
            saved = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            return {**DEFAULT_CONFIG, **saved}
        except Exception:
            pass
    return dict(DEFAULT_CONFIG)


def save_config(cfg: dict) -> dict:
    current = load_config()
    merged = {**current, **cfg}
    for k in ("qb_url", "plex_url", "meijutt_domain", "xingfan_domain", "hao6v_domain", "dygang_domain", "app_base_url", "notify_bark_url"):
        if isinstance(merged.get(k), str):
            merged[k] = merged[k].strip().rstrip("/")
    try:
        merged["auto_check_hours"] = max(0, int(merged.get("auto_check_hours", 12)))
    except Exception:
        merged["auto_check_hours"] = 12
    CONFIG_FILE.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
    return merged
