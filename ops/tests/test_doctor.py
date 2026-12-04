"""Unit tests for ops/xb-ota-doctor.py, ops/xb-ota-rollback.py, and LaunchAgent plist.

Uses Python 3.9+ stdlib unittest only.
Run with:
    python3 -m unittest discover -s ops/tests -v
"""

from __future__ import annotations

import datetime
import http.server
import importlib.util
import io
import json
import plistlib
import socket
import ssl
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from unittest import mock

OPS_DIR = Path(__file__).resolve().parent.parent
DOCTOR_PATH = OPS_DIR / "xb-ota-doctor.py"
ROLLBACK_PATH = OPS_DIR / "xb-ota-rollback.py"
PLIST_PATH = OPS_DIR / "com.example.xb-ota-watchdog.plist"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


doctor = _load_module("xb_ota_doctor", DOCTOR_PATH)
rollback = _load_module("xb_ota_rollback", ROLLBACK_PATH)

FIXED_NOW = datetime.datetime(2026, 12, 2, 6, 0, 0, tzinfo=datetime.timezone.utc)
OWNER_UDID = "00008150-0000000000000001"
FAMILY_UDID = "00008150-0000000000000002"


def _make_profile_plist_bytes(
    *,
    name: str,
    uuid: str,
    bundle_id: str,
    team_id: str = "TEAMID1234",
    days_from_now: int = 200,
    devices: Optional[List[str]] = None,
    platforms: Optional[List[str]] = None,
    get_task_allow: bool = True,
    provisions_all: bool = False,
) -> bytes:
    exp = FIXED_NOW + datetime.timedelta(days=days_from_now, hours=1)
    created = FIXED_NOW - datetime.timedelta(days=10)
    data: Dict[str, Any] = {
        "Name": name,
        "UUID": uuid,
        "TeamIdentifier": [team_id],
        "TeamName": "Your Name",
        "Platform": platforms if platforms is not None else ["iOS"],
        "CreationDate": created.replace(tzinfo=None),
        "ExpirationDate": exp.replace(tzinfo=None),
        "Entitlements": {
            "application-identifier": f"{team_id}.{bundle_id}",
            "get-task-allow": get_task_allow,
        },
    }
    if devices is not None:
        data["ProvisionedDevices"] = devices
    if provisions_all:
        data["ProvisionsAllDevices"] = True
    return plistlib.dumps(data, fmt=plistlib.FMT_XML)


class TestThresholdClassification(unittest.TestCase):
    def test_default_thresholds_boundaries(self) -> None:
        self.assertEqual(doctor.classify_expiry(31), "ok")
        self.assertEqual(doctor.classify_expiry(30), "warn_30d")
        self.assertEqual(doctor.classify_expiry(15), "warn_30d")
        self.assertEqual(doctor.classify_expiry(14), "warn_14d")
        self.assertEqual(doctor.classify_expiry(8), "warn_14d")
        self.assertEqual(doctor.classify_expiry(7), "critical_7d")
        self.assertEqual(doctor.classify_expiry(0), "critical_7d")
        self.assertEqual(doctor.classify_expiry(-1), "expired")
        self.assertEqual(doctor.classify_expiry(-360), "expired")

    def test_custom_thresholds(self) -> None:
        self.assertEqual(doctor.classify_expiry(45, warn_days=45, critical_days=10), "warn_30d")
        self.assertEqual(doctor.classify_expiry(46, warn_days=45, critical_days=10), "ok")
        self.assertEqual(doctor.classify_expiry(10, warn_days=45, critical_days=10), "critical_7d")
        self.assertEqual(doctor.classify_expiry(12, warn_days=45, warn_soon_days=14, critical_days=10), "warn_14d")

    def test_exit_codes(self) -> None:
        self.assertEqual(doctor.severity_to_exit_code("ok"), 0)
        self.assertEqual(doctor.severity_to_exit_code("warning"), 10)
        self.assertEqual(doctor.severity_to_exit_code("critical"), 20)


class TestKeychainCertificateInspection(unittest.TestCase):
    def test_parses_matching_sha1_among_multiple_certs(self) -> None:
        sha1_old = "1111111111111111111111111111111111111111"
        sha1_cur = "0123456789ABCDEF0123456789ABCDEF01234567"
        cn = "Apple Development: Your Name (CERTID1234)"

        def fake_run(cmd, *, input_bytes=None, timeout=15.0):
            if cmd[:2] == ["security", "find-identity"]:
                out = f'  1) {sha1_cur} "{cn}"\n     1 valid identities found\n'.encode()
                return 0, out, b""
            if cmd[:2] == ["security", "find-certificate"]:
                out = (
                    "-----BEGIN CERTIFICATE-----\nOLD_CERT\n-----END CERTIFICATE-----\n"
                    "-----BEGIN CERTIFICATE-----\nNEW_CERT\n-----END CERTIFICATE-----\n"
                ).encode()
                return 0, out, b""
            if cmd[0] == "openssl":
                if b"OLD_CERT" in (input_bytes or b""):
                    out = (
                        f"subject= /CN={cn}/OU=TEAMID1234/O=Your Name/C=US\n"
                        "issuer= /CN=Apple Worldwide Developer Relations Certification Authority\n"
                        "notBefore=Sep 10 16:34:58 2024 GMT\n"
                        "notAfter=Sep 10 16:34:57 2025 GMT\n"
                        "SHA1 Fingerprint=11:11:11:11:11:11:11:11:11:11:11:11:11:11:11:11:11:11:11:11\n"
                    ).encode()
                    return 0, out, b""
                out = (
                    f"subject= /UID=USERID1234/CN={cn}/OU=TEAMID1234/O=Your Name/C=US\n"
                    "issuer= /CN=Apple Worldwide Developer Relations Certification Authority/OU=G3/O=Apple Inc./C=US\n"
                    "notBefore=Sep 10 16:34:58 2026 GMT\n"
                    "notAfter=Sep 10 16:34:57 2027 GMT\n"
                    "SHA1 Fingerprint=01:23:45:67:89:AB:CD:EF:01:23:45:67:89:AB:CD:EF:01:23:45:67\n"
                ).encode()
                return 0, out, b""
            raise AssertionError(f"Unexpected cmd: {cmd}")

        res = doctor.inspect_keychain_certificates(now=FIXED_NOW, run_cmd=fake_run)
        self.assertTrue(res["keychain_accessible"])
        self.assertTrue(res["team_identity_present"])
        self.assertEqual(len(res["items"]), 1)
        cert = res["items"][0]
        self.assertEqual(cert["sha1"], sha1_cur)
        self.assertEqual(cert["team_ou"], "TEAMID1234")
        self.assertEqual(cert["status"], "ok")
        self.assertEqual(cert["days_remaining"], 282)
        self.assertNotEqual(cert["sha1"], sha1_old)

    def test_locked_keychain_triggers_critical(self) -> None:
        def fake_run(cmd, *, input_bytes=None, timeout=15.0):
            return 36, b"", b"security: SecKeychainSearchCopyNext: User interaction is not allowed."

        certs = doctor.inspect_keychain_certificates(now=FIXED_NOW, run_cmd=fake_run)
        self.assertFalse(certs["keychain_accessible"])
        self.assertIn("Keychain locked", certs["error"])

        report = doctor.build_health_report(
            certs_section=certs,
            profiles_section={"search_dirs": [], "total": 0, "ios_ota_count": 0, "active_ios_ota_count": 0, "missing_family_udid_count": 0, "expired_count": 0, "parse_errors": [], "items": []},
            apps_validation={"config_path": None, "checked": False, "error": None, "items": []},
            tls_section={"skipped": True, "items": []},
            services_section={"skipped": True, "items": []},
            now=FIXED_NOW,
        )
        self.assertEqual(report["overall_status"], "critical")
        self.assertEqual(report["exit_code"], 20)

    def test_expiring_cert_7d_triggers_critical(self) -> None:
        sha1 = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
        cn = "Apple Development: Expiring Soon"

        def fake_run(cmd, *, input_bytes=None, timeout=15.0):
            if cmd[:2] == ["security", "find-identity"]:
                return 0, f'  1) {sha1} "{cn}"\n'.encode(), b""
            if cmd[:2] == ["security", "find-certificate"]:
                return 0, b"-----BEGIN CERTIFICATE-----\nCERT\n-----END CERTIFICATE-----\n", b""
            out = (
                f"subject= /CN={cn}/OU=TEAMID1234/O=Test/C=US\n"
                "issuer= /CN=Apple WWDR\n"
                "notBefore=Dec 01 00:00:00 2025 GMT\n"
                "notAfter=Dec 07 12:00:00 2026 GMT\n"
                "SHA1 Fingerprint=AA:AA:AA:AA:AA:AA:AA:AA:AA:AA:AA:AA:AA:AA:AA:AA:AA:AA:AA:AA\n"
            ).encode()
            return 0, out, b""

        certs = doctor.inspect_keychain_certificates(now=FIXED_NOW, run_cmd=fake_run)
        self.assertEqual(certs["items"][0]["status"], "critical_7d")
        self.assertEqual(certs["items"][0]["days_remaining"], 5)


class TestProvisioningProfileInspection(unittest.TestCase):
    def test_detects_missing_family_udid_and_ignores_appstore_and_tvos(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            p_ok = Path(tmpdir) / "mygame.mobileprovision"
            p_missing = Path(tmpdir) / "brain.mobileprovision"
            p_store = Path(tmpdir) / "store.mobileprovision"
            p_tv = Path(tmpdir) / "tv.mobileprovision"
            for p in (p_ok, p_missing, p_store, p_tv):
                p.write_bytes(b"mock")

            payloads = {
                str(p_ok): _make_profile_plist_bytes(
                    name="iOS Team Provisioning Profile: com.example.mygame",
                    uuid="1111-ok",
                    bundle_id="com.example.mygame",
                    days_from_now=200,
                    devices=[OWNER_UDID, FAMILY_UDID],
                ),
                str(p_missing): _make_profile_plist_bytes(
                    name="iOS Team Provisioning Profile: com.example.brain",
                    uuid="2222-missing",
                    bundle_id="com.example.brain",
                    days_from_now=200,
                    devices=[OWNER_UDID],  # Missing Family-iPhone!
                ),
                str(p_store): _make_profile_plist_bytes(
                    name="iOS Team Store Provisioning Profile: com.example.mygame",
                    uuid="3333-store",
                    bundle_id="com.example.mygame",
                    days_from_now=200,
                    devices=None,
                    get_task_allow=False,
                ),
                str(p_tv): _make_profile_plist_bytes(
                    name="tvOS Team Provisioning Profile: com.example.tvsample",
                    uuid="4444-tv",
                    bundle_id="com.example.tvsample",
                    days_from_now=200,
                    devices=["TV-UDID-ONLY"],
                    platforms=["tvOS"],
                ),
            }

            def fake_run(cmd, *, input_bytes=None, timeout=15.0):
                assert cmd[:3] == ["security", "cms", "-D"]
                return 0, payloads[cmd[4]], b""

            profs = doctor.inspect_provisioning_profiles(
                profile_dirs=[tmpdir],
                now=FIXED_NOW,
                run_cmd=fake_run,
            )
            self.assertEqual(profs["total"], 4)
            self.assertEqual(profs["ios_ota_count"], 2)
            self.assertEqual(profs["missing_family_udid_count"], 1)

            by_uuid = {p["uuid"]: p for p in profs["items"]}
            self.assertTrue(by_uuid["1111-ok"]["covers_all_family_devices"])
            self.assertFalse(by_uuid["2222-missing"]["covers_all_family_devices"])
            self.assertEqual(by_uuid["2222-missing"]["missing_family_devices"][0]["udid"], FAMILY_UDID)
            self.assertEqual(by_uuid["3333-store"]["profile_type"], "app_store")
            self.assertFalse(by_uuid["3333-store"]["is_ios_ota_relevant"])
            self.assertEqual(by_uuid["4444-tv"]["profile_type"], "tvos")
            self.assertFalse(by_uuid["4444-tv"]["is_ios_ota_relevant"])

    def test_all_expired_profiles_triggers_critical(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            p_exp = Path(tmpdir) / "expired.mobileprovision"
            p_exp.write_bytes(b"mock")
            raw = _make_profile_plist_bytes(
                name="Expired Profile",
                uuid="9999-exp",
                bundle_id="com.example.ota.canary",
                days_from_now=-5,
                devices=[OWNER_UDID, FAMILY_UDID],
            )

            profs = doctor.inspect_provisioning_profiles(
                profile_dirs=[tmpdir],
                now=FIXED_NOW,
                run_cmd=lambda cmd, **kw: (0, raw, b""),
            )
            self.assertEqual(profs["expired_count"], 1)
            self.assertEqual(profs["active_ios_ota_count"], 0)
            self.assertEqual(profs["items"][0]["status"], "expired")

            report = doctor.build_health_report(
                certs_section={"keychain_accessible": True, "error": None, "expected_team_id": "TEAMID1234", "team_identity_present": True, "items": [{"name": "Cert", "team_ou": "TEAMID1234", "status": "ok", "days_remaining": 200}]},
                profiles_section=profs,
                apps_validation={"config_path": None, "checked": False, "error": None, "items": []},
                tls_section={"skipped": True, "items": []},
                services_section={"skipped": True, "items": []},
                now=FIXED_NOW,
            )
            self.assertEqual(report["overall_status"], "critical")
            self.assertEqual(report["exit_code"], 20)

    def test_check_apps_config_matches_exact_and_wildcard_and_flags_missing_udid(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            apps_file = Path(tmpdir) / "apps.json"
            apps_file.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "default_team_id": "TEAMID1234",
                        "default_required_udids": [OWNER_UDID, FAMILY_UDID],
                        "device_labels": {OWNER_UDID: "Owner-iPhone", FAMILY_UDID: "Family-iPhone"},
                        "apps": {
                            "mygame": {
                                "slug": "mygame",
                                "display_name": "示例游戏",
                                "bundle_id": "com.example.mygame",
                                "team_id": "TEAMID1234",
                                "audience": "family",
                            },
                            "canary": {
                                "slug": "canary",
                                "display_name": "OTA 金丝雀测试",
                                "bundle_id": "com.example.ota.canary",
                                "team_id": "TEAMID1234",
                                "audience": "family",
                            },
                            "brain": {
                                "slug": "brain",
                                "display_name": "Brain",
                                "bundle_id": "com.example.brain",
                                "team_id": "TEAMID1234",
                                "audience": "family",
                            },
                        },
                    }
                ),
                encoding="utf-8",
            )

            certs_section = {
                "keychain_accessible": True,
                "error": None,
                "expected_team_id": "TEAMID1234",
                "team_identity_present": True,
                "items": [{"name": "Dev", "team_ou": "TEAMID1234", "status": "ok", "days_remaining": 280}],
            }
            prof_items = [
                doctor.parse_mobileprovision_plist(
                    plistlib.loads(
                        _make_profile_plist_bytes(
                            name="Wildcard",
                            uuid="w1",
                            bundle_id="*",
                            days_from_now=300,
                            devices=[OWNER_UDID, FAMILY_UDID],
                        )
                    ),
                    file_path="/tmp/w1.mobileprovision",
                    family_devices=doctor.DEFAULT_FAMILY_DEVICES,
                    now=FIXED_NOW,
                ),
                doctor.parse_mobileprovision_plist(
                    plistlib.loads(
                        _make_profile_plist_bytes(
                            name="MyGame",
                            uuid="c1",
                            bundle_id="com.example.mygame",
                            days_from_now=340,
                            devices=[OWNER_UDID, FAMILY_UDID],
                        )
                    ),
                    file_path="/tmp/c1.mobileprovision",
                    family_devices=doctor.DEFAULT_FAMILY_DEVICES,
                    now=FIXED_NOW,
                ),
                doctor.parse_mobileprovision_plist(
                    plistlib.loads(
                        _make_profile_plist_bytes(
                            name="Brain",
                            uuid="b1",
                            bundle_id="com.example.brain",
                            days_from_now=320,
                            devices=[OWNER_UDID],  # Missing FamilyMember
                        )
                    ),
                    file_path="/tmp/b1.mobileprovision",
                    family_devices=doctor.DEFAULT_FAMILY_DEVICES,
                    now=FIXED_NOW,
                ),
            ]
            profiles_section = {"items": prof_items, "total": 3, "ios_ota_count": 3, "active_ios_ota_count": 3, "missing_family_udid_count": 1, "expired_count": 0}

            res = doctor.validate_apps_against_local_state(
                apps_file,
                certs_section=certs_section,
                profiles_section=profiles_section,
            )
            self.assertTrue(res["checked"])
            by_slug = {a["slug"]: a for a in res["items"]}
            self.assertEqual(by_slug["mygame"]["status"], "ok")
            self.assertEqual(by_slug["canary"]["status"], "ok")
            self.assertTrue(by_slug["canary"]["matched_profile"]["is_wildcard"])
            self.assertEqual(by_slug["brain"]["status"], "warning")
            self.assertEqual(by_slug["brain"]["missing_required_devices"][0]["name"], "Family-iPhone")


class TestTLSInspection(unittest.TestCase):
    def test_valid_tls_cert_and_33d_ok_vs_25d_warn(self) -> None:
        fake_cert = {
            "subject": ((("commonName", "*.example.com"),),),
            "issuer": ((("organizationName", "Let's Encrypt"),), (("commonName", "R11"),)),
            "subjectAltName": (("DNS", "*.example.com"), ("DNS", "example.com")),
            "notBefore": "Oct 06 00:00:00 2026 GMT",
            "notAfter": "Jan 04 12:00:00 2027 GMT",  # 33 days after 2026-12-02 06:00Z
        }

        class FakeSSLSock:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def getpeercert(self, binary_form=False):
                return fake_cert

            def version(self):
                return "TLSv1.3"

        class FakeSock:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        fake_ctx = mock.MagicMock()
        fake_ctx.wrap_socket.return_value = FakeSSLSock()

        with mock.patch("socket.create_connection", return_value=FakeSock()), mock.patch(
            "ssl.create_default_context", return_value=fake_ctx
        ):
            res_33d = doctor.inspect_single_tls_endpoint("public_frp", "openota.example.com", 443, now=FIXED_NOW)
            self.assertTrue(res_33d["trusted"])
            self.assertEqual(res_33d["days_remaining"], 33)
            self.assertEqual(res_33d["status"], "ok")
            self.assertEqual(res_33d["issuer"], "R11")
            self.assertIn("*.example.com", res_33d["sans"])

            # With warn_days=35, 33d triggers warn_30d
            res_warn = doctor.inspect_single_tls_endpoint(
                "public_frp", "openota.example.com", 443, warn_days=35, now=FIXED_NOW
            )
            self.assertEqual(res_warn["status"], "warn_30d")

    def test_unrecognized_name_handled_gracefully(self) -> None:
        class FakeSock:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        fake_ctx = mock.MagicMock()
        fake_ctx.wrap_socket.side_effect = ssl.SSLError("[SSL: TLSV1_UNRECOGNIZED_NAME] tlsv1 unrecognized name")

        with mock.patch("socket.create_connection", return_value=FakeSock()), mock.patch(
            "ssl.create_default_context", return_value=fake_ctx
        ):
            res = doctor.inspect_single_tls_endpoint("public_frp", "openota.example.com", 443, now=FIXED_NOW)
            self.assertFalse(res["reachable"])
            self.assertEqual(res["status"], "unreachable")
            self.assertIn("SNI not configured", res["error"])

    def test_dns_error_handled_gracefully(self) -> None:
        with mock.patch("socket.create_connection", side_effect=socket.gaierror(8, "nodename nor servname provided")):
            res = doctor.inspect_single_tls_endpoint("public_frp", "notyet.example.com", 443, now=FIXED_NOW)
            self.assertFalse(res["reachable"])
            self.assertEqual(res["status"], "unreachable")

    def test_expired_tls_cert_fallback_extracts_negative_days(self) -> None:
        class FakeSock:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        class FakeUnverifiedSSLSock:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def getpeercert(self, binary_form=False):
                return b"MOCK_DER_BYTES"

        fake_default_ctx = mock.MagicMock()
        fake_default_ctx.wrap_socket.side_effect = ssl.SSLCertVerificationError("certificate has expired")

        fake_unverified_ctx = mock.MagicMock()
        fake_unverified_ctx.wrap_socket.return_value = FakeUnverifiedSSLSock()

        def fake_openssl(cmd, *, input_bytes=None, timeout=10.0):
            out = (
                "subject= /CN=*.example.com\n"
                "issuer= /CN=R11/O=Let's Encrypt\n"
                "notBefore=Sep 01 00:00:00 2026 GMT\n"
                "notAfter=Nov 29 00:00:00 2026 GMT\n"
                "X509v3 Subject Alternative Name:\n"
                "    DNS:*.example.com, DNS:example.com\n"
            ).encode()
            return 0, out, b""

        with mock.patch("socket.create_connection", return_value=FakeSock()), mock.patch(
            "ssl.create_default_context", return_value=fake_default_ctx
        ), mock.patch("ssl.SSLContext", return_value=fake_unverified_ctx):
            res = doctor.inspect_single_tls_endpoint(
                "public_ipv6", "ota.example.com", 20000, now=FIXED_NOW, run_cmd=fake_openssl
            )
            self.assertTrue(res["reachable"])
            self.assertFalse(res["trusted"])
            self.assertEqual(res["status"], "expired")
            self.assertLess(res["days_remaining"], 0)
            self.assertIn("*.example.com", res["sans"])

    def test_real_macos_openssl_parses_der_cert_with_sans_no_mock(self) -> None:
        """MOD-E-001 regression: invokes real system openssl (LibreSSL on macOS) without mocking."""
        with tempfile.TemporaryDirectory() as tmpdir:
            key_path = Path(tmpdir) / "key.pem"
            der_path = Path(tmpdir) / "cert.der"
            cfg_path = Path(tmpdir) / "openssl.cnf"
            cfg_path.write_text(
                "[req]\n"
                "distinguished_name = dn\n"
                "x509_extensions = v3_ext\n"
                "prompt = no\n"
                "[dn]\n"
                "CN = *.example.com\n"
                "O = Xiaobai Family OTA\n"
                "[v3_ext]\n"
                "subjectAltName = DNS:*.example.com,DNS:example.com,IP:192.168.1.100\n",
                encoding="utf-8",
            )
            subprocess.check_call(
                [
                    "openssl",
                    "req",
                    "-x509",
                    "-newkey",
                    "rsa:2048",
                    "-nodes",
                    "-keyout",
                    str(key_path),
                    "-out",
                    str(der_path),
                    "-outform",
                    "DER",
                    "-days",
                    "10",
                    "-config",
                    str(cfg_path),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            der_bytes = der_path.read_bytes()

        # 1) Direct real openssl parsing
        parsed = doctor.parse_der_cert_with_openssl(der_bytes)
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed["common_name"], "*.example.com")
        self.assertEqual(parsed["issuer"], "*.example.com")
        self.assertIsNotNone(parsed["not_before"])
        self.assertIsNotNone(parsed["not_after"])
        self.assertIn("*.example.com", parsed["sans"])
        self.assertIn("example.com", parsed["sans"])
        self.assertIn("192.168.1.100", parsed["sans"])

        # 2) Full TLS verification-failure fallback path using real default_run_cmd (no openssl mock)
        class FakeSock:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        class FakeUnverifiedSSLSock:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def getpeercert(self, binary_form=False):
                return der_bytes

        fake_default_ctx = mock.MagicMock()
        fake_default_ctx.wrap_socket.side_effect = ssl.SSLCertVerificationError("self signed certificate")
        fake_unverified_ctx = mock.MagicMock()
        fake_unverified_ctx.wrap_socket.return_value = FakeUnverifiedSSLSock()

        # Simulate checking 30 days in the future so this 10-day cert appears expired
        future_now = doctor.utc_now() + datetime.timedelta(days=30)
        with mock.patch("socket.create_connection", return_value=FakeSock()), mock.patch(
            "ssl.create_default_context", return_value=fake_default_ctx
        ), mock.patch("ssl.SSLContext", return_value=fake_unverified_ctx):
            res = doctor.inspect_single_tls_endpoint(
                "public_frp",
                "openota.example.com",
                443,
                now=future_now,
                run_cmd=doctor.default_run_cmd,
            )
            self.assertTrue(res["reachable"])
            self.assertFalse(res["trusted"])
            self.assertEqual(res["status"], "expired")
            self.assertLess(res["days_remaining"], 0)
            self.assertEqual(res["subject"], "*.example.com")
            self.assertIn("*.example.com", res["sans"])
            self.assertIn("example.com", res["sans"])
            self.assertIn("192.168.1.100", res["sans"])

    def test_der_cert_fallback_when_text_flag_fails(self) -> None:
        calls: List[List[str]] = []

        def fake_run(cmd, *, input_bytes=None, timeout=10.0):
            calls.append(list(cmd))
            if "-text" in cmd:
                return 1, b"", b"simulated -text failure"
            out = (
                "subject= /CN=*.example.com\n"
                "issuer= /CN=R11/O=Let's Encrypt\n"
                "notBefore=Oct 01 00:00:00 2026 GMT\n"
                "notAfter=Jan 04 00:00:00 2027 GMT\n"
            ).encode()
            return 0, out, b""

        parsed = doctor.parse_der_cert_with_openssl(b"DER", run_cmd=fake_run)
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(len(calls), 2)
        self.assertEqual(parsed["common_name"], "*.example.com")
        self.assertEqual(parsed["issuer"], "R11")
        self.assertIsNotNone(parsed["not_after"])

    def test_resolve_tls_targets_combines_explicit_and_internal_with_dedup(self) -> None:
        """MOD-E-002 regression: --tls-target + --include-internal-tls must keep both and dedup."""
        targets = doctor.resolve_tls_targets(
            ["public_frp=openota.example.com:443", "lan_override=ota.example.com:443"],
            include_internal=True,
        )
        self.assertEqual(
            targets,
            [
                ("public_frp", "openota.example.com", 443),
                ("lan_override", "ota.example.com", 443),
                ("tailscale_https", "ota-t.example.com", 443),
            ],
        )

    def test_cli_tls_target_with_include_internal_tls_probes_both(self) -> None:
        """MOD-E-002 CLI regression: main() passes both explicit and internal TLS targets."""
        captured_targets: List[Tuple[str, str, int]] = []

        def fake_inspect_tls(targets, **kwargs):
            captured_targets.extend(targets)
            return {
                "skipped": False,
                "items": [
                    {
                        "label": label,
                        "target": f"{host}:{port}",
                        "host": host,
                        "port": port,
                        "reachable": True,
                        "trusted": True,
                        "tls_version": "TLSv1.3",
                        "subject": "*.example.com",
                        "issuer": "R11",
                        "sans": ["*.example.com"],
                        "not_before": "2026-10-06T00:00:00Z",
                        "not_after": "2027-03-31T00:00:00Z",
                        "days_remaining": 33,
                        "status": "ok",
                        "error": None,
                    }
                    for label, host, port in targets
                ],
            }

        fake_certs = {
            "keychain_accessible": True,
            "error": None,
            "expected_team_id": "TEAMID1234",
            "team_identity_present": True,
            "items": [{"name": "Dev", "team_ou": "TEAMID1234", "status": "ok", "days_remaining": 280}],
        }
        fake_profs = {
            "search_dirs": [],
            "total": 0,
            "ios_ota_count": 0,
            "active_ios_ota_count": 0,
            "missing_family_udid_count": 0,
            "expired_count": 0,
            "parse_errors": [],
            "items": [],
        }
        fake_svcs = {
            "skipped": False,
            "items": [
                {
                    "label": "local",
                    "url": "http://127.0.0.1:18796/healthz",
                    "reachable": True,
                    "http_status": 200,
                    "latency_ms": 1.2,
                    "status": "ok",
                    "error": None,
                }
            ],
        }

        stdout_buf = io.StringIO()
        with mock.patch.object(doctor, "inspect_keychain_certificates", return_value=fake_certs), mock.patch.object(
            doctor, "inspect_provisioning_profiles", return_value=fake_profs
        ), mock.patch.object(doctor, "inspect_tls_endpoints", side_effect=fake_inspect_tls), mock.patch.object(
            doctor, "inspect_service_health", return_value=fake_svcs
        ), mock.patch("sys.stdout", stdout_buf):
            rc = doctor.main(
                [
                    "--tls-target",
                    "public_frp=openota.example.com:443",
                    "--include-internal-tls",
                    "--json",
                ]
            )

        self.assertEqual(rc, 0)
        self.assertEqual(
            captured_targets,
            [
                ("public_frp", "openota.example.com", 443),
                ("lan_https", "ota.example.com", 443),
                ("tailscale_https", "ota-t.example.com", 443),
            ],
        )
        out = json.loads(stdout_buf.getvalue())
        self.assertEqual(len(out["tls"]["items"]), 3)


class TestHTTPServiceAndReporting(unittest.TestCase):
    def setUp(self) -> None:
        self.received_requests: List[Dict[str, Any]] = []
        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def do_GET(self) -> None:
                if self.path == "/healthz":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(b'{"status":"ok"}')
                    return
                if self.path == "/healthz-bad":
                    self.send_response(503)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(b'{"status":"degraded"}')
                    return
                if self.path == "/api/v1/admin/apps":
                    if self.headers.get("Authorization") != "Bearer SUPER_SECRET_ADMIN_TOK_999":
                        self.send_response(401)
                        self.end_headers()
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"apps": [{"slug": "canary", "current_release_id": "rel_002"}]}).encode())
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length).decode("utf-8")
                auth = self.headers.get("Authorization", "")
                parent.received_requests.append({"path": self.path, "auth": auth, "body": body})
                if auth != "Bearer SUPER_SECRET_ADMIN_TOK_999":
                    self.send_response(401)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    # Echo invalid token style error to verify redaction
                    self.wfile.write(f'{{"detail":"bad auth {auth}"}}'.encode())
                    return
                if self.path == "/api/v1/admin/health-report":
                    self.send_response(201)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(b'{"id":1,"status":"recorded"}')
                    return
                if self.path == "/api/v1/admin/apps/canary/rollback":
                    req_obj = json.loads(body)
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(
                        json.dumps({"slug": "canary", "rolled_back_to": req_obj}).encode()
                    )
                    return
                self.send_response(404)
                self.end_headers()

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def test_healthz_probe_ok_and_error(self) -> None:
        ok = doctor.probe_health_endpoint("local", f"{self.base_url}/healthz")
        self.assertEqual(ok["status"], "ok")
        self.assertEqual(ok["http_status"], 200)
        self.assertIsNotNone(ok["latency_ms"])

        bad = doctor.probe_health_endpoint("bad", f"{self.base_url}/healthz-bad")
        self.assertEqual(bad["status"], "error")
        self.assertEqual(bad["http_status"], 503)

    def test_report_to_server_and_zero_secret_leak(self) -> None:
        secret = "SUPER_SECRET_ADMIN_TOK_999"
        with tempfile.TemporaryDirectory() as tmpdir:
            env_file = Path(tmpdir) / "ota.env"
            env_file.write_text(
                f"OTA_SERVER_URL={self.base_url}\nOTA_ADMIN_TOKEN={secret}\n",
                encoding="utf-8",
            )
            url, tok = doctor.resolve_server_credentials(env={}, env_file=env_file)
            self.assertEqual(url, self.base_url)
            self.assertEqual(tok, secret)

            report = doctor.build_health_report(
                certs_section={"keychain_accessible": True, "error": None, "expected_team_id": "TEAMID1234", "team_identity_present": True, "items": [{"name": "Dev", "team_ou": "TEAMID1234", "status": "ok", "days_remaining": 280}]},
                profiles_section={"search_dirs": [], "total": 1, "ios_ota_count": 1, "active_ios_ota_count": 1, "missing_family_udid_count": 0, "expired_count": 0, "parse_errors": [], "items": []},
                apps_validation={"config_path": None, "checked": False, "error": None, "items": []},
                tls_section={"skipped": True, "items": []},
                services_section={"skipped": False, "items": [doctor.probe_health_endpoint("local", f"{self.base_url}/healthz")]},
                now=FIXED_NOW,
                hostname="test-mac",
            )
            # Validate required schema keys
            for key in (
                "schema_version",
                "source",
                "reporter",
                "host",
                "reported_at",
                "checked_at",
                "overall_status",
                "severity",
                "status",
                "exit_code",
                "summary",
                "counts",
                "alerts",
                "certificates",
                "profiles",
                "tls",
                "services",
            ):
                self.assertIn(key, report)
            self.assertEqual(report["overall_status"], "ok")
            self.assertEqual(report["exit_code"], 0)

            upload = doctor.post_report_to_server(report, server_url=url, admin_token=tok)
            self.assertTrue(upload["sent"])
            self.assertEqual(upload["status_code"], 201)
            self.assertEqual(len(self.received_requests), 1)
            self.assertEqual(self.received_requests[0]["path"], "/api/v1/admin/health-report")
            self.assertEqual(self.received_requests[0]["auth"], f"Bearer {secret}")
            posted_json = json.loads(self.received_requests[0]["body"])
            self.assertEqual(set(posted_json.keys()), {"reporter", "status", "alert", "alert_message", "details"})
            self.assertEqual(posted_json["reporter"], "mac-watchdog:test-mac")
            self.assertEqual(posted_json["status"], "ok")
            self.assertFalse(posted_json["alert"])
            self.assertIn("certificates", posted_json["details"])
            self.assertIn("profiles", posted_json["details"])

            # Ensure secret NEVER leaks in report JSON or upload result
            serialized = json.dumps({"report": report, "upload": upload, "posted": posted_json})
            self.assertNotIn(secret, serialized)

    def test_rollback_helper_success_dry_run_and_redaction(self) -> None:
        secret = "SUPER_SECRET_ADMIN_TOK_999"

        # Dry run
        dry = rollback.perform_rollback(
            slug="canary",
            server_url=self.base_url,
            admin_token="",
            build_number=1,
            dry_run=True,
        )
        self.assertTrue(dry["ok"])
        self.assertTrue(dry["dry_run"])
        self.assertEqual(dry["payload"], {"build_number": 1})

        # Real rollback by build number
        res = rollback.perform_rollback(
            slug="canary",
            server_url=self.base_url,
            admin_token=secret,
            build_number=1,
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["response"]["rolled_back_to"], {"build_number": 1})

        # List apps
        listed = rollback.fetch_admin_apps(server_url=self.base_url, admin_token=secret)
        self.assertTrue(listed["ok"])
        self.assertEqual(listed["data"]["apps"][0]["slug"], "canary")

        # Bad token error must redact secret
        bad_tok = "WRONG_SECRET_TOKEN_XYZ"
        with self.assertRaises(RuntimeError) as ctx:
            rollback.perform_rollback(
                slug="canary",
                server_url=self.base_url,
                admin_token=bad_tok,
                release_id="rel_20261202_b0001_abcd1234",
            )
        self.assertNotIn(bad_tok, str(ctx.exception))

        # Invalid slug rejected
        with self.assertRaises(ValueError):
            rollback.perform_rollback(
                slug="../etc/passwd",
                server_url=self.base_url,
                admin_token=secret,
                build_number=1,
            )


class TestLaunchAgentPlist(unittest.TestCase):
    def test_plist_structure_and_schedule(self) -> None:
        self.assertTrue(PLIST_PATH.is_file())
        with open(PLIST_PATH, "rb") as f:
            pl = plistlib.load(f)
        self.assertEqual(pl["Label"], "com.example.xb-ota-watchdog")
        self.assertFalse(pl["RunAtLoad"])
        self.assertEqual(pl["StartCalendarInterval"], {"Hour": 9, "Minute": 0})
        self.assertIn("--report-to-server", pl["ProgramArguments"])
        # Ensure no hardcoded tokens in plist
        raw_text = PLIST_PATH.read_text(encoding="utf-8")
        self.assertNotIn("OTA_ADMIN_TOKEN", raw_text)


if __name__ == "__main__":
    unittest.main()
