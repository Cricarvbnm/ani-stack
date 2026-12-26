# ani-stack

[English](README.md) | [简体中文](README.zh-CN.md)

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![CI](https://github.com/Cricarvbnm/ani-stack/actions/workflows/ci.yml/badge.svg)](https://github.com/Cricarvbnm/ani-stack/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-%3E%3D3.8-blue.svg)](setup.py)
[![Docker / Podman](https://img.shields.io/badge/compose-Docker%20%7C%20Podman-2496ED.svg)](compose.yml)

基于 Docker / Podman Compose 的追番下载与播放套件，包含 **qBittorrent**、**PeerBanHelper**、**ANI-RSS** 和 **Jellyfin**。

`./setup.py`（仅依赖 Python 3.8+ 标准库）负责首次初始化与服务串联：统一 `MEDIA_DIR:/media` 单挂载点以支持硬链接、使用 `host` 网络、生成 qBittorrent 初始密码并关闭同 IP 多连接，自动通过 API Key 把 PeerBanHelper 与 ANI-RSS 接到 qBittorrent。后续修改密码或各服务设置直接在对应 WebUI 中进行。

## 架构与数据流

```mermaid
flowchart LR
    RSS["ANI-RSS (:7789)"] -->|"API Key（推送任务）"| QB["qBittorrent (:8080 / BT :6881)"]
    PBH["PeerBanHelper (:9898)"] <-->|"API Key（反吸血封禁）"| QB
    QB -->|"下载"| DL["/media/downloads"]
    RSS -->|"硬链接整理"| ANIME["/media/anime"]
    DL -.->|"同挂载点硬链接"| ANIME
    ANIME -->|"媒体库扫描播放"| JF["Jellyfin (:8096)"]
```

## 快速开始

需要 Python 3.8+ 及 Docker Compose / Podman Compose。

### 交互式初始化

```bash
./setup.py
```

按提示输入媒体目录、配置目录与初始密码（留空自动随机生成）。首次初始化的凭据会保存到 `${CONFIG_DIR}/INITIAL_CREDENTIALS.txt`（权限 `0600`）。

### 非交互 / 指定 `--env-file`

所有变量（包括 `ADMIN_USER` 与 `ADMIN_PASSWORD`）均遵循与 Docker Compose 一致的统一优先级：**进程环境变量 > `.env` > `.env.example` 默认值**。

首次初始化时，若 `ADMIN_PASSWORD` 为空，`./setup.py` 会在终端交互提示输入（直接回车或非交互运行时自动生成随机密码）：

```bash
cp .env.example /path/to/stack/.env
# 写在 .env 中，或直接通过环境变量覆盖：
ADMIN_USER=admin ADMIN_PASSWORD="your-password" ./setup.py --env-file /path/to/stack/.env
```

使用外部 `--env-file` 时，其中的相对路径会以该 `.env` 文件所在目录为基准转换为绝对路径，便于在只读目录（例如 `/nix/store`）中引用 `compose.yml`。

启动完成后，打开 Jellyfin（`http://127.0.0.1:8096`）完成初始向导，将番剧媒体库指向 `/media/anime`。

## 服务与默认端口

| 服务 | 默认端口 | 环境变量 | 镜像 |
| --- | --- | --- | --- |
| qBittorrent | `8080`（BT `6881`） | `QB_PORT` / `QB_BT_PORT` | `qbittorrentofficial/qbittorrent-nox` |
| PeerBanHelper | `9898` | `PBH_PORT` | `ghostchu/peerbanhelper` |
| ANI-RSS | `7789` | `ANIRSS_PORT` | `wushuo894/ani-rss` |
| Jellyfin | `8096` | `JELLYFIN_PORT` | `jellyfin/jellyfin` |

## 配置项

参考 [.env.example](.env.example)：

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `MEDIA_DIR` | `./media` | 宿主机媒体目录，挂载为容器内 `/media` |
| `CONFIG_DIR` | `./config` | 宿主机配置目录 |
| `PUID` / `PGID` | `1000` / `1000` | 文件属主 UID/GID（rootless Podman 下自动设为 `0:0`） |
| `TZ` | `Asia/Shanghai` | 容器时区 |
| `QB_PORT` / `QB_BT_PORT` | `8080` / `6881` | qBittorrent WebUI 与 BT 监听端口 |
| `PBH_PORT` | `9898` | PeerBanHelper WebUI 端口 |
| `ANIRSS_PORT` | `7789` | ANI-RSS WebUI 端口 |
| `JELLYFIN_PORT` | `8096` | Jellyfin HTTP 端口 |
| `QBITTORRENT_TAG` | `5.3.1-1` | qBittorrent 镜像版本标签 |
| `PBH_TAG` | `v9.7.2` | PeerBanHelper 镜像版本标签 |
| `ANIRSS_TAG` | `v4.1.4` | ANI-RSS 镜像版本标签 |
| `JELLYFIN_TAG` | `10.11.10` | Jellyfin 镜像版本标签 |
| `ADMIN_USER` | `admin` | 可选初始管理员用户名（仅首次初始化生效） |
| `ADMIN_PASSWORD` | *（提示 / 随机）* | 可选初始管理员密码（仅首次初始化生效；为空且在交互终端时提示输入，否则自动随机生成） |

> **Rootless Podman**：在 rootless Podman 的 user namespace 中，容器内 `0:0` 直接映射为当前宿主机用户，`./setup.py` 会自动写入 `PUID=0` 和 `PGID=0`。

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
└── INITIAL_CREDENTIALS.txt    # 首次生成的初始凭据（0600）
```

## 健康检查

```bash
./setup.py check
# 或指定自定义 env 文件：
./setup.py check --env-file /path/to/stack/.env
```

检查 `/media/downloads` 与 `/media/anime` 之间的硬链接以及四个服务的连通性。

> 由于各服务之间仅为松耦合关系（非严格启动依赖），`compose.yml` 刻意未添加容器级 `healthcheck`，统一由 `./setup.py check` 做端到端探活。

## 进阶自定义

如需为 Jellyfin 开启硬件转码（`/dev/dri`）或注入代理环境变量，无需修改 `compose.yml`，可通过 `compose.override.yml` 叠加：

```yaml
services:
  jellyfin:
    devices:
      - /dev/dri:/dev/dri
    env_file:
      - ./proxy.env
```

## 升级

1. 备份 `${CONFIG_DIR}`。
2. 更新 `.env` 中的镜像 tag。
3. 拉取并重启：

```bash
docker compose pull && docker compose up -d
./setup.py check
```

使用 Podman 时可执行 `podman-compose pull && podman-compose up -d`。

## 排错与重置

- **端口冲突**：`./setup.py` 会在写入配置前检测端口占用；请在 `.env` 中修改对应 `*_PORT` 或先停止占用进程。
- **硬链接检查失败**：确保 `downloads/` 与 `anime/` 位于同一个 `MEDIA_DIR` 文件系统下，而不是跨盘挂载。
- **重置单个服务**：停止套件后删除 `${CONFIG_DIR}/<服务名>`，重新执行 `./setup.py`（已有配置的服务会被跳过）。

## 本地开发与测试

```bash
python3 -m unittest discover -s tests -v
uvx ruff check .
uvx ruff format --check .
```

## 安全说明

所有服务均使用 `network_mode: host`，端口会直接监听在宿主机网络上。请勿直接暴露到公网，建议通过防火墙、内网组网（如 Tailscale）或带鉴权的反向代理限制访问。

## 许可证

[MIT](LICENSE)
