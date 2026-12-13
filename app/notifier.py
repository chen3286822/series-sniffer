from typing import List
from urllib.parse import quote

import httpx


async def send_notifications(cfg: dict, title: str, content: str, jump_url: str = "") -> List[dict]:
    """Send notification to all configured channels:
    1. PushPlus (个人微信服务号推送，无需企业微信管理员权限)
    2. Bark (iPhone 原生推送，支持点击直达 http://tv.nas)
    3. Webhook (企业微信自建群机器人 / 通用 Webhook)
    """
    results: List[dict] = []
    target_url = (jump_url or cfg.get("app_base_url") or "http://tv.nas").strip()

    async with httpx.AsyncClient(timeout=12.0) as client:
        # 1. PushPlus (个人微信)
        pp_token = (cfg.get("notify_pushplus_token") or "").strip()
        if pp_token:
            try:
                md_body = f"{content}\n\n[点此打开 Series Sniffer]({target_url})"
                r = await client.post(
                    "https://www.pushplus.plus/send",
                    json={
                        "token": pp_token,
                        "title": title,
                        "content": md_body,
                        "template": "markdown",
                    },
                )
                j = r.json()
                ok = r.status_code == 200 and j.get("code") == 200
                results.append({"channel": "PushPlus (微信)", "ok": ok, "detail": j.get("msg", str(r.status_code))})
            except Exception as e:
                results.append({"channel": "PushPlus (微信)", "ok": False, "detail": str(e)})

        # 2. Bark (iPhone 原生推送)
        bark_url = (cfg.get("notify_bark_url") or "").strip().rstrip("/")
        if bark_url:
            try:
                payload = {
                    "title": title,
                    "body": content,
                    "url": target_url,
                    "group": "SeriesSniffer",
                }
                r = await client.post(bark_url, json=payload)
                ok = r.status_code == 200
                results.append({"channel": "Bark (iPhone)", "ok": ok, "detail": r.text[:120]})
            except Exception as e:
                results.append({"channel": "Bark (iPhone)", "ok": False, "detail": str(e)})

        # 3. Webhook (企业微信群机器人 / 通用 JSON)
        webhook_url = (cfg.get("notify_webhook_url") or "").strip()
        if webhook_url:
            try:
                if "qyapi.weixin.qq.com" in webhook_url:
                    payload = {
                        "msgtype": "markdown",
                        "markdown": {"content": f"### {title}\n{content}\n> [打开 Series Sniffer]({target_url})"},
                    }
                elif "open.feishu.cn" in webhook_url:
                    payload = {
                        "msg_type": "text",
                        "content": {"text": f"{title}\n{content}\n打开：{target_url}"},
                    }
                else:
                    payload = {"title": title, "content": content, "url": target_url}
                r = await client.post(webhook_url, json=payload)
                ok = 200 <= r.status_code < 300
                results.append({"channel": "Webhook", "ok": ok, "detail": r.text[:120]})
            except Exception as e:
                results.append({"channel": "Webhook", "ok": False, "detail": str(e)})

    return results
