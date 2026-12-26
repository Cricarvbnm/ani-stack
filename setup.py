#!/usr/bin/env python3
"""Seed-once bootstrap and health check script for ani-stack (Python 3.8+ stdlib only)."""

from __future__ import annotations

import argparse
import base64
import errno
import getpass
import hashlib
import http.cookiejar
import json
import os
import re
import secrets
import shutil
import socket
import string
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Dict, List, Optional, Tuple

ROOT_DIR = Path(__file__).resolve().parent
COMPOSE_FILE = ROOT_DIR / "compose.yml"
DEFAULT_ENV_FILE = ROOT_DIR / ".env"
ENV_EXAMPLE = ROOT_DIR / ".env.example"

PORT_CHECKS = (
    ("qBittorrent WebUI", "QB_PORT"),
    ("qBittorrent BT", "QB_BT_PORT"),
    ("PeerBanHelper", "PBH_PORT"),
    ("ANI-RSS", "ANIRSS_PORT"),
    ("Jellyfin", "JELLYFIN_PORT"),
)

QB_CONF_REL = Path("qbittorrent/qBittorrent/config/qBittorrent.conf")
PBH_CONF_REL = Path("peerbanhelper/config/config.yml")
ANIRSS_CONF_REL = Path("ani-rss/config.v2.json")
JF_NET_REL = Path("jellyfin/config/config/network.xml")


def cmd_succeeds(cmd: List[str]) -> bool:
    try:
        res = subprocess.run(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        return res.returncode == 0
    except OSError:
        return False


def detect_runtime() -> Tuple[str, List[str]]:
    # Prefer Docker Compose (V2 then V1); for Podman, prefer standalone podman-compose
    # over the `podman compose` wrapper to avoid wrapper noise and support older Podman.
    if shutil.which("docker") and cmd_succeeds(["docker", "compose", "version"]):
        return "docker", ["docker", "compose"]
    if shutil.which("docker") and shutil.which("docker-compose"):
        return "docker", ["docker-compose"]
    if shutil.which("podman") and shutil.which("podman-compose"):
        return "podman", ["podman-compose"]
    if shutil.which("podman") and cmd_succeeds(["podman", "compose", "version"]):
        return "podman", ["podman", "compose"]
    sys.exit(
        "ERROR: docker compose / docker-compose / podman-compose / podman compose is required."
    )


def is_rootless_podman(container_bin: str) -> bool:
    # In rootless Podman user namespaces, container UID/GID 0:0 maps directly to the
    # invoking host user, keeping bind-mounted media/config files owned by that user.
    if container_bin != "podman":
        return False
    try:
        res = subprocess.run(
            ["podman", "info", "--format", "{{.Host.Security.Rootless}}"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            check=False,
        )
        return res.returncode == 0 and res.stdout.strip() == "true"
    except OSError:
        return False


def parse_env_file(path: Path) -> Dict[str, str]:
    data: Dict[str, str] = {}
    if not path.is_file():
        return data
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
            quote = val[0]
            val = val[1:-1]
            if quote == '"':
                val = val.replace('\\"', '"').replace("\\\\", "\\")
        data[key] = val
    return data


def format_env_value(value: str) -> str:
    if not value:
        return ""
    if any(ch.isspace() or ch in ('"', "'", "#") for ch in value):
        escaped = value.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return value


def normalize_input_path(raw: str) -> str:
    # Compose does not expand `~` in .env bind-mount paths; keep relative paths portable.
    if raw.startswith("~"):
        return str(Path(raw).expanduser())
    return raw


def resolve_path(raw: str, base_dir: Path) -> Path:
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = base_dir / path
    return path.resolve()


def write_env_from_example(env_file: Path, overrides: Dict[str, str]) -> None:
    if not ENV_EXAMPLE.is_file():
        sys.exit(f"ERROR: template file not found: {ENV_EXAMPLE}")
    remaining = dict(overrides)
    out_lines: List[str] = []
    for raw_line in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines():
        stripped = raw_line.strip()
        if stripped and not stripped.startswith("#") and "=" in raw_line:
            key = raw_line.split("=", 1)[0].strip()
            if key in remaining:
                out_lines.append(f"{key}={format_env_value(remaining.pop(key))}")
                continue
        out_lines.append(raw_line)
    for key, val in remaining.items():
        out_lines.append(f"{key}={format_env_value(val)}")
    env_file.parent.mkdir(parents=True, exist_ok=True)
    env_file.write_text("\n".join(out_lines) + "\n", encoding="utf-8")
    print(f"[SEED] {env_file}")


EXTRA_CONFIG_DEFAULTS: Dict[str, str] = {
    "ADMIN_USER": "admin",
    "ADMIN_PASSWORD": "",
}


def load_config(env_file: Path, env: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    if not env_file.is_file():
        sys.exit(f"ERROR: {env_file} not found. Run ./setup.py first.")
    # Precedence matches Docker Compose: process env > .env > .env.example defaults.
    merged = dict(EXTRA_CONFIG_DEFAULTS)
    merged.update(parse_env_file(ENV_EXAMPLE))
    merged.update(parse_env_file(env_file))
    env_map = os.environ if env is None else env
    for key in list(merged.keys()):
        if key in env_map and env_map[key] != "":
            merged[key] = env_map[key]
    merged["ADMIN_USER"] = merged.get("ADMIN_USER", "").strip() or "admin"
    return merged


def is_port_in_use(port: int) -> bool:
    # Bind without SO_REUSEADDR on both IPv4 and IPv6 (with IPV6_V6ONLY) so wildcard,
    # loopback, and IPv6-only listeners are all detected reliably.
    for family, addr, ipv6_only in (
        (socket.AF_INET, ("0.0.0.0", port), False),
        (socket.AF_INET6, ("::", port), True),
    ):
        try:
            with socket.socket(family, socket.SOCK_STREAM) as sock:
                if ipv6_only:
                    sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
                sock.bind(addr)
        except OSError as exc:
            if exc.errno == errno.EADDRINUSE:
                return True
            if family == socket.AF_INET6:
                continue
            return False
    return False


def find_port_occupants(port: int) -> str:
    seen: List[str] = []
    if shutil.which("ss"):
        try:
            res = subprocess.run(
                ["ss", "-H", "-ltnp", f"sport = :{port}"],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                check=False,
            )
            for name, pid in re.findall(r'"([^"]+)",pid=(\d+)', res.stdout):
                entry = f"{name} (pid {pid})"
                if entry not in seen:
                    seen.append(entry)
        except OSError:
            pass
    elif shutil.which("lsof"):
        try:
            res = subprocess.run(
                ["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-F", "cp"],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                check=False,
            )
            pid = ""
            for line in res.stdout.splitlines():
                if line.startswith("p"):
                    pid = line[1:].strip()
                elif line.startswith("c") and pid:
                    entry = f"{line[1:].strip()} (pid {pid})"
                    if entry not in seen:
                        seen.append(entry)
        except OSError:
            pass

    if seen:
        return ", ".join(seen)
    # Non-root users cannot inspect PIDs/names of sockets owned by other users.
    return "unknown process (insufficient permissions; run with sudo or 'ss -ltnp' to inspect)"


def check_port_conflicts(cfg: Dict[str, str]) -> None:
    has_conflict = False
    seen_ports: Dict[int, str] = {}
    for label, env_key in PORT_CHECKS:
        raw_port = cfg.get(env_key, "").strip()
        if not raw_port:
            continue
        try:
            port = int(raw_port)
        except ValueError:
            print(f"[ERROR] Invalid port value for {env_key}: {raw_port!r}", file=sys.stderr)
            has_conflict = True
            continue
        if not (1 <= port <= 65535):
            print(
                f"[ERROR] Port value for {env_key} out of range (1-65535): {port}",
                file=sys.stderr,
            )
            has_conflict = True
            continue
        if port in seen_ports:
            print(
                f"[ERROR] Port {port} ({label}) duplicates {seen_ports[port]} in .env.",
                file=sys.stderr,
            )
            has_conflict = True
            continue
        seen_ports[port] = f"{label} ({env_key})"
        if is_port_in_use(port):
            occupants = find_port_occupants(port)
            print(
                f"[ERROR] Port {port} ({label}) is already in use by: {occupants}. "
                f"Change {env_key} in .env or stop the occupying process.",
                file=sys.stderr,
            )
            has_conflict = True
    if has_conflict:
        sys.exit("ERROR: Port conflict detected; aborting before starting services.")


def write_once(path: Path, content: str) -> bool:
    if path.exists():
        print(f"[SKIP] {path} already exists")
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    print(f"[SEED] {path}")
    return True


def qb_pbkdf2(password: str) -> str:
    # qBittorrent expects Qt's `@ByteArray(base64(salt):base64(dk))` PBKDF2-HMAC-SHA512 format.
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha512", password.encode("utf-8"), salt, 100000, dklen=64)
    return f"@ByteArray({base64.b64encode(salt).decode()}:{base64.b64encode(dk).decode()})"


def qb_api_key() -> str:
    # qBittorrent 5.3.1 validates `qbt_` + 28 chars (32 total); ANI-RSS v4.1.4 mandates `qbt_` keys.
    alphabet = string.ascii_letters + string.digits
    return "qbt_" + "".join(secrets.choice(alphabet) for _ in range(28))


def yaml_str(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def patch_yaml_section(text: str, section: str, updates: Dict[str, str]) -> str:
    # Match by top-level section and direct child key so upstream default value or
    # formatting/indentation changes do not break patching.
    section_re = re.compile(rf"^{re.escape(section)}\s*:(?:\s*(?:#.*)?)?$")
    key_re = re.compile(r"^([ \t]+)([A-Za-z0-9_-]+)\s*:(.*)$")
    remaining = dict(updates)
    out: List[str] = []
    in_section = False
    found_section = False
    section_indent: Optional[str] = None

    for line in text.splitlines():
        if not in_section:
            if section_re.match(line):
                in_section = True
                found_section = True
            out.append(line)
            continue

        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            out.append(line)
            continue

        if not line[0].isspace():
            indent = section_indent or "  "
            for k, v in remaining.items():
                out.append(f"{indent}{k}: {v}")
            remaining.clear()
            in_section = False
            out.append(line)
            continue

        match = key_re.match(line)
        if match:
            indent, key = match.group(1), match.group(2)
            if section_indent is None:
                section_indent = indent
            if indent == section_indent and key in remaining:
                out.append(f"{indent}{key}: {remaining.pop(key)}")
                continue
        out.append(line)

    if in_section and remaining:
        indent = section_indent or "  "
        for k, v in remaining.items():
            out.append(f"{indent}{k}: {v}")

    if not found_section:
        sys.exit(
            f"ERROR: top-level '{section}:' section not found in PeerBanHelper default config.yml"
        )
    return "\n".join(out) + ("\n" if text.endswith("\n") else "")


def extract_pbh_default_config(container_bin: str, pbh_tag: str) -> str:
    # PeerBanHelper v9.7.2 crashes on stripped-down configs or runs legacy migrations that
    # overwrite server.token, so read the version-matched default directly from its JAR.
    image = f"ghostchu/peerbanhelper:{pbh_tag}"
    print(f"[PBH] Extracting default config.yml from {image} ...")
    res = subprocess.run(
        [
            container_bin,
            "run",
            "--rm",
            "--entrypoint",
            "sh",
            image,
            "-c",
            "unzip -p /app/PeerBanHelper.jar config.yml",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        err = res.stderr.strip() or f"exit code {res.returncode}"
        sys.exit(f"ERROR: failed to extract PeerBanHelper default config.yml: {err}")
    return res.stdout


def ensure_dirs(config_dir: Path, media_dir: Path) -> None:
    for d in (
        media_dir / "downloads",
        media_dir / "anime",
        config_dir / "qbittorrent" / "qBittorrent" / "config",
        config_dir / "peerbanhelper" / "config",
        config_dir / "ani-rss",
        config_dir / "jellyfin" / "config" / "config",
        config_dir / "jellyfin" / "cache",
    ):
        d.mkdir(parents=True, exist_ok=True)


def generate_password(length: int = 16) -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


def seed_qb(
    config_dir: Path,
    cfg: Dict[str, str],
    user: str,
    password: str,
    api_key: str,
) -> bool:
    qb_port = cfg.get("QB_PORT", "8080")
    qb_bt_port = cfg.get("QB_BT_PORT", "6881")
    return write_once(
        config_dir / QB_CONF_REL,
        "\n".join(
            [
                "[BitTorrent]",
                # Keep downloads and /media/anime on the same mount for atomic moves/hardlinks.
                "Session\\DefaultSavePath=/media/downloads",
                "Session\\TempPath=/media/downloads/temp",
                "Session\\TempPathEnabled=true",
                f"Session\\Port={qb_bt_port}",
                # Required by PeerBanHelper so banned peer IPs cannot reconnect via extra slots.
                "Session\\MultiConnectionsPerIp=false",
                "",
                "[Meta]",
                # qBittorrent 5.3.1 moved WebUI keys out of [Preferences]; pin 12 to skip migration.
                "MigrationVersion=12",
                "",
                "[WebUI]",
                f"Port={qb_port}",
                f"Username={user}",
                f'Password_PBKDF2="{qb_pbkdf2(password)}"',
                f"APIKey={api_key}",
                "",
            ]
        ),
    )


def seed_pbh(
    container_bin: str,
    config_dir: Path,
    cfg: Dict[str, str],
    password: str,
    api_key: str,
) -> bool:
    pbh_conf = config_dir / PBH_CONF_REL
    if pbh_conf.exists():
        print(f"[SKIP] {pbh_conf} already exists")
        return False

    qb_port = cfg.get("QB_PORT", "8080")
    pbh_port = cfg.get("PBH_PORT", "9898")
    pbh_tag = cfg.get("PBH_TAG", "v9.7.2")

    # PeerBanHelper has no port env var, so patch http/prefix/token in config.yml directly.
    base_yml = extract_pbh_default_config(container_bin, pbh_tag)
    base_yml = patch_yaml_section(
        base_yml,
        "server",
        {
            "http": str(pbh_port),
            "prefix": yaml_str(f"http://127.0.0.1:{pbh_port}"),
            "token": yaml_str(password),
        },
    )
    base_yml = re.sub(r"(?m)^client\s*:\s*\{\s*\}\s*\n?", "", base_yml)
    client_id = str(uuid.uuid4())
    # Authenticate with the shared api-key so later WebUI password changes do not break PBH.
    client_yml = "\n".join(
        [
            "",
            "client:",
            f"  {client_id}:",
            "    type: qbittorrent",
            "    name: qBittorrent",
            f"    endpoint: {yaml_str(f'http://127.0.0.1:{qb_port}')}",
            '    username: ""',
            '    password: ""',
            f"    api-key: {yaml_str(api_key)}",
            "    basic-auth:",
            '      user: ""',
            '      pass: ""',
            "    increment-ban: true",
            "    use-shadow-ban: false",
            "    verify-ssl: true",
            "    ignore-private: false",
            "    paused: false",
            "",
        ]
    )
    return write_once(pbh_conf, base_yml.rstrip("\n") + "\n" + client_yml)


def seed_anirss(
    config_dir: Path,
    cfg: Dict[str, str],
    user: str,
    password: str,
    api_key: str,
) -> bool:
    qb_port = cfg.get("QB_PORT", "8080")
    return write_once(
        config_dir / ANIRSS_CONF_REL,
        json.dumps(
            {
                "downloadToolType": "qBittorrent",
                "downloadToolHost": f"http://127.0.0.1:{qb_port}",
                # ANI-RSS v4.1.4 expects qBittorrent's `qbt_` API key in password with empty user.
                "downloadToolUsername": "",
                "downloadToolPassword": api_key,
                "downloadPathTemplate": "/media/anime/${title}/Season ${seasonFormat}",
                "ovaDownloadPathTemplate": "/media/anime/${title}",
                "completedPathTemplate": "/media/anime/${title}/Season ${seasonFormat}",
                "login": {
                    "username": user,
                    # ANI-RSS hashes WebUI login passwords with MD5; isDefault=False skips prompt.
                    "password": hashlib.md5(password.encode("utf-8")).hexdigest(),
                    "isDefault": False,
                },
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
    )


def seed_jellyfin(config_dir: Path, cfg: Dict[str, str]) -> bool:
    # Jellyfin defaults to 8096 and has no dedicated port env var; only write a minimal
    # network.xml override when changed so Jellyfin generates its full default otherwise.
    jf_port = cfg.get("JELLYFIN_PORT", "8096")
    if jf_port == "8096":
        return False
    return write_once(
        config_dir / JF_NET_REL,
        "\n".join(
            [
                '<?xml version="1.0" encoding="utf-8"?>',
                '<NetworkConfiguration xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xmlns:xsd="http://www.w3.org/2001/XMLSchema">',
                f"  <InternalHttpPort>{jf_port}</InternalHttpPort>",
                f"  <PublicHttpPort>{jf_port}</PublicHttpPort>",
                "</NetworkConfiguration>",
                "",
            ]
        ),
    )


def write_initial_credentials(
    config_dir: Path,
    cfg: Dict[str, str],
    user: str,
    password: str,
    api_key: str,
) -> None:
    qb_port = cfg.get("QB_PORT", "8080")
    pbh_port = cfg.get("PBH_PORT", "9898")
    anirss_port = cfg.get("ANIRSS_PORT", "7789")
    jf_port = cfg.get("JELLYFIN_PORT", "8096")
    creds = config_dir / "INITIAL_CREDENTIALS.txt"
    creds.write_text(
        "\n".join(
            [
                "ani-stack initial credentials",
                "Subsequent password changes should be made inside each service WebUI.",
                "",
                f"qBittorrent   : http://127.0.0.1:{qb_port}  (user: {user}, pass: {password}, api-key: {api_key})",
                f"PeerBanHelper : http://127.0.0.1:{pbh_port}  (token: {password})",
                f"ANI-RSS       : http://127.0.0.1:{anirss_port}  (user: {user}, pass: {password})",
                f"Jellyfin      : http://127.0.0.1:{jf_port}  (initial wizard, anime dir: /media/anime)",
                "",
            ]
        ),
        encoding="utf-8",
    )
    os.chmod(creds, 0o600)
    print(f"[SEED] {creds} (mode 0600)")


def needs_credential_seed(config_dir: Path) -> bool:
    return any(
        not (config_dir / rel).exists() for rel in (QB_CONF_REL, PBH_CONF_REL, ANIRSS_CONF_REL)
    )


def seed_configs(
    container_bin: str,
    cfg: Dict[str, str],
    config_dir: Path,
    media_dir: Path,
    user: str,
    password: str,
) -> Tuple[bool, bool, str]:
    ensure_dirs(config_dir, media_dir)

    # Seed-once does not parse existing qBittorrent.conf. Only generate a password and
    # write INITIAL_CREDENTIALS.txt when a credential-bearing config is newly seeded, so
    # a Jellyfin-only network.xml seed never overwrites existing credentials.
    if needs_credential_seed(config_dir) and not password:
        password = generate_password()

    api_key = qb_api_key()
    qb_seeded = seed_qb(config_dir, cfg, user, password, api_key)
    pbh_seeded = seed_pbh(container_bin, config_dir, cfg, password, api_key)
    anirss_seeded = seed_anirss(config_dir, cfg, user, password, api_key)
    seed_jellyfin(config_dir, cfg)

    if qb_seeded or pbh_seeded or anirss_seeded:
        write_initial_credentials(config_dir, cfg, user, password, api_key)

    return qb_seeded, pbh_seeded, password


def http_get(
    url: str, headers: Optional[Dict[str, str]] = None, timeout: int = 5
) -> Tuple[int, str]:
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", errors="replace")


def check_hardlink(media_dir: Path) -> Tuple[str, str]:
    src_dir = media_dir / "downloads"
    dst_dir = media_dir / "anime"
    if not src_dir.is_dir() or not dst_dir.is_dir():
        return "FAIL", f"missing {src_dir} or {dst_dir}"
    with tempfile.NamedTemporaryFile(dir=src_dir, prefix=".hltest-", delete=False) as tf:
        src = Path(tf.name)
    dst = dst_dir / src.name
    try:
        os.link(src, dst)
        return "PASS", f"{src_dir} <-> {dst_dir} support hardlinks"
    except OSError as exc:
        return "FAIL", f"hardlink failed: {exc}"
    finally:
        src.unlink(missing_ok=True)
        dst.unlink(missing_ok=True)


def check_qb(port: str, user: str, password: str) -> Tuple[str, str]:
    base = f"http://127.0.0.1:{port}"
    if not password:
        # Unauthenticated /api/v2/app/version returns 403, which still confirms reachability.
        status, _ = http_get(f"{base}/api/v2/app/version")
        if status in (200, 403):
            return "PASS", f"reachable at {base} (HTTP {status})"
        return "FAIL", f"unreachable at {base} (HTTP {status})"

    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    data = urllib.parse.urlencode({"username": user, "password": password}).encode()
    req = urllib.request.Request(
        f"{base}/api/v2/auth/login",
        data=data,
        headers={"Referer": base},
    )
    with opener.open(req, timeout=5) as resp:
        body = resp.read().decode().strip()
        # qBittorrent 5.3.1 returns HTTP 204 on successful login; older builds return 200 "Ok.".
        if resp.status != 204 and body != "Ok.":
            return "FAIL", f"login rejected: HTTP {resp.status} {body!r}"
    with opener.open(f"{base}/api/v2/app/preferences", timeout=5) as resp:
        prefs = json.loads(resp.read().decode())
    if prefs.get("enable_multi_connections_from_same_ip") is False:
        return "PASS", f"login ok, multi_connections_from_same_ip=false ({base})"
    return (
        "WARN",
        f"login ok, but enable_multi_connections_from_same_ip={prefs.get('enable_multi_connections_from_same_ip')}",
    )


def check_pbh(port: str, token: str) -> Tuple[str, str]:
    base = f"http://127.0.0.1:{port}"
    if not token:
        status, _ = http_get(f"{base}/api/metadata/manifest")
        if status in (200, 401, 403):
            return "PASS", f"reachable at {base} (HTTP {status})"
        return "FAIL", f"unreachable at {base} (HTTP {status})"

    headers = {"Authorization": f"Bearer {token}"}
    status, body = http_get(f"{base}/api/downloaders", headers=headers)
    if status != 200:
        return "FAIL", f"API returned HTTP {status} at {base}/api/downloaders"
    payload = json.loads(body)
    items = payload.get("data") if isinstance(payload, dict) else payload
    if not isinstance(items, list) or not items:
        return "WARN", "reachable, no downloaders registered"
    statuses: List[str] = []
    for item in items:
        dl_id = item.get("id", "")
        name = item.get("name", dl_id or "unknown")
        # Poll per-downloader status to confirm PBH <-> qBittorrent API wiring end-to-end.
        st_code, st_body = http_get(f"{base}/api/downloaders/{dl_id}/status", headers=headers)
        if st_code != 200:
            statuses.append(f"{name}:HTTP_{st_code}")
            continue
        st_data = json.loads(st_body).get("data") or {}
        last_status = str(st_data.get("lastStatus", "UNKNOWN")).upper()
        if last_status == "HEALTHY":
            return "PASS", f"downloader {name} is HEALTHY ({base})"
        statuses.append(f"{name}:{last_status}")
    return "WARN", f"reachable, downloader status: {', '.join(statuses)}"


def check_anirss(port: str) -> Tuple[str, str]:
    base = f"http://127.0.0.1:{port}"
    status, _ = http_get(f"{base}/")
    if status in (200, 302, 401):
        return "PASS", f"reachable at {base} (HTTP {status})"
    return "FAIL", f"unreachable at {base} (HTTP {status})"


def check_jellyfin(port: str) -> Tuple[str, str]:
    base = f"http://127.0.0.1:{port}"
    status, body = http_get(f"{base}/health")
    if status != 200 or body.strip().lower() != "healthy":
        return "FAIL", f"health check returned HTTP {status}: {body.strip()!r}"
    return "PASS", f"Healthy ({base})"


def run_check(
    cfg: Dict[str, str],
    media_dir: Path,
    wait: bool,
    user: str = "admin",
    qb_password: str = "",
    pbh_token: str = "",
) -> None:
    qb_port = cfg.get("QB_PORT", "8080")
    pbh_port = cfg.get("PBH_PORT", "9898")
    anirss_port = cfg.get("ANIRSS_PORT", "7789")
    jf_port = cfg.get("JELLYFIN_PORT", "8096")

    deadline = time.monotonic() + (60 if wait else 0)
    checks = [
        ("Hardlink", lambda: check_hardlink(media_dir)),
        ("qBittorrent", lambda: check_qb(qb_port, user, qb_password)),
        ("PeerBanHelper", lambda: check_pbh(pbh_port, pbh_token)),
        ("ANI-RSS", lambda: check_anirss(anirss_port)),
        ("Jellyfin", lambda: check_jellyfin(jf_port)),
    ]

    while True:
        results: List[Tuple[str, str, str]] = []
        for name, fn in checks:
            try:
                level, detail = fn()
            except Exception as exc:
                level, detail = "FAIL", str(exc)
            results.append((name, level, detail))

        if all(r[1] == "PASS" for r in results) or time.monotonic() >= deadline:
            break
        time.sleep(2)

    print("")
    for name, level, detail in results:
        print(f"[{level}] {name:<14} {detail}")

    print("")
    print(f"qBittorrent   : http://127.0.0.1:{qb_port}")
    print(f"PeerBanHelper : http://127.0.0.1:{pbh_port}")
    print(f"ANI-RSS       : http://127.0.0.1:{anirss_port}")
    print(f"Jellyfin      : http://127.0.0.1:{jf_port}")
    if any(r[1] == "FAIL" for r in results):
        sys.exit(1)


def cmd_setup(env_file: Path) -> None:
    container_bin, compose_cmd = detect_runtime()

    if env_file.is_file():
        print(f"Using existing {env_file}")
    else:
        raw_media = input("Media directory [./media]: ").strip() or "./media"
        raw_config = input("Config directory [./config]: ").strip() or "./config"

        if env_file.parent != ROOT_DIR:
            # Compose resolves relative bind-mount paths against compose.yml's directory,
            # which fails when compose.yml lives in a read-only path such as /nix/store.
            media_val = str(resolve_path(raw_media, env_file.parent))
            config_val = str(resolve_path(raw_config, env_file.parent))
        else:
            media_val = normalize_input_path(raw_media)
            config_val = normalize_input_path(raw_config)

        # Use 0:0 for rootless Podman (maps to host user); otherwise use current UID/GID
        # and warn on root/sudo instead of silently falling back to SUDO_UID.
        if is_rootless_podman(container_bin):
            puid, pgid = "0", "0"
        else:
            puid, pgid = str(os.getuid()), str(os.getgid())
            if os.getuid() == 0:
                print(
                    "[WARN] Running as root (PUID=0, PGID=0); created files will be owned by root. "
                    "Edit PUID/PGID in .env or avoid sudo if unintended."
                )

        write_env_from_example(
            env_file,
            {
                "MEDIA_DIR": media_val,
                "CONFIG_DIR": config_val,
                "PUID": puid,
                "PGID": pgid,
            },
        )

    cfg = load_config(env_file)
    # Abort before seeding configs so we never write files bound to a conflicting port.
    check_port_conflicts(cfg)
    media_dir = resolve_path(cfg.get("MEDIA_DIR", "./media"), env_file.parent)
    config_dir = resolve_path(cfg.get("CONFIG_DIR", "./config"), env_file.parent)

    admin_user = cfg["ADMIN_USER"]
    admin_password = cfg["ADMIN_PASSWORD"]
    if not admin_password and needs_credential_seed(config_dir) and sys.stdin.isatty():
        admin_password = getpass.getpass("Initial admin password (leave blank to auto-generate): ")

    qb_seeded, pbh_seeded, final_password = seed_configs(
        container_bin=container_bin,
        cfg=cfg,
        config_dir=config_dir,
        media_dir=media_dir,
        user=admin_user,
        password=admin_password,
    )

    subprocess.run(
        [*compose_cmd, "-f", str(COMPOSE_FILE), "--env-file", str(env_file), "up", "-d"],
        check=True,
    )

    # Pass credentials only for freshly seeded services; existing stacks may have changed them.
    run_check(
        cfg=cfg,
        media_dir=media_dir,
        wait=True,
        user=admin_user,
        qb_password=final_password if qb_seeded else "",
        pbh_token=final_password if pbh_seeded else "",
    )


def cmd_check(env_file: Path) -> None:
    cfg = load_config(env_file)
    media_dir = resolve_path(cfg.get("MEDIA_DIR", "./media"), env_file.parent)
    run_check(cfg=cfg, media_dir=media_dir, wait=False)


def main() -> None:
    parser = argparse.ArgumentParser(description="Bootstrap and health-check ani-stack.")
    parser.add_argument(
        "--env-file",
        type=Path,
        default=None,
        help="Path to runtime .env file (default: .env next to setup.py)",
    )
    subparsers = parser.add_subparsers(dest="command")
    check_parser = subparsers.add_parser("check", help="Check hardlinks and service reachability")
    check_parser.add_argument(
        "--env-file",
        dest="sub_env_file",
        type=Path,
        default=None,
        help="Path to runtime .env file (default: .env next to setup.py)",
    )
    args = parser.parse_args()

    selected_env = getattr(args, "sub_env_file", None) or args.env_file or DEFAULT_ENV_FILE
    env_file = selected_env.expanduser().resolve()

    if args.command == "check":
        cmd_check(env_file)
    else:
        cmd_setup(env_file)


if __name__ == "__main__":
    main()
