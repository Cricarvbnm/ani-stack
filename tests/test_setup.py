"""Unit tests for setup.py (Python 3.8+ stdlib only)."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import socket
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import setup  # noqa: E402


class TestEnvHelpers(unittest.TestCase):
    def test_format_and_parse_env_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            raw_values = {
                "SIMPLE": "value",
                "WITH_SPACE": "/path/with space/media",
                "WITH_HASH": "abc#123",
                "WITH_QUOTE": 'say "hi"',
                "WITH_BACKSLASH": r"a\b",
                "EMPTY": "",
            }
            lines = ["# comment line", ""]
            for k, v in raw_values.items():
                lines.append(f"{k}={setup.format_env_value(v)}")
            lines.append("SINGLE_QUOTED='hello world'")
            env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

            parsed = setup.parse_env_file(env_path)
            for k, v in raw_values.items():
                self.assertEqual(parsed[k], v)
            self.assertEqual(parsed["SINGLE_QUOTED"], "hello world")

    def test_parse_missing_env_file_returns_empty_dict(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(setup.parse_env_file(Path(tmp) / "missing.env"), {})

    def test_normalize_and_resolve_path(self) -> None:
        expanded = setup.normalize_input_path("~/anime")
        self.assertEqual(expanded, str(Path("~/anime").expanduser()))
        self.assertEqual(setup.normalize_input_path("./media"), "./media")

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            self.assertEqual(setup.resolve_path("./media", base), (base / "media").resolve())
            abs_dir = base / "abs"
            self.assertEqual(setup.resolve_path(str(abs_dir), base), abs_dir.resolve())

    def test_write_env_from_example_and_load_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            example = base / ".env.example"
            target = base / "sub" / ".env"
            example.write_text(
                "# header\nMEDIA_DIR=./media\nPUID=1000\nCUSTOM=default\n",
                encoding="utf-8",
            )
            with mock.patch.object(setup, "ENV_EXAMPLE", example):
                setup.write_env_from_example(
                    target,
                    {"MEDIA_DIR": "/mnt/my media", "EXTRA": "1"},
                )
                text = target.read_text(encoding="utf-8")
                self.assertIn("# header", text)
                self.assertIn('MEDIA_DIR="/mnt/my media"', text)
                self.assertIn("PUID=1000", text)
                self.assertIn("EXTRA=1", text)

                cfg = setup.load_config(target, env={})
                self.assertEqual(cfg["MEDIA_DIR"], "/mnt/my media")
                self.assertEqual(cfg["PUID"], "1000")
                self.assertEqual(cfg["CUSTOM"], "default")
                self.assertEqual(cfg["EXTRA"], "1")
                self.assertEqual(cfg["ADMIN_USER"], "admin")
                self.assertEqual(cfg["ADMIN_PASSWORD"], "")

    def test_load_config_unified_precedence_and_whitelist(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            example = base / ".env.example"
            target = base / ".env"
            example.write_text(
                "MEDIA_DIR=./media\nQB_PORT=8080\n",
                encoding="utf-8",
            )
            target.write_text(
                "QB_PORT=18080\nADMIN_USER=from-file\nADMIN_PASSWORD=file-pw\n",
                encoding="utf-8",
            )
            with mock.patch.object(setup, "ENV_EXAMPLE", example):
                cfg = setup.load_config(
                    target,
                    env={
                        "QB_PORT": "28080",
                        "MEDIA_DIR": "",
                        "ADMIN_USER": "from-env",
                        "ADMIN_PASSWORD": "env-pw",
                        "UNRELATED_HOST_VAR": "should-ignore",
                    },
                )
                self.assertEqual(cfg["QB_PORT"], "28080")
                self.assertEqual(cfg["MEDIA_DIR"], "./media")
                self.assertEqual(cfg["ADMIN_USER"], "from-env")
                self.assertEqual(cfg["ADMIN_PASSWORD"], "env-pw")
                self.assertNotIn("UNRELATED_HOST_VAR", cfg)

                # Empty string in os.environ must not wipe non-empty .env values.
                cfg_empty_env = setup.load_config(
                    target,
                    env={"QB_PORT": "", "ADMIN_PASSWORD": "", "ADMIN_USER": "   "},
                )
                self.assertEqual(cfg_empty_env["QB_PORT"], "18080")
                self.assertEqual(cfg_empty_env["ADMIN_PASSWORD"], "file-pw")
                self.assertEqual(cfg_empty_env["ADMIN_USER"], "admin")


class TestCredentialsAndYamlPatch(unittest.TestCase):
    def test_qb_pbkdf2_format_and_verification(self) -> None:
        encoded = setup.qb_pbkdf2("s3cr3t-pass")
        self.assertTrue(encoded.startswith("@ByteArray("))
        self.assertTrue(encoded.endswith(")"))
        inner = encoded[len("@ByteArray(") : -1]
        salt_b64, dk_b64 = inner.split(":", 1)
        salt = base64.b64decode(salt_b64)
        dk = base64.b64decode(dk_b64)
        expected = hashlib.pbkdf2_hmac("sha512", b"s3cr3t-pass", salt, 100000, dklen=64)
        self.assertEqual(dk, expected)

    def test_qb_api_key_format(self) -> None:
        key = setup.qb_api_key()
        self.assertTrue(key.startswith("qbt_"))
        self.assertEqual(len(key), 32)

    def test_patch_yaml_section_updates_appends_and_preserves_siblings(self) -> None:
        src = (
            "# top comment\n"
            "server:\n"
            "  # keep this comment\n"
            "  http: 9898\n"
            '  prefix: "http://127.0.0.1:9898"\n'
            "logger:\n"
            "  level: INFO\n"
        )
        patched = setup.patch_yaml_section(
            src,
            "server",
            {"http": "9999", "token": '"tok"'},
        )
        self.assertIn("# top comment", patched)
        self.assertIn("  # keep this comment", patched)
        self.assertIn("  http: 9999", patched)
        self.assertIn('  prefix: "http://127.0.0.1:9898"', patched)
        self.assertIn('  token: "tok"', patched)
        self.assertIn("logger:\n  level: INFO", patched)

    def test_patch_yaml_section_missing_exits(self) -> None:
        with self.assertRaises(SystemExit):
            setup.patch_yaml_section("other:\n  a: 1\n", "server", {"http": "9898"})


class TestSeeding(unittest.TestCase):
    def test_needs_credential_seed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir = Path(tmp) / "config"
            self.assertTrue(setup.needs_credential_seed(cfg_dir))
            for rel in (setup.QB_CONF_REL, setup.PBH_CONF_REL, setup.ANIRSS_CONF_REL):
                path = cfg_dir / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("ok", encoding="utf-8")
            self.assertFalse(setup.needs_credential_seed(cfg_dir))

    def test_seed_qb_anirss_jellyfin_and_seed_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir = Path(tmp) / "config"
            cfg = {"QB_PORT": "18080", "QB_BT_PORT": "16881", "JELLYFIN_PORT": "8096"}

            self.assertTrue(setup.seed_qb(cfg_dir, cfg, "admin", "pw123", "qbt_" + "a" * 28))
            self.assertFalse(setup.seed_qb(cfg_dir, cfg, "admin", "other", "qbt_" + "b" * 28))
            qb_text = (cfg_dir / setup.QB_CONF_REL).read_text(encoding="utf-8")
            self.assertIn("Session\\MultiConnectionsPerIp=false", qb_text)
            self.assertIn("Port=18080", qb_text)
            self.assertIn("APIKey=qbt_" + "a" * 28, qb_text)

            self.assertTrue(setup.seed_anirss(cfg_dir, cfg, "admin", "pw123", "qbt_" + "a" * 28))
            self.assertFalse(setup.seed_anirss(cfg_dir, cfg, "admin", "other", "qbt_" + "b" * 28))
            anirss_data = json.loads((cfg_dir / setup.ANIRSS_CONF_REL).read_text(encoding="utf-8"))
            self.assertEqual(anirss_data["downloadToolHost"], "http://127.0.0.1:18080")
            self.assertEqual(anirss_data["downloadToolUsername"], "")
            self.assertEqual(anirss_data["downloadToolPassword"], "qbt_" + "a" * 28)
            self.assertEqual(anirss_data["login"]["password"], hashlib.md5(b"pw123").hexdigest())

            # Default Jellyfin port (8096) does not write network.xml.
            self.assertFalse(setup.seed_jellyfin(cfg_dir, cfg))
            self.assertFalse((cfg_dir / setup.JF_NET_REL).exists())

            # Custom Jellyfin port writes minimal network.xml override.
            custom_cfg = dict(cfg, JELLYFIN_PORT="18096")
            self.assertTrue(setup.seed_jellyfin(cfg_dir, custom_cfg))
            net_xml = (cfg_dir / setup.JF_NET_REL).read_text(encoding="utf-8")
            self.assertIn("<InternalHttpPort>18096</InternalHttpPort>", net_xml)
            self.assertIn("<PublicHttpPort>18096</PublicHttpPort>", net_xml)

    def test_write_initial_credentials_mode_0600(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir = Path(tmp) / "config"
            cfg_dir.mkdir()
            cfg = {
                "QB_PORT": "8080",
                "PBH_PORT": "9898",
                "ANIRSS_PORT": "7789",
                "JELLYFIN_PORT": "8096",
            }
            setup.write_initial_credentials(cfg_dir, cfg, "alice", "pass123", "qbt_" + "x" * 28)
            creds = cfg_dir / "INITIAL_CREDENTIALS.txt"
            self.assertTrue(creds.is_file())
            mode = stat.S_IMODE(os.stat(creds).st_mode)
            self.assertEqual(mode, 0o600)
            content = creds.read_text(encoding="utf-8")
            self.assertIn("alice", content)
            self.assertIn("pass123", content)

    def test_seed_configs_does_not_overwrite_credentials_for_jellyfin_only_seed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir = Path(tmp) / "config"
            media_dir = Path(tmp) / "media"
            cfg = {
                "QB_PORT": "8080",
                "QB_BT_PORT": "6881",
                "PBH_PORT": "9898",
                "ANIRSS_PORT": "7789",
                "JELLYFIN_PORT": "8096",
            }
            with mock.patch.object(setup, "seed_pbh", return_value=True):
                qb_s, pbh_s, pw = setup.seed_configs("docker", cfg, cfg_dir, media_dir, "admin", "")
            self.assertTrue(qb_s)
            self.assertTrue(pbh_s)
            self.assertTrue(bool(pw))
            creds = cfg_dir / "INITIAL_CREDENTIALS.txt"
            original = creds.read_text(encoding="utf-8")

            # Simulate existing PBH config and changed Jellyfin port only.
            pbh_conf = cfg_dir / setup.PBH_CONF_REL
            pbh_conf.write_text("existing: true\n", encoding="utf-8")
            cfg_custom_jf = dict(cfg, JELLYFIN_PORT="18096")
            with mock.patch.object(setup, "seed_pbh", return_value=False):
                qb_s2, pbh_s2, _ = setup.seed_configs(
                    "docker", cfg_custom_jf, cfg_dir, media_dir, "admin", ""
                )
            self.assertFalse(qb_s2)
            self.assertFalse(pbh_s2)
            self.assertTrue((cfg_dir / setup.JF_NET_REL).is_file())
            self.assertEqual(creds.read_text(encoding="utf-8"), original)


class TestChecks(unittest.TestCase):
    def test_check_hardlink(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            media = Path(tmp) / "media"
            level, _ = setup.check_hardlink(media)
            self.assertEqual(level, "FAIL")

            (media / "downloads").mkdir(parents=True)
            (media / "anime").mkdir(parents=True)
            level, _ = setup.check_hardlink(media)
            self.assertEqual(level, "PASS")
            self.assertEqual(list((media / "downloads").iterdir()), [])
            self.assertEqual(list((media / "anime").iterdir()), [])

    def test_check_port_conflicts(self) -> None:
        with self.assertRaises(SystemExit):
            setup.check_port_conflicts({"QB_PORT": "not-a-port"})
        with self.assertRaises(SystemExit):
            setup.check_port_conflicts({"QB_PORT": "70000"})
        with self.assertRaises(SystemExit):
            setup.check_port_conflicts({"QB_PORT": "18080", "PBH_PORT": "18080"})

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            sock.listen(1)
            busy_port = sock.getsockname()[1]
            with self.assertRaises(SystemExit):
                setup.check_port_conflicts({"QB_PORT": str(busy_port)})

    def test_service_checks_with_mocked_http(self) -> None:
        with mock.patch.object(setup, "http_get", return_value=(200, "Healthy")):
            level, _ = setup.check_jellyfin("8096")
            self.assertEqual(level, "PASS")

        with mock.patch.object(setup, "http_get", return_value=(503, "Starting")):
            level, _ = setup.check_jellyfin("8096")
            self.assertEqual(level, "FAIL")

        with mock.patch.object(setup, "http_get", return_value=(302, "")):
            level, _ = setup.check_anirss("7789")
            self.assertEqual(level, "PASS")

        with mock.patch.object(setup, "http_get", return_value=(403, "")):
            level, _ = setup.check_qb("8080", "admin", "")
            self.assertEqual(level, "PASS")

        def fake_pbh_get(url: str, headers=None, timeout: int = 5):
            if url.endswith("/api/downloaders"):
                return 200, json.dumps({"data": [{"id": "d1", "name": "qBittorrent"}]})
            return 200, json.dumps({"data": {"lastStatus": "HEALTHY"}})

        with mock.patch.object(setup, "http_get", side_effect=fake_pbh_get):
            level, detail = setup.check_pbh("9898", "token123")
            self.assertEqual(level, "PASS")
            self.assertIn("HEALTHY", detail)


if __name__ == "__main__":
    unittest.main()
