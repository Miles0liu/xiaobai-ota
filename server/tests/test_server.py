"""Comprehensive automated tests for Xiaobai Family iOS OTA backend (Module A)."""

from __future__ import annotations

import datetime
import hashlib
import io
import json
import plistlib
import sys
import time
import urllib.parse
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

# Ensure server/ is importable
SERVER_ROOT = Path(__file__).resolve().parents[1]
if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))

from app.config import Settings
from app.default_icons import get_default_icon_png, is_valid_png
from app.ipa_inspector import extract_cms_plist_bytes, inspect_ipa
from app.main import create_app
from app.security import sign_ota_resource


# ---------- Helpers to construct realistic DER/BER CMS SignedData & IPAs ----------

def _der_len(length: int) -> bytes:
    if length < 0x80:
        return bytes([length])
    raw = length.to_bytes((length.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(raw)]) + raw


def _der_tlv(tag: int, value: bytes) -> bytes:
    return bytes([tag]) + _der_len(len(value)) + value


def _build_cms_signed_data(plist_bytes: bytes, indefinite_chunked: bool = False) -> bytes:
    """Build a valid DER/BER PKCS#7 CMS SignedData wrapping mobileprovision XML plist."""
    oid_signed_data = _der_tlv(0x06, bytes.fromhex("2a864886f70d010702"))  # 1.2.840.113549.1.7.2
    oid_data = _der_tlv(0x06, bytes.fromhex("2a864886f70d010701"))         # 1.2.840.113549.1.7.1
    version = _der_tlv(0x02, b"\x01")
    digest_algs = _der_tlv(0x31, b"")

    if indefinite_chunked:
        mid = max(1, len(plist_bytes) // 2)
        chunk1 = _der_tlv(0x04, plist_bytes[:mid])
        chunk2 = _der_tlv(0x04, plist_bytes[mid:])
        # Constructed OCTET STRING (0x24) with indefinite length (0x80 ... 0x00 0x00)
        octet = b"\x24\x80" + chunk1 + chunk2 + b"\x00\x00"
        econtent = b"\xa0\x80" + octet + b"\x00\x00"
        encap = b"\x30\x80" + oid_data + econtent + b"\x00\x00"
        signed_data = b"\x30\x80" + version + digest_algs + encap + b"\x00\x00"
        explicit_0 = b"\xa0\x80" + signed_data + b"\x00\x00"
        return b"\x30\x80" + oid_signed_data + explicit_0 + b"\x00\x00"

    octet = _der_tlv(0x04, plist_bytes)
    econtent = _der_tlv(0xA0, octet)
    encap = _der_tlv(0x30, oid_data + econtent)
    signed_data = _der_tlv(0x30, version + digest_algs + encap)
    explicit_0 = _der_tlv(0xA0, signed_data)
    return _der_tlv(0x30, oid_signed_data + explicit_0)


def build_test_ipa(
    *,
    app_name: str = "XBOTACanary",
    bundle_id: str = "com.example.ota.canary",
    team_id: str = "TEAMID1234",
    version: str = "1.0.0",
    build_number: int = 1,
    devices: list[str] | None = None,
    expires_at: datetime.datetime | None = None,
    include_profile: bool = True,
    raw_unsigned_profile: bool = False,
    indefinite_cms: bool = False,
    extra_payload_bytes: bytes = b"XBOTA_BINARY_PAYLOAD_" * 200,
) -> tuple[bytes, str]:
    devices = devices if devices is not None else ["00008110-0011223344556677", "00008120-AABBCCDDEEFF0011"]
    expires_at = expires_at or datetime.datetime(2027, 9, 10, 0, 0, 0, tzinfo=datetime.timezone.utc)

    info_plist = plistlib.dumps(
        {
            "CFBundleIdentifier": bundle_id,
            "CFBundleShortVersionString": version,
            "CFBundleVersion": str(build_number),
            "CFBundleName": app_name,
            "CFBundleExecutable": app_name,
        },
        fmt=plistlib.FMT_BINARY,
    )

    profile_plist = plistlib.dumps(
        {
            "Name": f"iOS Team Provisioning Profile: {bundle_id}",
            "TeamIdentifier": [team_id],
            "ApplicationIdentifierPrefix": [team_id],
            "ProvisionedDevices": devices,
            "ExpirationDate": expires_at,
            "Entitlements": {
                "application-identifier": f"{team_id}.{bundle_id}",
                "com.apple.developer.team-identifier": team_id,
                "get-task-allow": True,
            },
        },
        fmt=plistlib.FMT_XML,
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"Payload/{app_name}.app/Info.plist", info_plist)
        zf.writestr(f"Payload/{app_name}.app/{app_name}", extra_payload_bytes)
        if include_profile:
            profile_data = (
                profile_plist
                if raw_unsigned_profile
                else _build_cms_signed_data(profile_plist, indefinite_chunked=indefinite_cms)
            )
            zf.writestr(f"Payload/{app_name}.app/embedded.mobileprovision", profile_data)

    raw_ipa = buf.getvalue()
    return raw_ipa, hashlib.sha256(raw_ipa).hexdigest()


# ---------- Pytest Fixtures ----------

ADMIN_TOKEN = "test-admin-secret-token-0123456789abcdef"
HMAC_SECRET = "a1b2c3d4e5f60718293a4b5c6d7e8f90a1b2c3d4e5f60718293a4b5c6d7e8f90"
FAMILY_PIN = "246810"
OWNER_PIN = "998877"


@pytest.fixture()
def app_env(tmp_path: Path):
    data_dir = tmp_path / "data"
    portal_dir = tmp_path / "portal"
    settings = Settings(
        data_dir=data_dir,
        portal_dir=portal_dir,
        notify_dir=tmp_path / "no_notify",
        hmac_secret=HMAC_SECRET,
        admin_token=ADMIN_TOKEN,
        family_pin=FAMILY_PIN,
        owner_pin=OWNER_PIN,
        allowed_origins=frozenset(
            {
                "https://openota.example.com",
                "https://ota.example.com:20000",
                "https://ota.example.com",
                "https://ota-t.example.com",
            }
        ),
        default_public_origin="https://openota.example.com",
        default_ipv6_origin="https://ota.example.com:20000",
        cookie_secure_mode="auto",
    )
    app = create_app(settings)
    client = TestClient(app, base_url="https://openota.example.com")
    return client, settings, tmp_path


def _admin_headers(extra: dict[str, str] | None = None) -> dict[str, str]:
    h = {"Authorization": f"Bearer {ADMIN_TOKEN}"}
    if extra:
        h.update(extra)
    return h


def _register_app(
    client: TestClient,
    slug: str = "canary",
    display_name: str = "OTA 金丝雀测试",
    bundle_id: str = "com.example.ota.canary",
    team_id: str = "TEAMID1234",
    audience: str = "family",
    min_supported_build: int = 0,
) -> dict:
    r = client.post(
        "/api/v1/admin/apps",
        headers=_admin_headers(),
        json={
            "slug": slug,
            "display_name": display_name,
            "bundle_id": bundle_id,
            "team_id": team_id,
            "audience": audience,
            "min_supported_build": min_supported_build,
        },
    )
    assert r.status_code in (200, 201), r.text
    return r.json()


def _publish_release(
    client: TestClient,
    *,
    endpoint: str = "/api/v1/admin/publish",
    slug: str = "canary",
    bundle_id: str = "com.example.ota.canary",
    team_id: str = "TEAMID1234",
    version: str = "1.0.0",
    build_number: int = 1,
    ipa_bytes: bytes | None = None,
    ipa_sha: str | None = None,
    release_notes: str = "Build notes",
    icon_57: bytes | None = None,
    icon_512: bytes | None = None,
    headers: dict[str, str] | None = None,
):
    if ipa_bytes is None or ipa_sha is None:
        ipa_bytes, ipa_sha = build_test_ipa(
            bundle_id=bundle_id, team_id=team_id, version=version, build_number=build_number
        )
    files: dict[str, tuple[str, bytes, str]] = {
        "ipa": (f"{slug}.ipa", ipa_bytes, "application/octet-stream")
    }
    if icon_57 is not None:
        files["icon_57"] = ("57.png", icon_57, "image/png")
    if icon_512 is not None:
        files["icon_512"] = ("512.png", icon_512, "image/png")
    return client.post(
        endpoint,
        headers=headers if headers is not None else _admin_headers(),
        data={
            "slug": slug,
            "version": version,
            "build_number": str(build_number),
            "channel": "stable",
            "signing_method": "debugging",
            "signing_identity": "Apple Development: Your Name (CERTID1234)",
            "bundle_id": bundle_id,
            "team_id": team_id,
            "provisioned_devices_json": "[]",
            "profile_expires_at": "2027-06-30T00:00:00Z",
            "ipa_sha256": ipa_sha,
            "release_notes": release_notes,
            "git_commit": "abc1234",
        },
        files=files,
    )


# ---------- Tests ----------

def test_healthz_robots_openapi_blocked_and_security_headers(app_env):
    client, _, _ = app_env

    r = client.get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}
    assert client.head("/healthz").status_code == 200
    assert client.head("/").status_code == 200
    assert r.headers["x-robots-tag"] == "noindex, nofollow, noarchive"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["referrer-policy"] == "no-referrer"
    assert r.headers["cache-control"] == "no-store"

    robots = client.get("/robots.txt")
    assert robots.status_code == 200
    assert "Disallow: /" in robots.text

    for blocked in ("/docs", "/redoc", "/openapi.json"):
        res = client.get(blocked)
        assert res.status_code == 403


def test_zero_leak_unauthenticated_root_and_dynamic_portal(app_env):
    client, settings, _ = app_env
    _register_app(client, slug="secretapp", display_name="绝密私人应用", bundle_id="com.example.secretapp")

    # Fallback gate must not leak any registered app names, slugs, or bundle IDs
    r = client.get("/")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    assert "绝密私人应用" not in r.text
    assert "secretapp" not in r.text
    assert "com.example.secretapp" not in r.text
    assert r.headers["cache-control"] == "no-store"

    # Unauthenticated API calls must return 401 with zero leakage
    me = client.get("/api/v1/auth/me")
    assert me.status_code == 401
    assert "secretapp" not in me.text

    apps = client.get("/api/v1/portal/apps")
    assert apps.status_code == 401
    assert "secretapp" not in apps.text

    # Dynamically drop portal index.html & asset without restarting app
    settings.portal_dir.mkdir(parents=True, exist_ok=True)
    (settings.portal_dir / "assets").mkdir(exist_ok=True)
    (settings.portal_dir / "index.html").write_text("<html><body>Custom Portal Shell</body></html>", encoding="utf-8")
    (settings.portal_dir / "assets" / "app.js").write_text("console.log('ok');", encoding="utf-8")

    r2 = client.get("/")
    assert r2.status_code == 200
    assert "Custom Portal Shell" in r2.text

    js = client.get("/assets/app.js")
    assert js.status_code == 200
    assert "console.log('ok')" in js.text

    # Path traversal in portal assets must be blocked
    trav = client.get("/assets/%2e%2e/index.html")
    assert trav.status_code in (403, 404)


def test_pin_auth_rate_limiting_and_role_isolation(app_env):
    client, _, _ = app_env
    _register_app(client, slug="familyapp", display_name="家庭App", bundle_id="com.example.family", audience="family")
    _register_app(client, slug="ownerapp", display_name="主人实验App", bundle_id="com.example.owner", audience="owner_only")

    # Rate limit: 10 bad attempts from same IP -> 11th returns 429
    bad_ip = {"X-Real-IP": "198.51.100.42"}
    for _ in range(10):
        r = client.post("/api/v1/auth/login", headers=bad_ip, json={"pin": "000000"})
        assert r.status_code == 401
    r_429 = client.post("/api/v1/auth/login", headers=bad_ip, json={"pin": FAMILY_PIN})
    assert r_429.status_code == 429
    assert int(r_429.headers["retry-after"]) >= 1

    # Family login from another IP succeeds
    fam_ip = {"X-Real-IP": "192.168.1.55"}
    login = client.post("/api/v1/auth/login", headers=fam_ip, json={"pin": FAMILY_PIN})
    assert login.status_code == 200
    assert login.json()["role"] == "family"
    set_cookie = login.headers["set-cookie"].lower()
    assert "xb_ota_session=" in set_cookie
    assert "httponly" in set_cookie
    assert "secure" in set_cookie
    assert "samesite=lax" in set_cookie

    # Family sees ONLY familyapp, NOT ownerapp
    p_apps = client.get("/api/v1/portal/apps")
    assert p_apps.status_code == 200
    slugs = [a["slug"] for a in p_apps.json()["apps"]]
    assert slugs == ["familyapp"]
    assert "health_summary" not in p_apps.json()
    assert client.get("/api/v1/portal/apps/ownerapp/releases").status_code == 404

    # Logout clears session
    assert client.post("/api/v1/auth/logout").status_code == 200
    assert client.get("/api/v1/auth/me").status_code == 401

    # Owner login sees both apps + health_summary
    owner_login = client.post("/api/v1/auth/login", headers=fam_ip, json={"pin": OWNER_PIN})
    assert owner_login.status_code == 200
    assert owner_login.json()["role"] == "owner"
    o_apps = client.get("/api/v1/portal/apps")
    assert o_apps.status_code == 200
    assert [a["slug"] for a in o_apps.json()["apps"]] == ["familyapp", "ownerapp"]
    assert "health_summary" in o_apps.json()


def test_magic_token_create_redeem_and_revoke_cascades_sessions(app_env):
    client, _, _ = app_env
    _register_app(client, slug="canary")

    created = client.post(
        "/api/v1/admin/magic-tokens",
        headers=_admin_headers(),
        json={"role": "family", "label": "家人 iPhone", "expires_in_days": 30, "max_uses": 1},
    )
    assert created.status_code == 201
    tok_data = created.json()
    raw_token = tok_data["token"]
    tok_id = tok_data["id"]
    assert tok_data["magic_url_public"] == f"https://openota.example.com/#magic={raw_token}"

    # Listing magic tokens must NOT leak raw token or token_hash
    listed = client.get("/api/v1/admin/magic-tokens", headers=_admin_headers())
    assert listed.status_code == 200
    assert raw_token not in listed.text
    assert "token_hash" not in listed.text

    # Redeem once succeeds
    redeem = client.post("/api/v1/auth/magic", json={"token": raw_token})
    assert redeem.status_code == 200
    assert redeem.json() == {"role": "family", "member_name": "家人 iPhone"}
    assert client.get("/api/v1/auth/me").status_code == 200

    # Second redeem fails because max_uses == 1
    second_client = TestClient(client.app, base_url="https://openota.example.com")
    assert second_client.post("/api/v1/auth/magic", json={"token": raw_token}).status_code == 401

    # Revoking magic token immediately invalidates the active redeemed session!
    rev = client.delete(f"/api/v1/admin/magic-tokens/{tok_id}", headers=_admin_headers())
    assert rev.status_code == 200
    assert rev.json()["revoked"] is True
    assert rev.json()["revoked_sessions"] == 1
    assert client.get("/api/v1/auth/me").status_code == 401


def test_admin_and_publish_blocked_on_public_channel_and_bad_auth(app_env):
    client, _, _ = app_env

    # Missing/wrong Bearer token -> 401
    assert client.get("/api/v1/admin/apps").status_code == 401
    assert client.get("/api/v1/admin/apps", headers={"Authorization": "Bearer wrong"}).status_code == 401

    # Even with VALID Bearer token, public proxy marker headers -> 403
    for pub_hdr in (
        {"X-XB-Public-Channel": "1"},
        {"X-XB-Access-Channel": "frp"},
        {"X-Real-IP": "8.8.8.8"},
    ):
        assert client.get("/api/v1/admin/apps", headers=_admin_headers(pub_hdr)).status_code == 403
        r_pub = _publish_release(client, endpoint="/api/v1/publish", headers=_admin_headers(pub_hdr))
        assert r_pub.status_code == 403
        r_apub = _publish_release(client, endpoint="/api/v1/admin/publish", headers=_admin_headers(pub_hdr))
        assert r_apub.status_code == 403


def test_ipa_inspector_cms_indefinite_length_and_save_safety_rejections(app_env):
    client, _, tmp_path = app_env
    _register_app(client, slug="canary", bundle_id="com.example.ota.canary", team_id="TEAMID1234")

    # Verify indefinite-length constructed OCTET STRING CMS SignedData parses cleanly
    indef_ipa, indef_sha = build_test_ipa(
        bundle_id="com.example.ota.canary",
        team_id="TEAMID1234",
        version="1.0.0",
        build_number=1,
        indefinite_cms=True,
    )
    indef_path = tmp_path / "indef.ipa"
    indef_path.write_bytes(indef_ipa)
    inspected = inspect_ipa(indef_path)
    assert inspected.bundle_id == "com.example.ota.canary"
    assert inspected.team_id == "TEAMID1234"
    assert inspected.build_number == 1
    assert len(inspected.provisioned_devices) == 2

    # 1. Locked bundle_id/team_id modification blocked without override
    r_lock = client.post(
        "/api/v1/admin/apps",
        headers=_admin_headers(),
        json={
            "slug": "canary",
            "display_name": "Changed",
            "bundle_id": "com.example.ota.WRONG",
            "team_id": "TEAMID1234",
        },
    )
    assert r_lock.status_code == 409

    # 2. SHA-256 mismatch rejected (400)
    r_sha = _publish_release(client, ipa_bytes=indef_ipa, ipa_sha="0" * 64)
    assert r_sha.status_code == 400

    # 3. IPA real CFBundleIdentifier differs from form/locked app -> 409
    bad_bid_ipa, bad_bid_sha = build_test_ipa(bundle_id="com.example.spoofed", team_id="TEAMID1234", build_number=1)
    r_bid = _publish_release(client, ipa_bytes=bad_bid_ipa, ipa_sha=bad_bid_sha)
    assert r_bid.status_code == 409

    # 4. IPA real TeamIdentifier differs from locked app -> 409
    bad_team_ipa, bad_team_sha = build_test_ipa(bundle_id="com.example.ota.canary", team_id="ZZZZZ99999", build_number=1)
    r_team = _publish_release(client, ipa_bytes=bad_team_ipa, ipa_sha=bad_team_sha)
    assert r_team.status_code == 409

    # 5. IPA real CFBundleVersion differs from form build_number -> 409
    bad_b_ipa, bad_b_sha = build_test_ipa(bundle_id="com.example.ota.canary", team_id="TEAMID1234", build_number=99)
    r_b = _publish_release(client, build_number=1, ipa_bytes=bad_b_ipa, ipa_sha=bad_b_sha)
    assert r_b.status_code == 409

    # 6. Missing embedded.mobileprovision -> 422
    unsigned_ipa, unsigned_sha = build_test_ipa(include_profile=False, build_number=1)
    assert _publish_release(client, ipa_bytes=unsigned_ipa, ipa_sha=unsigned_sha).status_code == 422

    # 7. Raw unsigned XML plist masquerading as embedded.mobileprovision -> 422
    raw_prof_ipa, raw_prof_sha = build_test_ipa(raw_unsigned_profile=True, build_number=1)
    assert _publish_release(client, ipa_bytes=raw_prof_ipa, ipa_sha=raw_prof_sha).status_code == 422

    # 8. Expired provisioning profile -> 422
    exp_ipa, exp_sha = build_test_ipa(
        expires_at=datetime.datetime(2020, 1, 1, tzinfo=datetime.timezone.utc), build_number=1
    )
    assert _publish_release(client, ipa_bytes=exp_ipa, ipa_sha=exp_sha).status_code == 422

    # 9. Valid publish Build 1 succeeds (201)
    r_ok = _publish_release(client, build_number=1, ipa_bytes=indef_ipa, ipa_sha=indef_sha)
    assert r_ok.status_code == 201

    # 10. Build regression (re-publishing Build 1) rejected with 409 Conflict
    r_reg = _publish_release(client, build_number=1, ipa_bytes=indef_ipa, ipa_sha=indef_sha)
    assert r_reg.status_code == 409


def test_full_ota_flow_hmac_manifest_range206_host_injection_and_rollback(app_env):
    client, _, _ = app_env
    app_a = _register_app(client, slug="canary", bundle_id="com.example.ota.canary", min_supported_build=2)
    app_b = _register_app(client, slug="other", display_name="Other", bundle_id="com.example.other")
    token_a = app_a["client_token"]
    token_b = app_b["client_token"]

    # Publish Build 1 (no custom icon) and Build 2 (via /api/v1/publish alias with custom icon)
    ipa1, sha1 = build_test_ipa(version="1.0.0", build_number=1, extra_payload_bytes=b"BUILD_ONE_" * 500)
    r1 = _publish_release(client, version="1.0.0", build_number=1, ipa_bytes=ipa1, ipa_sha=sha1, release_notes="v1")
    assert r1.status_code == 201
    rel1_id = r1.json()["release_id"]

    custom_57 = get_default_icon_png(57)
    ipa2, sha2 = build_test_ipa(version="1.1.0", build_number=2, extra_payload_bytes=b"BUILD_TWO_" * 600)
    r2 = _publish_release(
        client,
        endpoint="/api/v1/publish",
        version="1.1.0",
        build_number=2,
        ipa_bytes=ipa2,
        ipa_sha=sha2,
        release_notes="v2 upgrade",
        icon_57=custom_57,
    )
    assert r2.status_code == 201
    rel2_id = r2.json()["release_id"]

    # Cross-app token must be rejected with 401
    assert client.get("/api/v1/apps/canary/check?build=1", headers={"X-App-Token": token_b}).status_code == 401
    assert client.get("/api/v1/apps/canary/check?build=1").status_code == 401

    # Valid /check on IPv6 origin reflects allowed origin & full percent-encoded install_url
    chk = client.get(
        "/api/v1/apps/canary/check?build=1&version=1.0.0",
        headers={
            "X-App-Token": token_a,
            "X-Forwarded-Proto": "https",
            "X-Forwarded-Host": "ota.example.com:20000",
        },
    )
    assert chk.status_code == 200
    body = chk.json()
    assert body["update_available"] is True
    assert body["force_update"] is True  # build 1 < min_supported_build 2
    assert body["latest_build"] == 2
    assert body["release_id"] == rel2_id
    assert body["manifest_url"].startswith("https://ota.example.com:20000/ota/m/canary/")
    expected_install = "itms-services://?action=download-manifest&url=" + urllib.parse.quote(
        body["manifest_url"], safe=""
    )
    assert body["install_url"] == expected_install
    assert "%26sig%3D" in body["install_url"]  # &sig= MUST be percent-encoded!

    # Host Header Injection must fall back to default_public_origin (https://openota.example.com)
    evil_chk = client.get(
        "/api/v1/apps/canary/check?build=1",
        headers={
            "X-App-Token": token_a,
            "Host": "evil.attacker.example",
            "X-Forwarded-Proto": "https",
            "X-Forwarded-Host": "evil.attacker.example",
        },
    )
    assert evil_chk.status_code == 200
    assert evil_chk.json()["manifest_url"].startswith("https://openota.example.com/ota/m/canary/")
    assert "evil.attacker.example" not in evil_chk.text

    # Fetch Manifest .plist (cookie-less, simulates itunesstored) with evil Host header too
    parsed_m = urllib.parse.urlparse(body["manifest_url"])
    m_res = client.get(
        f"{parsed_m.path}?{parsed_m.query}",
        headers={"X-Forwarded-Proto": "https", "X-Forwarded-Host": "evil.attacker.example"},
    )
    assert m_res.status_code == 200
    assert m_res.headers["content-type"] == "application/xml; charset=utf-8"
    assert m_res.headers["cache-control"] == "no-store"

    plist = plistlib.loads(m_res.content)
    item = plist["items"][0]
    assert item["metadata"]["bundle-identifier"] == "com.example.ota.canary"
    assert item["metadata"]["bundle-version"] == "1.1.0"
    assert item["metadata"]["kind"] == "software"
    assert item["metadata"]["title"] == "OTA 金丝雀测试"

    assets_by_kind = {a["kind"]: a["url"] for a in item["assets"]}
    assert assets_by_kind["software-package"].startswith("https://openota.example.com/ota/dl/canary/")
    assert assets_by_kind["display-image"].startswith("https://openota.example.com/ota/icon/canary/")
    assert assets_by_kind["full-size-image"].startswith("https://openota.example.com/ota/icon/canary/")

    # HMAC negative tests: tampered sig, expired exp, wrong slug, path traversal
    q = urllib.parse.parse_qs(parsed_m.query)
    orig_exp = int(q["exp"][0])
    orig_sig = q["sig"][0]
    tampered_sig = ("0" if orig_sig[0] != "0" else "1") + orig_sig[1:]
    assert client.get(f"{parsed_m.path}?exp={orig_exp}&sig={tampered_sig}").status_code == 403

    expired_exp = int(time.time()) - 10
    expired_sig = sign_ota_resource(HMAC_SECRET, "manifest", "canary", rel2_id, "manifest.plist", expired_exp)
    assert client.get(f"/ota/m/canary/{rel2_id}.plist?exp={expired_exp}&sig={expired_sig}").status_code == 403
    assert client.get(f"/ota/m/other/{rel2_id}.plist?exp={orig_exp}&sig={orig_sig}").status_code == 403
    assert client.get(f"/ota/m/..%2fetc/{rel2_id}.plist?exp={orig_exp}&sig={orig_sig}").status_code in (403, 404)

    # IPA HEAD, GET 200, and Range 206 streaming + 416
    ipa_u = urllib.parse.urlparse(assets_by_kind["software-package"])
    ipa_req = f"{ipa_u.path}?{ipa_u.query}"

    head_res = client.head(ipa_req)
    assert head_res.status_code == 200
    assert head_res.headers["accept-ranges"] == "bytes"
    assert head_res.headers["content-type"] == "application/octet-stream"
    assert head_res.headers["etag"] == f'"{sha2}"'
    assert int(head_res.headers["content-length"]) == len(ipa2)
    assert head_res.content == b""

    full_res = client.get(ipa_req)
    assert full_res.status_code == 200
    assert hashlib.sha256(full_res.content).hexdigest() == sha2

    r_0_99 = client.get(ipa_req, headers={"Range": "bytes=0-99"})
    assert r_0_99.status_code == 206
    assert r_0_99.headers["content-range"] == f"bytes 0-99/{len(ipa2)}"
    assert r_0_99.content == ipa2[:100]

    r_suffix = client.get(ipa_req, headers={"Range": "bytes=-50"})
    assert r_suffix.status_code == 206
    assert r_suffix.headers["content-range"] == f"bytes {len(ipa2)-50}-{len(ipa2)-1}/{len(ipa2)}"
    assert r_suffix.content == ipa2[-50:]

    r_open = client.get(ipa_req, headers={"Range": f"bytes={len(ipa2)-20}-"})
    assert r_open.status_code == 206
    assert r_open.content == ipa2[-20:]

    r_oob = client.get(ipa_req, headers={"Range": f"bytes={len(ipa2)+100}-"})
    assert r_oob.status_code == 416

    # Icons: 57.png (custom uploaded) & 512.png (fallback bundled default PNG)
    ic57_u = urllib.parse.urlparse(assets_by_kind["display-image"])
    ic57 = client.get(f"{ic57_u.path}?{ic57_u.query}")
    assert ic57.status_code == 200
    assert ic57.headers["content-type"] == "image/png"
    assert ic57.content == custom_57

    ic512_u = urllib.parse.urlparse(assets_by_kind["full-size-image"])
    ic512 = client.get(f"{ic512_u.path}?{ic512_u.query}")
    assert ic512.status_code == 200
    assert is_valid_png(ic512.content)

    # Rollback pointer switching from Build 2 -> Build 1 (preserving Build 2 artifact!)
    rb = client.post(
        "/api/v1/admin/apps/canary/rollback",
        headers=_admin_headers(),
        json={"build_number": 1},
    )
    assert rb.status_code == 200
    assert rb.json()["previous_release_id"] == rel2_id
    assert rb.json()["current_release_id"] == rel1_id

    chk_after = client.get("/api/v1/apps/canary/check?build=0", headers={"X-App-Token": token_a})
    assert chk_after.status_code == 200
    assert chk_after.json()["release_id"] == rel1_id
    assert chk_after.json()["latest_build"] == 1

    # Old Build 2 artifact still intact & downloadable, and Build 2 still cannot be re-used
    assert client.head(ipa_req).status_code == 200
    assert _publish_release(client, version="1.1.0", build_number=2, ipa_bytes=ipa2, ipa_sha=sha2).status_code == 409

    # Revoking Build 2 immediately blocks its signed IPA & manifest URLs
    rev_rel = client.post(
        f"/api/v1/admin/apps/canary/releases/{rel2_id}/revoke",
        headers=_admin_headers(),
    )
    assert rev_rel.status_code == 200
    assert client.get(ipa_req).status_code == 403


def test_health_report_and_optional_notifier_plugin(tmp_path: Path):
    # Create a fake notify.dispatcher plugin to verify dynamic PYTHONPATH loading
    notify_pkg = tmp_path / "notify"
    notify_pkg.mkdir()
    (notify_pkg / "__init__.py").write_text("", encoding="utf-8")
    (notify_pkg / "dispatcher.py").write_text(
        """
class NotifyDispatcher:
    calls = []
    @classmethod
    def from_env(cls):
        return cls()
    def notify_release(self, payload):
        self.calls.append(('release', payload['slug'], payload['build_number']))
        return {'telegram': {'sent': True}}
    def notify_expiry_alert(self, payload):
        self.calls.append(('expiry', payload['status']))
        return {'telegram': {'sent': True}}
""",
        encoding="utf-8",
    )

    settings = Settings(
        data_dir=tmp_path / "data",
        portal_dir=tmp_path / "portal",
        notify_dir=tmp_path,
        hmac_secret=HMAC_SECRET,
        admin_token=ADMIN_TOKEN,
        family_pin=FAMILY_PIN,
        owner_pin=OWNER_PIN,
        allowed_origins=frozenset({"https://openota.example.com"}),
        default_public_origin="https://openota.example.com",
        default_ipv6_origin="https://ota.example.com:20000",
    )
    # Remove any cached notify module from earlier runs
    for mod_name in list(sys.modules):
        if mod_name == "notify" or mod_name.startswith("notify."):
            del sys.modules[mod_name]

    client = TestClient(create_app(settings), base_url="https://openota.example.com")
    _register_app(client, slug="canary")
    pub = _publish_release(client, build_number=1)
    assert pub.status_code == 201
    assert pub.json()["notified"]["enabled"] is True
    assert pub.json()["notified"]["result"] == {"telegram": {"sent": True}}

    hr = client.post(
        "/api/v1/admin/health-report",
        headers=_admin_headers(),
        json={"reporter": "mac-watchdog", "status": "warning", "details": {"cert_days_left": 14}},
    )
    assert hr.status_code == 201
    assert hr.json()["notified"]["enabled"] is True

    gh = client.get("/api/v1/admin/health", headers=_admin_headers())
    assert gh.status_code == 200
    assert gh.json()["latest_report"]["status"] == "warning"
    assert gh.json()["counts"]["apps_count"] == 1
    assert gh.json()["counts"]["releases_count"] == 1


def test_portal_install_link_releases_and_icon_head(app_env):
    client, _, _ = app_env
    _register_app(client, slug="canary", audience="family")
    _register_app(client, slug="lab", display_name="Lab", bundle_id="com.example.lab", audience="owner_only")

    r1 = _publish_release(client, version="1.0.0", build_number=1, release_notes="first")
    r2 = _publish_release(client, version="1.0.1", build_number=2, release_notes="second")
    rel1_id = r1.json()["release_id"]
    rel2_id = r2.json()["release_id"]

    # Family login
    assert client.post("/api/v1/auth/login", json={"pin": FAMILY_PIN}).status_code == 200

    # Family sees releases list with is_current=True on build 2
    rels = client.get("/api/v1/portal/apps/canary/releases")
    assert rels.status_code == 200
    items = rels.json()["releases"]
    assert [x["build_number"] for x in items] == [2, 1]
    assert items[0]["is_current"] is True
    assert items[1]["is_current"] is False

    # Family requests install-link for default (current) and specific historical release
    link_cur = client.post("/api/v1/portal/apps/canary/install-link", json={})
    assert link_cur.status_code == 200
    assert link_cur.json()["release_id"] == rel2_id
    assert "%26sig%3D" in link_cur.json()["install_url"]

    link_old = client.post("/api/v1/portal/apps/canary/install-link", json={"release_id": rel1_id})
    assert link_old.status_code == 200
    assert link_old.json()["release_id"] == rel1_id

    # Family cannot request install-link for owner_only app
    assert client.post("/api/v1/portal/apps/lab/install-link", json={}).status_code == 404

    # Signed icon HEAD and invalid size rejection
    apps_resp = client.get("/api/v1/portal/apps").json()
    icon_url = apps_resp["apps"][0]["current_release"]["icon_url"]
    parsed_ic = urllib.parse.urlparse(icon_url)
    head_ic = client.head(f"{parsed_ic.path}?{parsed_ic.query}")
    assert head_ic.status_code == 200
    assert head_ic.headers["content-type"] == "image/png"
    assert head_ic.content == b""

    bad_size = client.get(f"/ota/icon/canary/{rel2_id}/128.png?{parsed_ic.query}")
    assert bad_size.status_code == 403

    # Revoke build 2 -> hidden from family releases, visible to owner
    assert client.post(f"/api/v1/admin/apps/canary/releases/{rel2_id}/revoke", headers=_admin_headers()).status_code == 200
    rels_fam = client.get("/api/v1/portal/apps/canary/releases").json()["releases"]
    assert [x["build_number"] for x in rels_fam] == [1]
    assert rels_fam[0]["is_current"] is True

    assert client.post("/api/v1/auth/login", json={"pin": OWNER_PIN}).status_code == 200
    rels_own = client.get("/api/v1/portal/apps/canary/releases").json()["releases"]
    assert [x["build_number"] for x in rels_own] == [2, 1]
    assert rels_own[0]["revoked"] is True


def test_wildcard_profile_zipslip_and_client_token_rotation(app_env):
    client, _, tmp_path = app_env
    reg = _register_app(client, slug="canary", bundle_id="com.example.ota.canary", team_id="TEAMID1234")
    old_tok = reg["client_token"]

    # Rotate client token
    rot = client.post(
        "/api/v1/admin/apps",
        headers=_admin_headers(),
        json={
            "slug": "canary",
            "display_name": "OTA 金丝雀测试",
            "bundle_id": "com.example.ota.canary",
            "team_id": "TEAMID1234",
            "rotate_client_token": True,
        },
    )
    assert rot.status_code == 200
    new_tok = rot.json()["client_token"]
    assert new_tok != old_tok
    assert client.get("/api/v1/apps/canary/check?build=0", headers={"X-App-Token": old_tok}).status_code == 401
    assert client.get("/api/v1/apps/canary/check?build=0", headers={"X-App-Token": new_tok}).status_code == 200

    # Wildcard provisioning profile (TEAMID1234.com.example.*) should pass inspection
    info_plist = plistlib.dumps(
        {"CFBundleIdentifier": "com.example.ota.canary", "CFBundleShortVersionString": "1.0.0", "CFBundleVersion": "1"},
        fmt=plistlib.FMT_XML,
    )
    wildcard_profile = _build_cms_signed_data(
        plistlib.dumps(
            {
                "Name": "Wildcard Dev Profile",
                "TeamIdentifier": ["TEAMID1234"],
                "ProvisionedDevices": ["UDID-MEMBER", "UDID-OWNER"],
                "ExpirationDate": datetime.datetime(2027, 9, 10, tzinfo=datetime.timezone.utc),
                "Entitlements": {
                    "application-identifier": "TEAMID1234.com.example.*",
                    "com.apple.developer.team-identifier": "TEAMID1234",
                },
            },
            fmt=plistlib.FMT_XML,
        )
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("Payload/Canary.app/Info.plist", info_plist)
        zf.writestr("Payload/Canary.app/embedded.mobileprovision", wildcard_profile)
    wild_bytes = buf.getvalue()
    wild_sha = hashlib.sha256(wild_bytes).hexdigest()
    assert _publish_release(client, build_number=1, ipa_bytes=wild_bytes, ipa_sha=wild_sha).status_code == 201

    # Zip-slip IPA must be rejected with 422
    slip_buf = io.BytesIO()
    with zipfile.ZipFile(slip_buf, "w") as zf:
        zf.writestr("Payload/Canary.app/Info.plist", info_plist)
        zf.writestr("Payload/Canary.app/embedded.mobileprovision", wildcard_profile)
        zf.writestr("../escape.txt", b"evil")
    slip_bytes = slip_buf.getvalue()
    slip_sha = hashlib.sha256(slip_bytes).hexdigest()
    assert _publish_release(client, build_number=2, ipa_bytes=slip_bytes, ipa_sha=slip_sha).status_code == 422


def test_store_metadata_and_legacy_db_migration(tmp_path: Path) -> None:
    """Verify backward-compatible v1.0->v1.1 SQLite migration and Store metadata fields."""
    import sqlite3
    from app.db import Database

    db_path = tmp_path / "data" / "ota.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    # Seed a legacy v1.0 apps table without category/subtitle/url_scheme/featured
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE apps (
            slug TEXT PRIMARY KEY,
            display_name TEXT NOT NULL,
            bundle_id TEXT NOT NULL UNIQUE,
            team_id TEXT NOT NULL,
            audience TEXT NOT NULL DEFAULT 'family',
            client_token_hash TEXT NOT NULL,
            current_release_id TEXT,
            min_supported_build INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        INSERT INTO apps VALUES (
            'mygame', '示例游戏', 'com.example.mygame', 'TEAMID1234', 'family',
            'deadbeef', NULL, 0, '2026-12-02T00:00:00Z', '2026-12-02T00:00:00Z'
        )
        """
    )
    conn.commit()
    conn.close()

    # Boot app against migrated DB
    db = Database(db_path)
    migrated = db.get_app("mygame")
    assert migrated is not None
    assert migrated["category"] == "other"
    assert migrated["subtitle"] == ""
    assert migrated["url_scheme"] == ""
    assert migrated["featured"] == 0

    settings = Settings(
        data_dir=tmp_path / "data",
        portal_dir=tmp_path / "portal",
        notify_dir=tmp_path / "no_notify",
        hmac_secret=HMAC_SECRET,
        admin_token=ADMIN_TOKEN,
        family_pin=FAMILY_PIN,
        owner_pin=OWNER_PIN,
        allowed_origins=frozenset({"https://openota.example.com", "https://ota.example.com:20000"}),
        default_public_origin="https://openota.example.com",
        default_ipv6_origin="https://ota.example.com:20000",
        cookie_secure_mode="auto",
    )
    client = TestClient(create_app(settings), base_url="https://openota.example.com")
    # Enrich metadata without rotating token
    upd = client.post(
        "/api/v1/admin/apps",
        headers=_admin_headers(),
        json={
            "slug": "mygame",
            "display_name": "示例游戏",
            "bundle_id": "com.example.mygame",
            "team_id": "TEAMID1234",
            "audience": "family",
            "category": "game",
            "subtitle": "休闲益智 · 离线单机存档示例",
            "url_scheme": "mygame",
            "featured": True,
        },
    )
    assert upd.status_code == 200
    body = upd.json()
    assert body["category"] == "game"
    assert body["subtitle"] == "休闲益智 · 离线单机存档示例"
    assert body["url_scheme"] == "mygame"
    assert body["featured"] is True

    # Invalid category / url_scheme rejected cleanly
    bad_cat = client.post(
        "/api/v1/admin/apps",
        headers=_admin_headers(),
        json={
            "slug": "mygame",
            "display_name": "示例游戏",
            "bundle_id": "com.example.mygame",
            "team_id": "TEAMID1234",
            "category": "malware",
        },
    )
    assert bad_cat.status_code == 400
    bad_scheme = client.post(
        "/api/v1/admin/apps",
        headers=_admin_headers(),
        json={
            "slug": "mygame",
            "display_name": "示例游戏",
            "bundle_id": "com.example.mygame",
            "team_id": "TEAMID1234",
            "url_scheme": "javascript:alert(1)",
        },
    )
    assert bad_scheme.status_code == 400

    # Omitting metadata on subsequent update preserves existing values
    pres = client.post(
        "/api/v1/admin/apps",
        headers=_admin_headers(),
        json={
            "slug": "mygame",
            "display_name": "示例游戏",
            "bundle_id": "com.example.mygame",
            "team_id": "TEAMID1234",
        },
    )
    assert pres.status_code == 200
    assert pres.json()["category"] == "game"
    assert pres.json()["featured"] is True

    # Portal response exposes metadata fields to authenticated family user
    assert client.post("/api/v1/auth/login", json={"pin": FAMILY_PIN}).status_code == 200
    p_res = client.get("/api/v1/portal/apps")
    assert p_res.status_code == 200
    apps_by_slug = {a["slug"]: a for a in p_res.json()["apps"]}
    assert apps_by_slug["mygame"]["category"] == "game"
    assert apps_by_slug["mygame"]["subtitle"] == "休闲益智 · 离线单机存档示例"
    assert apps_by_slug["mygame"]["featured"] is True


