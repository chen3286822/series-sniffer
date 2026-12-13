# Series Sniffer

面向 NAS（群晖 / Docker）的轻量级剧集磁力嗅探与一键推送下载工具，搭配 `qBittorrent` 使用。

## 功能特性
- **剧集页面磁力嗅探**：支持按画质/字幕分组（优先识别 `中字1080P磁力`），自动解析 `S0xE0y` 与英文剧名。
- **规范目录归档**：自动按 `/downloads/电视剧/<英文剧名>/<S0x>/` 推送给 `qBittorrent` 下载。
- **两层智能防重**：
  - 查询 `qBittorrent` 现有任务列表（按 BT InfoHash 判断是否已在下载/已完成）。
  - 以 **只读模式（`:ro`）** 扫描目标季目录中已有的 `S0xE0y` 视频文件，已存在集数自动标绿并取消勾选，物理上无法修改或删除已有媒体文件。
- **公共 Tracker 一键加速**：内置拉取公共最佳 Tracker 列表并写入 `qBittorrent` 配置。

## 快速部署（Synology Container Manager）
1. 将本仓库放入群晖 `/volume1/docker/series-sniffer`。
2. 确保已创建 `/volume1/docker/qbittorrent/config` 和 `/volume1/docker/series-sniffer/data` 目录。
3. 在 Container Manager 的 **项目** 中导入 `docker-compose.yml` 并构建启动。
4. 访问 `http://<NAS_IP>:8088` 配置 `qBittorrent`（端口 `8085`）连接即可使用。
