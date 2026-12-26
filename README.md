# ani-stack

[English](README.md) | [简体中文](README.zh-CN.md)

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![CI](https://github.com/Cricarvbnm/ani-stack/actions/workflows/ci.yml/badge.svg)](https://github.com/Cricarvbnm/ani-stack/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-%3E%3D3.8-blue.svg)](setup.py)
[![Docker / Podman](https://img.shields.io/badge/compose-Docker%20%7C%20Podman-2496ED.svg)](compose.yml)

A minimal Docker / Podman Compose stack for automated anime downloading and playback, bundling **qBittorrent**, **PeerBanHelper**, **ANI-RSS**, and **Jellyfin**.

`./setup.py` (Python 3.8+ stdlib only) handles one-time bootstrap and cross-service wiring: a unified `MEDIA_DIR:/media` mount for atomic hardlinks, `host` networking, generated qBittorrent credentials with `MultiConnectionsPerIp=false`, and automatic API linking for PeerBanHelper and ANI-RSS. Subsequent changes are made directly inside each service's WebUI.

## Architecture

```mermaid
flowchart LR
    RSS["ANI-RSS (:7789)"] -->|"API key (add task)"| QB["qBittorrent (:8080 / BT :6881)"]
    PBH["PeerBanHelper (:9898)"] <-->|"API key (ban peers)"| QB
    QB -->|"download"| DL["/media/downloads"]
    RSS -->|"hardlink / organize"| ANIME["/media/anime"]
    DL -.->|"same mount (hardlink)"| ANIME
    ANIME -->|"library scan & stream"| JF["Jellyfin (:8096)"]
```

## Quick Start

Requires Python 3.8+ and Docker Compose or Podman Compose.

### Interactive setup

```bash
./setup.py
```

Follow the prompts for the media directory, config directory, and initial admin password (leave blank to auto-generate). Generated credentials are written to `${CONFIG_DIR}/INITIAL_CREDENTIALS.txt` with mode `0600`.

### Non-interactive / custom `--env-file`

All variables (including `ADMIN_USER` and `ADMIN_PASSWORD`) follow the same precedence as Docker Compose: **process environment > `.env` > `.env.example` defaults**.

If `ADMIN_PASSWORD` is empty during the first seed, `./setup.py` prompts interactively (press Enter, or run non-interactively, to auto-generate a random password):

```bash
cp .env.example /path/to/stack/.env
# Either set ADMIN_USER / ADMIN_PASSWORD in .env, or override via process env:
ADMIN_USER=admin ADMIN_PASSWORD="your-password" ./setup.py --env-file /path/to/stack/.env
```

Relative paths inside an external `--env-file` are resolved against that `.env` file's parent directory and written as absolute paths so read-only `compose.yml` checkouts (e.g. `/nix/store`) work cleanly.

After startup, open Jellyfin (`http://127.0.0.1:8096`) to finish the initial wizard and point the anime library to `/media/anime`.

## Services & Default Ports

| Service | Default Port | Env Var | Image |
| --- | --- | --- | --- |
| qBittorrent | `8080` (BT `6881`) | `QB_PORT` / `QB_BT_PORT` | `qbittorrentofficial/qbittorrent-nox` |
| PeerBanHelper | `9898` | `PBH_PORT` | `ghostchu/peerbanhelper` |
| ANI-RSS | `7789` | `ANIRSS_PORT` | `wushuo894/ani-rss` |
| Jellyfin | `8096` | `JELLYFIN_PORT` | `jellyfin/jellyfin` |

## Configuration

Copy or edit `.env` (see [.env.example](.env.example)):

| Variable | Default | Description |
| --- | --- | --- |
| `MEDIA_DIR` | `./media` | Host directory mounted as `/media` in containers |
| `CONFIG_DIR` | `./config` | Host directory storing per-service configs |
| `PUID` / `PGID` | `1000` / `1000` | File ownership UID/GID (auto-set to `0:0` on rootless Podman) |
| `TZ` | `Asia/Shanghai` | Container timezone |
| `QB_PORT` / `QB_BT_PORT` | `8080` / `6881` | qBittorrent WebUI and BitTorrent ports |
| `PBH_PORT` | `9898` | PeerBanHelper WebUI port |
| `ANIRSS_PORT` | `7789` | ANI-RSS WebUI port |
| `JELLYFIN_PORT` | `8096` | Jellyfin HTTP port |
| `QBITTORRENT_TAG` | `5.3.1-1` | qBittorrent image tag |
| `PBH_TAG` | `v9.7.2` | PeerBanHelper image tag |
| `ANIRSS_TAG` | `v4.1.4` | ANI-RSS image tag |
| `JELLYFIN_TAG` | `10.11.10` | Jellyfin image tag |
| `ADMIN_USER` | `admin` | Optional initial admin username (first seed only) |
| `ADMIN_PASSWORD` | *(prompt / random)* | Optional initial admin password (first seed only; prompts when empty in a TTY, otherwise auto-generates) |

> **Rootless Podman**: Inside rootless Podman user namespaces, container UID/GID `0:0` maps directly to your invoking host user, so `./setup.py` automatically writes `PUID=0` and `PGID=0`.

## Directory Structure

```text
${MEDIA_DIR}/                  # Mounted as /media (single mount enables hardlinks)
├── downloads/                 # qBittorrent default download directory
└── anime/                     # ANI-RSS organized library / Jellyfin anime library

${CONFIG_DIR}/
├── qbittorrent/
├── peerbanhelper/
├── ani-rss/
├── jellyfin/
│   ├── config/
│   └── cache/
└── INITIAL_CREDENTIALS.txt    # Generated once (mode 0600)
```

## Health Check

```bash
./setup.py check
# or with a custom env file:
./setup.py check --env-file /path/to/stack/.env
```

Verifies hardlink support between `${MEDIA_DIR}/downloads` and `${MEDIA_DIR}/anime` as well as reachability of all four services.

> Because these services are loosely coupled rather than strictly startup-ordered, `compose.yml` intentionally omits container-level `healthcheck` directives and relies on `./setup.py check` for end-to-end verification.

## Customization

To enable Jellyfin hardware transcoding (`/dev/dri`) or pass proxy environment variables without editing `compose.yml`, use a `compose.override.yml` file:

```yaml
services:
  jellyfin:
    devices:
      - /dev/dri:/dev/dri
    env_file:
      - ./proxy.env
```

## Upgrade

1. Back up `${CONFIG_DIR}`.
2. Update image tags in `.env`.
3. Pull and recreate containers:

```bash
docker compose pull && docker compose up -d
./setup.py check
```

For Podman, run `podman-compose pull && podman-compose up -d`.

## Troubleshooting

- **Port conflict during setup**: `./setup.py` checks ports before writing configs. Change the conflicting `*_PORT` value in `.env` or stop the process using that port.
- **Hardlink check fails**: Ensure `downloads/` and `anime/` live under the same `MEDIA_DIR` filesystem mount (not separate bind mounts).
- **Resetting a single service**: Stop the stack, delete `${CONFIG_DIR}/<service>`, and re-run `./setup.py` (existing services are skipped thanks to seed-once behavior).

## Development

```bash
python3 -m unittest discover -s tests -v
uvx ruff check .
uvx ruff format --check .
```

## Security

All services use `network_mode: host`, binding ports directly on the host network. Do not expose them directly to the public internet—restrict access with a firewall, a private mesh network (such as Tailscale), or an authenticated reverse proxy.

## License

[MIT](LICENSE)
