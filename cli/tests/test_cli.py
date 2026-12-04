"""Comprehensive unit and local-HTTP integration tests for xb-ota CLI."""

from __future__ import annotations

import datetime
import email.parser
import email.policy
import hashlib
import http.server
import io
import json
import os
import plistlib
import socketserver
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from unittest import mock

CLI_DIR = Path(__file__).resolve().parents[1]
if str(CLI_DIR) not in sys.path:
    sys.path.insert(0, str(CLI_DIR))

from xb_ota import cli as cli_mod  # noqa: E402
from xb_ota.builder import build_export_options, write_export_options_plist  # noqa: E402
from xb_ota.client import OTAServerClient  # noqa: E402
from xb_ota.config import (  # noqa: E402
    AppConfig,
    AppsRegistry,
    load_apps_registry,
    parse_env_file,
    save_apps_registry,
)
from xb_ota.errors import AuditError, BuildVersionError, ConfigError, PreflightError, ServerError, redact_text  # noqa: E402
from xb_ota.ipa_audit import (  # noqa: E402
    AuditCheck,
    IPAAuditReport,
    audit_ipa,
    compute_sha256_and_size,
)
from xb_ota.keychain import (  # noqa: E402
    check_keychain,
    identity_matches_method,
    parse_provisioning_profile_dict,
)
from xb_ota.project import (  # noqa: E402
    compute_next_build_number,
    update_pbxproj_versions,
)


class MockOTAServer:
    """Real loopback HTTP server implementing Module A Admin API contract for testing."""

    def __init__(self, expected_token: str = "test-admin-secret-token-9999") -> None:
        self.expected_token = expected_token
        self.apps: Dict[str, Dict[str, Any]] = {
            "canary": {
                "slug": "canary",
                "display_name": "OTA 金丝雀测试",
                "bundle_id": "com.example.ota.canary",
                "team_id": "TEAMID1234",
                "audience": "family",
                "max_build_number": 3,
            }
        }
        self.all_requests: List[Tuple[str, str]] = []
        self.publish_requests: List[Dict[str, Any]] = []
        self.rollback_requests: List[Dict[str, Any]] = []
        self.register_requests: List[Dict[str, Any]] = []
        self._server: Optional[socketserver.TCPServer] = None
        self._thread: Optional[threading.Thread] = None
        self.base_url: str = ""

    def __enter__(self) -> "MockOTAServer":
        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _send_json(self, status: int, obj: Dict[str, Any]) -> None:
                data = json.dumps(obj).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _check_auth(self) -> bool:
                auth = self.headers.get("Authorization", "")
                if auth != f"Bearer {parent.expected_token}":
                    self._send_json(401, {"detail": "Unauthorized"})
                    return False
                return True

            def do_GET(self) -> None:
                parent.all_requests.append(("GET", self.path))
                if self.path == "/healthz":
                    self._send_json(200, {"status": "ok"})
                    return
                if self.path == "/api/v1/admin/apps":
                    if not self._check_auth():
                        return
                    self._send_json(200, {"apps": list(parent.apps.values())})
                    return
                self._send_json(404, {"detail": "Not found"})

            def do_POST(self) -> None:
                parent.all_requests.append(("POST", self.path))
                if not self._check_auth():
                    return
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length)

                if self.path == "/api/v1/admin/apps":
                    payload = json.loads(raw.decode("utf-8"))
                    parent.register_requests.append(payload)
                    slug = payload["slug"]
                    parent.apps[slug] = dict(payload, max_build_number=0)
                    self._send_json(
                        201,
                        {
                            "slug": slug,
                            "bundle_id": payload["bundle_id"],
                            "team_id": payload["team_id"],
                            "client_token": "super-secret-client-token-abc123",
                        },
                    )
                    return

                if self.path.startswith("/api/v1/admin/apps/") and self.path.endswith("/rollback"):
                    payload = json.loads(raw.decode("utf-8"))
                    slug = self.path.split("/")[4]
                    parent.rollback_requests.append({"slug": slug, **payload})
                    self._send_json(
                        200,
                        {
                            "slug": slug,
                            "current_release_id": payload.get("release_id") or f"rel_b{payload.get('build_number')}",
                            "build_number": payload.get("build_number", 1),
                        },
                    )
                    return

                if self.path == "/api/v1/admin/publish":
                    ctype = self.headers.get("Content-Type", "")
                    msg_bytes = f"Content-Type: {ctype}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8") + raw
                    msg = email.parser.BytesParser(policy=email.policy.default).parsebytes(msg_bytes)
                    fields: Dict[str, str] = {}
                    files: Dict[str, Dict[str, Any]] = {}
                    for part in msg.iter_parts():
                        name = part.get_param("name", header="content-disposition")
                        filename = part.get_filename()
                        payload_bytes = part.get_payload(decode=True) or b""
                        if filename:
                            files[str(name)] = {
                                "filename": filename,
                                "size": len(payload_bytes),
                                "sha256": hashlib.sha256(payload_bytes).hexdigest(),
                            }
                        elif name:
                            fields[str(name)] = payload_bytes.decode("utf-8")

                    parent.publish_requests.append({"fields": fields, "files": files})

                    # Enforce server SHA-256 check just like Module A
                    if files.get("ipa", {}).get("sha256") != fields.get("ipa_sha256"):
                        self._send_json(400, {"detail": "SHA-256 mismatch"})
                        return

                    slug = fields["slug"]
                    bnum = int(fields["build_number"])
                    if slug in parent.apps:
                        parent.apps[slug]["max_build_number"] = max(
                            parent.apps[slug].get("max_build_number", 0), bnum
                        )

                    self._send_json(
                        201,
                        {
                            "release_id": f"rel_test_b{bnum:04d}",
                            "slug": slug,
                            "version": fields["version"],
                            "build_number": bnum,
                            "ipa_sha256": fields["ipa_sha256"],
                            "portal_url": "https://openota.example.com/",
                            "install_url_public": "itms-services://?action=download-manifest&url=https%3A%2F%2Fopenota.example.com%2Fota%2Fm%2Fcanary%2Frel_test.plist",
                            "install_url_ipv6": "itms-services://?action=download-manifest&url=https%3A%2F%2Fota.example.com%3A20000%2Fota%2Fm%2Fcanary%2Frel_test.plist",
                            "notified": {"telegram": {"sent": True}},
                        },
                    )
                    return

                self._send_json(404, {"detail": "Not found"})

        class ReusableTCPServer(socketserver.TCPServer):
            allow_reuse_address = True

        self._server = ReusableTCPServer(("127.0.0.1", 0), Handler)
        port = self._server.server_address[1]
        self.base_url = f"http://127.0.0.1:{port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        if self._server:
            self._server.shutdown()
            self._server.server_close()


class TestConfigAndEnv(unittest.TestCase):
    def test_parse_env_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "ota.env"
            p.write_text(
                '# comment\n'
                'OTA_SERVER_URL="http://192.168.1.100:18796"\n'
                "export OTA_ADMIN_TOKEN='tok_123456'\n"
                "PLAIN_KEY=plain_val\n",
                encoding="utf-8",
            )
            parsed = parse_env_file(p)
            self.assertEqual(parsed["OTA_SERVER_URL"], "http://192.168.1.100:18796")
            self.assertEqual(parsed["OTA_ADMIN_TOKEN"], "tok_123456")
            self.assertEqual(parsed["PLAIN_KEY"], "plain_val")

    def test_parse_env_file_malformed_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "bad.env"
            p.write_text("NOT_A_KEY_VALUE_LINE\n", encoding="utf-8")
            with self.assertRaises(ConfigError):
                parse_env_file(p)

    def test_load_example_apps_registry(self) -> None:
        example_path = CLI_DIR / "apps.example.json"
        reg = load_apps_registry(example_path)
        self.assertIn("canary", reg.apps)
        self.assertIn("mygame", reg.apps)
        self.assertEqual(reg.apps["canary"].bundle_id, "com.example.ota.canary")
        self.assertEqual(reg.apps["canary"].team_id, "TEAMID1234")
        self.assertTrue(reg.apps["mygame"].embed_odr)
        self.assertIn("00008150-0000000000000001", reg.apps["canary"].required_udids)
        self.assertIn("00008150-0000000000000002", reg.apps["canary"].required_udids)

    def test_app_config_validation_rejects_bad_inputs(self) -> None:
        bad_slug = AppConfig(
            slug="Bad_Slug!",
            display_name="Bad",
            bundle_id="com.example.test",
            team_id="TEAMID1234",
            scheme="Test",
            project="/tmp/Test.xcodeproj",
        )
        with self.assertRaises(ConfigError):
            bad_slug.validate()

        bad_team = AppConfig(
            slug="good-slug",
            display_name="Good",
            bundle_id="com.example.test",
            team_id="short",
            scheme="Test",
            project="/tmp/Test.xcodeproj",
        )
        with self.assertRaises(ConfigError):
            bad_team.validate()

        bad_method = AppConfig(
            slug="good-slug",
            display_name="Good",
            bundle_id="com.example.test",
            team_id="TEAMID1234",
            scheme="Test",
            project="/tmp/Test.xcodeproj",
            method="enterprise",
        )
        with self.assertRaises(ConfigError):
            bad_method.validate()

    def test_save_apps_registry_sets_0600_permissions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dst = Path(tmp) / "apps.json"
            reg = AppsRegistry(
                schema_version=1,
                default_team_id="TEAMID1234",
                default_required_udids=["00008150-0000000000000001"],
                device_labels={},
                apps={
                    "demo": AppConfig(
                        slug="demo",
                        display_name="Demo",
                        bundle_id="com.example.demo",
                        team_id="TEAMID1234",
                        scheme="Demo",
                        project="/tmp/Demo.xcodeproj",
                    )
                },
            )
            save_apps_registry(reg, dst)
            mode = stat.S_IMODE(dst.stat().st_mode)
            self.assertEqual(mode, 0o600)
            reloaded = load_apps_registry(dst)
            self.assertEqual(reloaded.apps["demo"].bundle_id, "com.example.demo")

    def test_redact_text(self) -> None:
        out = redact_text("Bearer secretToken999 failed", ["secretToken999"])
        self.assertNotIn("secretToken999", out)
        self.assertIn("***REDACTED***", out)


class TestBuildVersionAndExportOptions(unittest.TestCase):
    def test_monotonic_build_guard(self) -> None:
        self.assertEqual(compute_next_build_number(local_build=1, server_max_build=0), 2)
        self.assertEqual(compute_next_build_number(local_build=1, server_max_build=5), 6)
        self.assertEqual(compute_next_build_number(local_build=8, server_max_build=3), 9)
        self.assertEqual(
            compute_next_build_number(local_build=1, server_max_build=0, requested_build=1),
            1,
        )
        self.assertEqual(
            compute_next_build_number(local_build=2, server_max_build=2, requested_build=5),
            5,
        )

    def test_monotonic_build_guard_rejects_regressions(self) -> None:
        with self.assertRaises(BuildVersionError):
            compute_next_build_number(local_build=1, server_max_build=2, requested_build=2)
        with self.assertRaises(BuildVersionError):
            compute_next_build_number(local_build=1, server_max_build=2, requested_build=1)
        with self.assertRaises(BuildVersionError):
            compute_next_build_number(local_build=5, server_max_build=0, requested_build=4)
        with self.assertRaises(BuildVersionError):
            compute_next_build_number(local_build=0, server_max_build=0, requested_build=0)

    def test_update_pbxproj_versions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "Demo.xcodeproj"
            proj.mkdir()
            pbx = proj / "project.pbxproj"
            pbx.write_text(
                "CURRENT_PROJECT_VERSION = 1;\nMARKETING_VERSION = 1.0.0;\n"
                "CURRENT_PROJECT_VERSION = 1;\nMARKETING_VERSION = 1.0.0;\n",
                encoding="utf-8",
            )
            changed = update_pbxproj_versions(proj, build_number=4, marketing_version="1.2.0")
            self.assertTrue(changed)
            text = pbx.read_text(encoding="utf-8")
            self.assertEqual(text.count("CURRENT_PROJECT_VERSION = 4;"), 2)
            self.assertEqual(text.count("MARKETING_VERSION = 1.2.0;"), 2)

    def test_export_options_plist_generation(self) -> None:
        opts = build_export_options(
            method="debugging",
            team_id="TEAMID1234",
            signing_style="automatic",
            embed_odr=True,
            strip_swift_symbols=True,
        )
        with tempfile.TemporaryDirectory() as tmp:
            p = write_export_options_plist(Path(tmp) / "ExportOptions.plist", opts)
            with p.open("rb") as fh:
                loaded = plistlib.load(fh)
            self.assertEqual(loaded["method"], "debugging")
            self.assertEqual(loaded["teamID"], "TEAMID1234")
            self.assertEqual(loaded["signingStyle"], "automatic")
            self.assertTrue(loaded["embedOnDemandResourcesAssetPacksInBundle"])
            self.assertTrue(loaded["stripSwiftSymbols"])


class TestKeychainAndProfiles(unittest.TestCase):
    def test_profile_matching_and_expiry(self) -> None:
        future = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None) + datetime.timedelta(days=120)
        past = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None) - datetime.timedelta(days=2)

        active = parse_provisioning_profile_dict(
            {
                "UUID": "uuid-1",
                "Name": "iOS Team Provisioning Profile: com.example.ota.canary",
                "TeamIdentifier": ["TEAMID1234"],
                "ExpirationDate": future,
                "ProvisionedDevices": ["UDID-A", "UDID-B"],
                "Entitlements": {
                    "application-identifier": "TEAMID1234.com.example.ota.canary",
                    "get-task-allow": True,
                },
            }
        )
        self.assertFalse(active.expired)
        self.assertTrue(active.matches_bundle_id("com.example.ota.canary"))
        self.assertFalse(active.matches_bundle_id("com.example.mygame"))
        self.assertGreater(active.days_remaining or 0, 100)

        wildcard = parse_provisioning_profile_dict(
            {
                "UUID": "uuid-2",
                "Name": "Wildcard",
                "TeamIdentifier": ["TEAMID1234"],
                "ExpirationDate": past,
                "ProvisionedDevices": ["UDID-A"],
                "Entitlements": {"application-identifier": "TEAMID1234.*"},
            }
        )
        self.assertTrue(wildcard.expired)
        self.assertTrue(wildcard.matches_bundle_id("anything.at.all"))

    def test_identity_matches_method(self) -> None:
        self.assertTrue(identity_matches_method("Apple Development: Alice (XYZ)", "debugging"))
        self.assertFalse(identity_matches_method("Apple Distribution: Alice (XYZ)", "debugging"))
        self.assertTrue(identity_matches_method("Apple Distribution: Alice (XYZ)", "release-testing"))
        self.assertFalse(identity_matches_method("Apple Development: Alice (XYZ)", "release-testing"))


class TestIPAAuditor(unittest.TestCase):
    def _create_synthetic_ipa(
        self,
        dest: Path,
        *,
        bundle_id: str = "com.example.ota.canary",
        version: str = "1.0.0",
        build: str = "2",
        include_profile: bool = True,
        bad_zip_entry: Optional[str] = None,
    ) -> Path:
        info = {
            "CFBundleIdentifier": bundle_id,
            "CFBundleShortVersionString": version,
            "CFBundleVersion": build,
            "CFBundleDisplayName": "金丝雀 OTA",
            "MinimumOSVersion": "16.0",
        }
        with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as zf:
            if bad_zip_entry:
                zf.writestr(bad_zip_entry, b"evil")
            zf.writestr("Payload/XBOTACanary.app/Info.plist", plistlib.dumps(info))
            if include_profile:
                zf.writestr("Payload/XBOTACanary.app/embedded.mobileprovision", b"FAKE-CMS")
        return dest

    def test_zip_slip_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ipa = self._create_synthetic_ipa(Path(tmp) / "evil.ipa", bad_zip_entry="../escape.txt")
            with self.assertRaises(AuditError) as ctx:
                audit_ipa(ipa, expected_bundle_id="com.example.ota.canary", expected_team_id="TEAMID1234")
            self.assertEqual(ctx.exception.code, "IPA_UNSAFE_ARCHIVE")

    def test_audit_ipa_pass_and_failure_gates(self) -> None:
        future = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None) + datetime.timedelta(days=200)
        past = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None) - datetime.timedelta(days=5)

        good_profile = {
            "UUID": "prof-uuid",
            "Name": "iOS Team Provisioning Profile: com.example.ota.canary",
            "TeamIdentifier": ["TEAMID1234"],
            "ExpirationDate": future,
            "ProvisionedDevices": [
                "00008150-0000000000000001",
                "00008150-0000000000000002",
            ],
            "Entitlements": {
                "application-identifier": "TEAMID1234.com.example.ota.canary",
                "com.apple.developer.team-identifier": "TEAMID1234",
                "get-task-allow": True,
            },
        }
        good_dv = {
            "returncode": 0,
            "authorities": ["Apple Development: Your Name (CERTID1234)"],
            "team_identifier": "TEAMID1234",
            "identifier": "com.example.ota.canary",
            "format": "app bundle",
            "signed_time": "2026-12-02",
            "raw_error": None,
        }
        good_ent = {
            "application-identifier": "TEAMID1234.com.example.ota.canary",
            "com.apple.developer.team-identifier": "TEAMID1234",
            "get-task-allow": True,
        }

        with tempfile.TemporaryDirectory() as tmp:
            ipa = self._create_synthetic_ipa(Path(tmp) / "good.ipa", build="2")

            with (
                mock.patch("xb_ota.ipa_audit.decode_mobileprovision_file", return_value=good_profile),
                mock.patch("xb_ota.ipa_audit._run_codesign_dv", return_value=good_dv),
                mock.patch("xb_ota.ipa_audit._run_codesign_verify", return_value=(True, "valid on disk")),
                mock.patch("xb_ota.ipa_audit._run_codesign_entitlements", return_value=good_ent),
            ):
                # 1. All green
                rep = audit_ipa(
                    ipa,
                    expected_bundle_id="com.example.ota.canary",
                    expected_team_id="TEAMID1234",
                    required_udids=["00008150-0000000000000001", "00008150-0000000000000002"],
                    min_build=2,
                    expected_method="debugging",
                )
                self.assertTrue(rep.ok)
                self.assertEqual(rep.missing_udids, [])

                # 2. Missing UDID fails
                rep_udid = audit_ipa(
                    ipa,
                    expected_bundle_id="com.example.ota.canary",
                    expected_team_id="TEAMID1234",
                    required_udids=["00008150-0000000000000001", "MISSING-UDID-999"],
                )
                self.assertFalse(rep_udid.ok)
                self.assertEqual(rep_udid.missing_udids, ["MISSING-UDID-999"])

                # 3. Wrong expected Bundle ID fails
                rep_bid = audit_ipa(
                    ipa,
                    expected_bundle_id="com.wrong.bundle",
                    expected_team_id="TEAMID1234",
                )
                self.assertFalse(rep_bid.ok)
                failed_names = {c.name for c in rep_bid.checks if not c.passed}
                self.assertIn("bundle_id_match", failed_names)
                self.assertIn("application_identifier_match", failed_names)

                # 4. Build regression fails
                rep_min = audit_ipa(
                    ipa,
                    expected_bundle_id="com.example.ota.canary",
                    expected_team_id="TEAMID1234",
                    min_build=5,
                )
                self.assertFalse(rep_min.ok)
                self.assertIn("build_number_monotonic", {c.name for c in rep_min.checks if not c.passed})

                # 5. Method mismatch fails (debugging IPA audited as release-testing)
                rep_meth = audit_ipa(
                    ipa,
                    expected_bundle_id="com.example.ota.canary",
                    expected_team_id="TEAMID1234",
                    expected_method="release-testing",
                )
                self.assertFalse(rep_meth.ok)
                self.assertIn("signing_method_consistent", {c.name for c in rep_meth.checks if not c.passed})

            # 6. Expired profile fails
            expired_profile = dict(good_profile, ExpirationDate=past)
            with (
                mock.patch("xb_ota.ipa_audit.decode_mobileprovision_file", return_value=expired_profile),
                mock.patch("xb_ota.ipa_audit._run_codesign_dv", return_value=good_dv),
                mock.patch("xb_ota.ipa_audit._run_codesign_verify", return_value=(True, "valid on disk")),
                mock.patch("xb_ota.ipa_audit._run_codesign_entitlements", return_value=good_ent),
            ):
                rep_exp = audit_ipa(
                    ipa,
                    expected_bundle_id="com.example.ota.canary",
                    expected_team_id="TEAMID1234",
                )
                self.assertFalse(rep_exp.ok)
                self.assertTrue(rep_exp.profile_expired)
                self.assertIn("profile_valid_not_expired", {c.name for c in rep_exp.checks if not c.passed})


class TestStreamingClientAndCLIEndToEnd(unittest.TestCase):
    def test_streaming_multipart_upload_and_failover(self) -> None:
        with MockOTAServer() as srv, tempfile.TemporaryDirectory() as tmp:
            # 1.5 MB synthetic IPA to exercise multi-chunk streaming
            ipa_path = Path(tmp) / "large.ipa"
            ipa_path.write_bytes(os.urandom(1_500_000))
            expected_sha, expected_size = compute_sha256_and_size(ipa_path)

            icon_path = Path(tmp) / "icon-57.png"
            icon_path.write_bytes(b"\x89PNG\r\n\x1a\nFAKEICON")

            # First URL intentionally unreachable to test automatic failover to second URL
            client = OTAServerClient(
                ["http://127.0.0.1:1", srv.base_url],
                srv.expected_token,
                timeout=3.0,
            )
            active = client.resolve_active_url()
            self.assertEqual(active, srv.base_url)

            resp = client.publish_release(
                fields={
                    "slug": "canary",
                    "version": "1.0.0",
                    "build_number": "4",
                    "channel": "stable",
                    "signing_method": "debugging",
                    "signing_identity": "Apple Development: Test",
                    "bundle_id": "com.example.ota.canary",
                    "team_id": "TEAMID1234",
                    "provisioned_devices_json": '["UDID-1"]',
                    "profile_expires_at": "2027-06-30T00:00:00Z",
                    "ipa_sha256": expected_sha,
                    "release_notes": "测试流式大包上传",
                    "git_commit": "abc1234",
                },
                files={"ipa": ipa_path, "icon_57": icon_path},
            )
            self.assertEqual(resp["release_id"], "rel_test_b0004")
            self.assertEqual(len(srv.publish_requests), 1)
            rec = srv.publish_requests[0]
            self.assertEqual(rec["files"]["ipa"]["size"], expected_size)
            self.assertEqual(rec["files"]["ipa"]["sha256"], expected_sha)
            self.assertEqual(rec["fields"]["release_notes"], "测试流式大包上传")
            self.assertIn("icon_57", rec["files"])

    def test_cli_apps_register_anti_drift_and_secret_protection(self) -> None:
        with MockOTAServer() as srv, tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "apps.json"
            tok_file = Path(tmp) / "newapp-token"
            env_file = Path(tmp) / "ota.env"
            env_file.write_text(
                f"OTA_SERVER_URL={srv.base_url}\nOTA_ADMIN_TOKEN={srv.expected_token}\n",
                encoding="utf-8",
            )

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli_mod.main(
                    [
                        "apps",
                        "register",
                        "--config",
                        str(cfg_path),
                        "--env-file",
                        str(env_file),
                        "--slug",
                        "newapp",
                        "--display-name",
                        "新应用",
                        "--bundle-id",
                        "com.example.newapp",
                        "--team-id",
                        "TEAMID1234",
                        "--project",
                        "/tmp/NewApp.xcodeproj",
                        "--scheme",
                        "NewApp",
                        "--client-token-file",
                        str(tok_file),
                        "--sync-remote",
                        "--json",
                    ]
                )
            self.assertEqual(rc, 0)
            stdout_text = buf.getvalue()
            # Crucial security check: raw client_token MUST NOT appear in CLI stdout!
            self.assertNotIn("super-secret-client-token-abc123", stdout_text)
            payload = json.loads(stdout_text)
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["client_token_saved_to"], str(tok_file))
            self.assertEqual(tok_file.read_text(encoding="utf-8").strip(), "super-secret-client-token-abc123")
            self.assertEqual(stat.S_IMODE(tok_file.stat().st_mode), 0o600)

            # Attempting to drift bundle_id on same slug must fail without --allow-destructive-override
            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                rc2 = cli_mod.main(
                    [
                        "apps",
                        "register",
                        "--config",
                        str(cfg_path),
                        "--env-file",
                        str(env_file),
                        "--slug",
                        "newapp",
                        "--display-name",
                        "新应用",
                        "--bundle-id",
                        "com.example.DRIFTED",
                        "--team-id",
                        "TEAMID1234",
                        "--project",
                        "/tmp/NewApp.xcodeproj",
                        "--scheme",
                        "NewApp",
                        "--json",
                    ]
                )
            self.assertEqual(rc2, 1)
            err_json = json.loads(buf2.getvalue())
            self.assertEqual(err_json["error"]["code"], "APP_IDENTITY_DRIFT")

    def test_cli_rollback_and_publish_abort_on_audit_failure(self) -> None:
        with MockOTAServer() as srv, tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "Canary.xcodeproj"
            proj.mkdir()
            (proj / "project.pbxproj").write_text(
                "CURRENT_PROJECT_VERSION = 1;\nMARKETING_VERSION = 1.0.0;\n",
                encoding="utf-8",
            )
            cfg_path = Path(tmp) / "apps.json"
            reg = AppsRegistry(
                schema_version=1,
                default_team_id="TEAMID1234",
                default_required_udids=["00008150-0000000000000001"],
                device_labels={},
                apps={
                    "canary": AppConfig(
                        slug="canary",
                        display_name="OTA 金丝雀测试",
                        bundle_id="com.example.ota.canary",
                        team_id="TEAMID1234",
                        scheme="XBOTACanary",
                        project=str(proj),
                        required_udids=["00008150-0000000000000001"],
                    )
                },
            )
            save_apps_registry(reg, cfg_path)
            env_file = Path(tmp) / "ota.env"
            env_file.write_text(
                f"OTA_SERVER_URL={srv.base_url}\nOTA_ADMIN_TOKEN={srv.expected_token}\n",
                encoding="utf-8",
            )

            # Test rollback
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli_mod.main(
                    [
                        "rollback",
                        "canary",
                        "--to-build",
                        "2",
                        "--config",
                        str(cfg_path),
                        "--env-file",
                        str(env_file),
                        "--json",
                    ]
                )
            self.assertEqual(rc, 0)
            rb_out = json.loads(buf.getvalue())
            self.assertTrue(rb_out["ok"])
            self.assertEqual(srv.rollback_requests[0]["build_number"], 2)

            # Test release MUST ABORT upload if post-build audit fails
            fake_ipa = Path(tmp) / "fake.ipa"
            fake_ipa.write_bytes(b"PK\x03\x04FAKE")
            fake_plist = Path(tmp) / "ExportOptions.plist"
            fake_plist.write_bytes(b"")

            fake_build = mock.MagicMock(
                ipa_path=fake_ipa,
                export_options_path=fake_plist,
                archive_duration_sec=1.0,
                export_duration_sec=0.5,
            )
            failing_audit = IPAAuditReport(
                ok=False,
                ipa_path=str(fake_ipa),
                ipa_sha256="0" * 64,
                ipa_size_bytes=8,
                app_bundle_name="XBOTACanary.app",
                bundle_id="com.example.ota.canary",
                display_name="金丝雀",
                version="1.0.0",
                build_number=4,
                raw_build_version="4",
                minimum_os_version="16.0",
                team_id="TEAMID1234",
                signing_identity="Apple Development: Test",
                signing_authorities=["Apple Development: Test"],
                codesign_valid=True,
                entitlements_app_id="TEAMID1234.com.example.ota.canary",
                entitlements_team_id="TEAMID1234",
                get_task_allow=True,
                profile_name="Test",
                profile_uuid="u1",
                profile_team_ids=["TEAMID1234"],
                profile_expires_at="2027-06-30T00:00:00Z",
                profile_days_remaining=300,
                profile_expired=False,
                provisioned_devices=[],
                provisions_all_devices=False,
                missing_udids=["00008150-0000000000000001"],
                checks=[AuditCheck("required_udids_covered", False, "missing UDID")],
                warnings=[],
                icons={"icon_57": None, "icon_512": None},
            )

            buf3 = io.StringIO()
            with (
                mock.patch("xb_ota.cli.verify_signing_preflight", return_value={"selected_identity": {"name": "Test"}, "warnings": []}),
                mock.patch("xb_ota.cli.archive_and_export_ipa", return_value=fake_build),
                mock.patch("xb_ota.cli.audit_ipa", return_value=failing_audit),
                redirect_stdout(buf3),
            ):
                rc3 = cli_mod.main(
                    [
                        "release",
                        "canary",
                        "--notes",
                        "should fail audit",
                        "--config",
                        str(cfg_path),
                        "--env-file",
                        str(env_file),
                        "--json",
                    ]
                )

            self.assertEqual(rc3, 1)
            err3 = json.loads(buf3.getvalue())
            self.assertEqual(err3["error"]["code"], "IPA_AUDIT_ERROR")
            # Zero uploads attempted!
            self.assertEqual(len(srv.publish_requests), 0)
            # project.pbxproj NOT mutated!
            self.assertIn("CURRENT_PROJECT_VERSION = 1;", (proj / "project.pbxproj").read_text(encoding="utf-8"))

    def test_keychain_unlock_never_exposes_password_in_argv(self) -> None:
        """DEFECT-B-001 regression: unlock password must go via `security -i` stdin, never argv."""
        secret_pw = 'My"Super\\Secret$Pass 123'
        with tempfile.TemporaryDirectory() as tmp:
            fake_kc = Path(tmp) / "login.keychain-db"
            fake_kc.write_bytes(b"placeholder")

            recorded_calls: List[Tuple[List[str], Optional[str]]] = []

            def fake_run(cmd: List[str], **kwargs: Any) -> subprocess.CompletedProcess:
                recorded_calls.append((list(cmd), kwargs.get("input")))
                if cmd == ["security", "-i"]:
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                return subprocess.CompletedProcess(
                    cmd, 0, stdout="", stderr=f'Keychain "{fake_kc}" no-timeout\n'
                )

            with mock.patch("xb_ota.keychain.subprocess.run", side_effect=fake_run):
                info = check_keychain(fake_kc, unlock_password=secret_pw)

            self.assertTrue(info["accessible"])
            self.assertTrue(info["unlocked_by_cli"])

            # Verify secret_pw NEVER appears in ANY subprocess argv!
            for argv, _ in recorded_calls:
                for arg in argv:
                    self.assertNotIn(secret_pw, arg)
                    self.assertNotEqual(arg, "unlock-keychain")

            interactive_calls = [(argv, stdin) for argv, stdin in recorded_calls if argv == ["security", "-i"]]
            self.assertEqual(len(interactive_calls), 1)
            stdin_sent = interactive_calls[0][1] or ""
            self.assertIn('unlock-keychain -p "My\\"Super\\\\Secret$Pass 123"', stdin_sent)
            self.assertTrue(stdin_sent.endswith("\n"))

            # Verify stderr error redacts password
            def fake_fail(cmd: List[str], **kwargs: Any) -> subprocess.CompletedProcess:
                if cmd == ["security", "-i"]:
                    return subprocess.CompletedProcess(
                        cmd, 51, stdout="", stderr=f"bad passphrase {secret_pw}\n"
                    )
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            with mock.patch("xb_ota.keychain.subprocess.run", side_effect=fake_fail):
                with self.assertRaises(PreflightError) as ctx:
                    check_keychain(fake_kc, unlock_password=secret_pw)
                self.assertNotIn(secret_pw, str(ctx.exception))
                self.assertIn("***REDACTED***", str(ctx.exception))

            # Verify newline command injection in password is rejected before any subprocess call
            with mock.patch("xb_ota.keychain.subprocess.run") as mock_run:
                with self.assertRaises(PreflightError) as ctx2:
                    check_keychain(fake_kc, unlock_password="pass\ndelete-keychain")
                self.assertEqual(ctx2.exception.code, "INVALID_KEYCHAIN_INPUT")
                self.assertEqual(mock_run.call_count, 0)

    def test_keychain_unlock_real_temp_keychain_via_stdin(self) -> None:
        """End-to-end macOS test using throwaway temp keychain (does not touch login keychain)."""
        if sys.platform != "darwin":
            self.skipTest("macOS security tool required")
        with tempfile.TemporaryDirectory() as tmp:
            kc = Path(tmp) / "ephemeral.keychain-db"
            pw = 'Temp"Key\\Pass$42'
            esc_pw = pw.replace("\\", "\\\\").replace('"', '\\"')
            esc_kc = str(kc).replace("\\", "\\\\").replace('"', '\\"')
            setup = subprocess.run(
                ["security", "-i"],
                input=f'create-keychain -p "{esc_pw}" "{esc_kc}"\nlock-keychain "{esc_kc}"\n',
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(setup.returncode, 0, setup.stderr)

            # Wrong password must raise PreflightError without leaking password
            with self.assertRaises(PreflightError) as bad_ctx:
                check_keychain(kc, unlock_password="WrongPassword123")
            self.assertNotIn("WrongPassword123", str(bad_ctx.exception))

            # Right password unlocks cleanly via stdin
            res = check_keychain(kc, unlock_password=pw)
            self.assertTrue(res["accessible"])
            self.assertTrue(res["unlocked_by_cli"])

    def test_rollback_rejects_invalid_slug_release_id_and_build_with_zero_http_calls(self) -> None:
        """DEFECT-B-002 regression: path injection and bad rollback inputs fail locally with 0 HTTP calls."""
        with MockOTAServer() as srv, tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / "ota.env"
            env_file.write_text(
                f"OTA_SERVER_URL={srv.base_url}\nOTA_ADMIN_TOKEN={srv.expected_token}\n",
                encoding="utf-8",
            )

            # 1. CLI rollback with path traversal slug "../evil"
            buf1 = io.StringIO()
            with redirect_stdout(buf1):
                rc1 = cli_mod.main(
                    [
                        "rollback",
                        "../evil",
                        "--to-build",
                        "1",
                        "--env-file",
                        str(env_file),
                        "--json",
                    ]
                )
            self.assertEqual(rc1, 1)
            self.assertEqual(json.loads(buf1.getvalue())["error"]["code"], "INVALID_SLUG")
            self.assertEqual(len(srv.all_requests), 0)

            # 2. CLI rollback with invalid release_id containing path traversal
            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                rc2 = cli_mod.main(
                    [
                        "rollback",
                        "canary",
                        "--to-release",
                        "../evil/rel",
                        "--env-file",
                        str(env_file),
                        "--json",
                    ]
                )
            self.assertEqual(rc2, 1)
            self.assertEqual(json.loads(buf2.getvalue())["error"]["code"], "INVALID_RELEASE_ID")
            self.assertEqual(len(srv.all_requests), 0)

            # 3. CLI rollback with build_number <= 0
            buf3 = io.StringIO()
            with redirect_stdout(buf3):
                rc3 = cli_mod.main(
                    [
                        "rollback",
                        "canary",
                        "--to-build",
                        "0",
                        "--env-file",
                        str(env_file),
                        "--json",
                    ]
                )
            self.assertEqual(rc3, 1)
            self.assertEqual(json.loads(buf3.getvalue())["error"]["code"], "INVALID_BUILD_NUMBER")
            self.assertEqual(len(srv.all_requests), 0)

            # 4. Direct OTAServerClient.rollback_app validation (defense-in-depth)
            client = OTAServerClient([srv.base_url], srv.expected_token)
            with self.assertRaises(ConfigError) as c1:
                client.rollback_app("../evil", build_number=1)
            self.assertEqual(c1.exception.code, "INVALID_SLUG")

            with self.assertRaises(ConfigError) as c2:
                client.rollback_app("canary", release_id="abc")
            self.assertEqual(c2.exception.code, "INVALID_RELEASE_ID")

            with self.assertRaises(ConfigError) as c3:
                client.rollback_app("canary", build_number=-3)
            self.assertEqual(c3.exception.code, "INVALID_BUILD_NUMBER")

            self.assertEqual(len(srv.all_requests), 0)


if __name__ == "__main__":
    unittest.main()
