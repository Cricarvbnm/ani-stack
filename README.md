# ani-stack

基于 Docker / Podman Compose 的追番下载与播放套件，包含 **qBittorrent**、**PeerBanHelper**、**ANI-RSS** 和 **Jellyfin**。

`./setup.py` 负责首次初始化与服务串联（需 Python 3.8+ 及 Docker Compose / Podman Compose）：统一 `MEDIA_DIR:/media` 单挂载点与 `host` 网络，生成 qBittorrent 初始密码并关闭同 IP 多连接，自动把 PeerBanHelper 与 ANI-RSS 接到 qBittorrent。后续修改密码或各服务设置直接在对应 WebUI 中进行。

## 快速开始

```bash
./setup.py
```

按提示输入媒体目录、配置目录与初始密码（留空自动随机生成）。首次初始化的凭据会保存到 `${CONFIG_DIR}/INITIAL_CREDENTIALS.txt`（权限 `0600`）。

启动完成后，打开 Jellyfin 完成初始向导，将番剧媒体库指向 `/media/anime`。

## 服务与默认端口

| 服务 | 默认端口 | 环境变量 | 镜像 |
| --- | --- | --- | --- |
| qBittorrent | `8080`（BT `6881`） | `QB_PORT` / `QB_BT_PORT` | `qbittorrentofficial/qbittorrent-nox` |
| PeerBanHelper | `9898` | `PBH_PORT` | `ghostchu/peerbanhelper` |
| ANI-RSS | `7789` | `ANIRSS_PORT` | `wushuo894/ani-rss` |
| Jellyfin | `8096` | `JELLYFIN_PORT` | `jellyfin/jellyfin` |

## 目录结构

```text
${MEDIA_DIR}/                  # 挂载为容器内 /media（同盘支持硬链接）
├── downloads/                 # qBittorrent 默认下载目录
└── anime/                     # ANI-RSS 整理目录 / Jellyfin 番剧库

${CONFIG_DIR}/
├── qbittorrent/
├── peerbanhelper/
├── ani-rss/
├── jellyfin/
│   ├── config/
│   └── cache/
└── INITIAL_CREDENTIALS.txt    # 首次生成的初始凭据
```

## 健康检查

```bash
./setup.py check
```

检查 `/media/downloads` 与 `/media/anime` 之间的硬链接以及四个服务的连通性。

## 升级

1. 备份 `${CONFIG_DIR}`。
2. 更新 `.env` 中的镜像 tag（未使用 `.env` 时再更新 `compose.yml`）。
3. 拉取并重启：

```bash
docker compose pull && docker compose up -d
./setup.py check
```

使用 Podman 时可执行 `podman-compose pull && podman-compose up -d`。
