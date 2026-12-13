# Series Sniffer

> 面向 NAS（群晖 / Docker）的轻量级剧集自动追踪、新剧发现雷达与磁力一键下载中心，搭配 `qBittorrent` 与 `Plex` 使用。

---

## 核心特性

- **现代流媒体海报墙（v2.1）**
  - 深色毛玻璃顶栏 + 2:3 竖版大海报墙，内置 Plex 观看进度条与 TMDB 评分展示。
  - 点击任意剧集海报弹出类似 Plex 的悬浮详情页：查看完整简介、题材分类、出品平台、全部分季状态（高亮未下载新季）以及本地硬盘各季已存视频文件列表。
- **Plex / 本地片库自动盘点与新季追踪**
  - 自动读取本机 Plex 剧集资料库（直接提取官方 TMDB / IMDb / TVDB ID、本地已存季数与已看集数），同时支持只读扫描本地剧集目录补充。
  - 后台定时连接 TMDB 核对最新已播季数，首页顶部焦点区直接标出缺失季数（如 `缺第 2 季` / `缺第 6-8 季`），支持非标准剧名手动重新匹配或忽略单剧提醒。
- **个性化新剧推荐雷达**
  - 自动分析你片库中的高频题材与常看出品平台（HBO / Apple TV+ / Prime Video / Netflix 等），定期筛选近期高分新美剧并生成匹配理由，支持「想看清单」与「不感兴趣」永久隐藏。
- **多源并发聚合搜索 + 双重智能防重**
  - 内置并发多源搜索与通用磁力详情页解析器，自动识别英文剧名、`S0xE0y` 集数与中字画质分组，并按 `/downloads/电视剧/<英文剧名>/<S0x>/` 规范推送至 `qBittorrent`。
  - 结合 `qBittorrent` 任务列表（InfoHash）与 `:ro` **只读硬盘挂载**双重查重，已下载/下载中的集数自动跳过勾选，物理上不会修改或删除任何已有媒体文件。
  - 支持一键同步全网最佳公共 BT Tracker 列表至 `qBittorrent` 加速下载。
- **多通道新季手机推送 + 手机桌面 PWA**
  - 支持 **iPhone Bark**（弹窗点击直达面板）、**PushPlus（个人微信服务号）** 及 **企业微信群机器人 / 飞书 Webhook**，无需企业管理员权限。
  - 内置 Web App Manifest 与 Service Worker，支持 iOS Safari / Chrome「添加到主屏幕」，像原生 App 一样全屏一键打开。

---

## 技术栈

- **后端**：Python 3.11 + FastAPI + Uvicorn + HTTPX + BeautifulSoup4 + SQLite
- **前端**：原生 HTML5 / CSS3 / Vanilla JS（零构建依赖，单页响应式 + PWA）
- **部署**：Docker Compose（与 `qBittorrent` 一键编排，`network_mode: host`）

---

## 快速部署（Docker Compose / 群晖 Container Manager）

### 1. 准备目录

```bash
mkdir -p /volume1/docker/series-sniffer/data
mkdir -p /volume1/docker/qbittorrent/config
```

### 2. 拉取代码并修改挂载路径

```bash
git clone https://github.com/chen3286822/series-sniffer.git /volume1/docker/series-sniffer
cd /volume1/docker/series-sniffer
```

按你的 NAS 实际路径确认 `docker-compose.yml` 中的卷映射（默认将 `/volume1/video` 以**只读**模式挂载到 `series-sniffer`，以读写模式挂载到 `qbittorrent`）：

```yaml
volumes:
  - /volume1/docker/series-sniffer/data:/data
  - /volume1/video:/downloads:ro
```

### 3. 启动服务

- **命令行**：
  ```bash
  docker compose up -d --build
  ```
- **群晖 Container Manager**：进入 **项目 → 新增**，选择 `/docker/series-sniffer` 目录并导入现有的 `docker-compose.yml` 构建启动即可。

### 4. 初始化配置

1. 查看 `qbittorrent` 容器日志获取首次启动的临时管理员密码，登录 `http://<NAS_IP>:8085` 修改固定密码。
2. 浏览器访问 `http://<NAS_IP>:8088`（推荐配合内网 DNS + 反向代理绑定为 `http://tv.nas`）：
   - 在 **设置** 页面填入 `qBittorrent` 账密，点击 **测试连接** 与 **同步加速 Tracker**。
   - 填入本机 **Plex Token**（在 Plex 网页任意剧集 → 获取信息 → 查看 XML 中复制 `X-Plex-Token`）与免费申请的 **TMDB API Key**（默认使用 `api.tmdb.org` 直连）。
   - 按需填入 **Bark / PushPlus / Webhook** 推送地址并发送测试通知。
3. 切回 **我的剧库** 点击 **同步 Plex 片库** 即可开始自动追踪新季！

---

## 目录结构

```text
series-sniffer/
├── docker-compose.yml          # qBittorrent + Series Sniffer 编排配置
├── README.md
└── app/
    ├── Dockerfile
    ├── requirements.txt
    ├── main.py                 # FastAPI 路由与后台定时巡检任务
    ├── config.py               # JSON 持久化配置管理
    ├── db.py                   # SQLite 数据层（剧库、想看清单、屏蔽与推送去重）
    ├── plex_client.py          # Plex 剧库与观看进度同步
    ├── tmdb_client.py          # TMDB 元数据查询与个性化新剧推荐打分
    ├── sniffer.py              # 多源聚合搜索、磁力解析与只读硬盘查重
    ├── qb_client.py            # qBittorrent WebUI API v5 适配与 Tracker 同步
    ├── notifier.py             # PushPlus / Bark / Webhook 多通道推送
    └── static/
        ├── index.html          # v2.1 现代流媒体海报墙前端
        ├── manifest.json       # PWA 配置
        ├── icon.svg            # 应用图标
        └── sw.js               # Service Worker
```

---

## 免责声明

本项目仅供个人 NAS 媒体库整理、剧集元数据追踪与技术学习交流使用，不包含任何影视内容存储或分发，请自觉遵守当地法律法规并支持正版影视作品。
