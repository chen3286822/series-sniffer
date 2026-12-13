# Series Sniffer v2.0

面向 NAS（群晖 / Docker）的轻量级美剧自动追更、新剧雷达与磁力一键下载工具，搭配 `qBittorrent` 和 `Plex` 使用。

## v2.0 核心特性
- **站内搜索 + 磁力嗅探**：直接输入剧名搜索美剧天堂（或粘贴详情页网址），按画质/字幕分组提取磁力链，自动解析英文剧名与 `S0xE0y`。
- **规范归档 + 双重智能防重**：自动按 `/downloads/电视剧/<英文剧名>/<S0x>/` 推送给 `qBittorrent`；结合 qBittorrent 任务列表（InfoHash）与 `:ro` 只读硬盘扫描，已存在集数自动跳过勾选。
- **Plex + 硬盘片库同步 & 新季追踪**：直接读取本机 Plex 剧库（精准获取官方 TMDB/IMDb/TVDB ID、已有季数和观看进度），定时对接 TMDB 检查是否有新一季上线，并支持非标准文件夹手动绑定 TMDB。
- **个性化新剧雷达**：基于你 Plex 片库自动提炼常看题材与出品平台（HBO / Apple TV+ / Prime Video / Netflix 等），定期筛选近期高分新美剧并给出推荐理由，支持「想看清单」与「不感兴趣」永久屏蔽。
- **多通道消息推送（无需企微管理员权限）**：支持 **PushPlus（个人微信服务号）**、**Bark（iPhone 原生弹窗点击直达 `http://tv.nas`）** 和 **企微自建群机器人 / 飞书 Webhook**。
- **手机桌面 PWA 图标**：支持 iPhone Safari / Chrome「添加到主屏幕」，像原生 App 一样全屏一键打开。

## 快速部署（Synology Container Manager）
1. 将本仓库放入群晖 `/volume1/docker/series-sniffer`。
2. 确保已创建 `/volume1/docker/qbittorrent/config` 和 `/volume1/docker/series-sniffer/data` 目录。
3. 在 Container Manager 的 **项目** 中导入 `docker-compose.yml` 并构建启动。
4. 访问 `http://tv.nas`（或 `http://<NAS_IP>:8088`）在「系统设置」中配置 `qBittorrent`、`Plex Token`、`TMDB API Key` 和推送通道即可使用。
