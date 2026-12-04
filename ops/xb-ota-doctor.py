#!/usr/bin/env python3
"""Xiaobai Family iOS OTA — Lifecycle Health Watchdog (xb-ota-doctor.py).

Pure Python 3.9+ standard library health inspector across 4 lifecycle layers:
  1. Mac Keychain code signing certificates (security + openssl x509)
  2. Xcode Provisioning Profiles (security cms -D + plistlib, expiry & family UDID coverage)
  3. Public & internal TLS certificates (ssl + socket, trusted chain, SANs, Issuer, NotAfter)
  4. OTA Service health (/healthz across LAN / Tailscale / public endpoints)

Features:
  - --json structured report compatible with POST /api/v1/admin/health-report
  - --report-to-server posts snapshot using OTA_SERVER_URL & OTA_ADMIN_TOKEN
    (loaded from environment or .local/ota.env; secrets are NEVER printed or logged)
  - --warn-days / --critical-days configurable thresholds with exit codes:
      0  = all ok
      10 = warning
      20 = critical / expired
  - --check-apps-config <path> validates registered apps against local profiles & signing certs
"""

from __future__ import annotations

import argparse
import datetime
import email.utils
import fnmatch
import glob
import ipaddress
import json
import os
import plistlib
import re
import socket
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

SCHEMA_VERSION = 1

EXIT_OK = 0
EXIT_WARNING = 10
EXIT_CRITICAL = 20

DEFAULT_TEAM_ID = "TEAMID1234"
DEFAULT_WARN_DAYS = 30
DEFAULT_WARN_SOON_DAYS = 14
DEFAULT_CRITICAL_DAYS = 7
DEFAULT_TIMEOUT = 6.0

DEFAULT_FAMILY_DEVICES: List[Tuple[str, str]] = [
    ("Owner-iPhone", "00008150-0000000000000001"),
    ("Family-iPhone", "00008150-0000000000000002"),
]

DEFAULT_TLS_TARGETS: List[Tuple[str, str, int]] = [
    ("public_frp", "openota.example.com", 443),
    ("public_ipv6", "ota.example.com", 20000),
]

INTERNAL_TLS_TARGETS: List[Tuple[str, str, int]] = [
    ("lan_https", "ota.example.com", 443),
    ("tailscale_https", "ota-t.example.com", 443),
]

DEFAULT_HEALTH_ENDPOINTS: List[Tuple[str, str]] = [
    ("lan_host", "http://192.168.1.100:18820/healthz"),
    ("tailscale_host", "http://100.64.0.10:18820/healthz"),
    ("public_frp", "https://openota.example.com/healthz"),
    ("public_ipv6", "https://ota.example.com:20000/healthz"),
]

DEFAULT_PROFILE_DIRS: List[str] = [
    "~/Library/Developer/Xcode/UserData/Provisioning Profiles",
    "~/Library/MobileDevice/Provisioning Profiles",
]

_IDENTITY_RE = re.compile(r'^\s*\d+\)\s+([0-9A-Fa-f]{40})\s+"([^"]+)"(?:\s+\(([^)]+)\))?\s*$')
_PEM_BLOCK_RE = re.compile(
    r"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----",
    re.DOTALL,
)
_SHA1_FP_RE = re.compile(r"SHA1 Fingerprint=([0-9A-Fa-f:]+)", re.IGNORECASE)
_BEARER_SECRET_RE = re.compile(r"(Bearer\s+)[^\s\"']+", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Time & threshold classification helpers
# ---------------------------------------------------------------------------


def utc_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def to_utc(dt: datetime.datetime) -> datetime.datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=datetime.timezone.utc)
    return dt.astimezone(datetime.timezone.utc)


def iso_utc(dt: Optional[datetime.datetime]) -> str:
    if dt is None:
        return ""
    return to_utc(dt).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_openssl_date(raw: str) -> Optional[datetime.datetime]:
    """Parse OpenSSL / LibreSSL / Python ssl date strings like 'Sep 10 16:34:57 2027 GMT'."""
    text = raw.strip()
    if not text:
        return None
    for fmt in (
        "%b %d %H:%M:%S %Y %Z",
        "%b  %d %H:%M:%S %Y %Z",
        "%b %d %H:%M:%S %Y GMT",
        "%Y-%m-%dT%H:%M:%SZ",
    ):
        try:
            dt = datetime.datetime.strptime(text, fmt)
            return dt.replace(tzinfo=datetime.timezone.utc)
        except ValueError:
            continue
    # Fallback: RFC 2822 parser or stripping trailing timezone word
    try:
        dt = email.utils.parsedate_to_datetime(text)
        if dt is not None:
            return to_utc(dt)
    except Exception:
        pass
    parts = text.split()
    if len(parts) >= 5 and parts[-1].upper() in ("GMT", "UTC"):
        cleaned = " ".join(parts[:-1])
        try:
            dt = datetime.datetime.strptime(cleaned, "%b %d %H:%M:%S %Y")
            return dt.replace(tzinfo=datetime.timezone.utc)
        except ValueError:
            pass
    return None


def days_until(expires_at: datetime.datetime, now: Optional[datetime.datetime] = None) -> int:
    """Compute whole days remaining (floor). Negative means already expired."""
    ref = to_utc(now or utc_now())
    exp = to_utc(expires_at)
    delta_seconds = (exp - ref).total_seconds()
    if delta_seconds < 0:
        # e.g., -1 second -> -1 day (already expired)
        return int(delta_seconds // 86400)
    return int(delta_seconds // 86400)


def classify_expiry(
    days_remaining: int,
    *,
    warn_days: int = DEFAULT_WARN_DAYS,
    warn_soon_days: int = DEFAULT_WARN_SOON_DAYS,
    critical_days: int = DEFAULT_CRITICAL_DAYS,
) -> str:
    """Classify remaining days into ok / warn_30d / warn_14d / critical_7d / expired."""
    if days_remaining < 0:
        return "expired"
    if days_remaining <= critical_days:
        return "critical_7d"
    effective_soon = min(warn_soon_days, warn_days)
    if effective_soon > critical_days and days_remaining <= effective_soon:
        return "warn_14d"
    if days_remaining <= warn_days:
        return "warn_30d"
    return "ok"


def expiry_status_severity(status: str) -> str:
    if status in ("expired", "critical_7d", "missing", "untrusted", "error"):
        return "critical"
    if status in ("warn_14d", "warn_30d", "warning", "unreachable", "missing_udid"):
        return "warning"
    return "ok"


def worst_severity(*severities: str) -> str:
    rank = {"ok": 0, "warning": 1, "critical": 2}
    best = "ok"
    for sev in severities:
        if rank.get(sev, 0) > rank[best]:
            best = sev
    return best


def severity_to_exit_code(severity: str) -> int:
    if severity == "critical":
        return EXIT_CRITICAL
    if severity == "warning":
        return EXIT_WARNING
    return EXIT_OK


# ---------------------------------------------------------------------------
# Subprocess & secret redaction helpers
# ---------------------------------------------------------------------------


def default_run_cmd(
    cmd: Sequence[str],
    *,
    input_bytes: Optional[bytes] = None,
    timeout: float = 15.0,
) -> Tuple[int, bytes, bytes]:
    proc = subprocess.run(
        list(cmd),
        input=input_bytes,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        check=False,
    )
    return proc.returncode, proc.stdout, proc.stderr


def redact_secrets(text: str, secrets: Sequence[str] = ()) -> str:
    cleaned = str(text or "")
    for secret in secrets:
        if secret and len(secret) >= 4:
            cleaned = cleaned.replace(secret, "[REDACTED]")
    cleaned = _BEARER_SECRET_RE.sub(r"\1[REDACTED]", cleaned)
    return cleaned


def load_env_file(path: Path) -> Dict[str, str]:
    """Load simple KEY=VALUE lines from an env file without mutating os.environ."""
    result: Dict[str, str] = {}
    if not path.is_file():
        return result
    try:
        content = path.read_text(encoding="utf-8")
    except OSError:
        return result
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        if key:
            result[key] = val
    return result


# ---------------------------------------------------------------------------
# Layer 1: Mac Keychain Code Signing Certificates
# ---------------------------------------------------------------------------


def parse_x509_subject_fields(subject_line: str) -> Dict[str, str]:
    """Parse OpenSSL / LibreSSL subject string into key->value dict (CN, OU, O, UID, C)."""
    text = subject_line.strip()
    if text.lower().startswith("subject="):
        text = text.split("=", 1)[1].strip()
    fields: Dict[str, str] = {}
    if text.startswith("/"):
        # LibreSSL / OpenSSL legacy format: /UID=.../CN=.../OU=.../O=.../C=US
        for token in text.split("/"):
            if "=" in token:
                k, v = token.split("=", 1)
                fields[k.strip()] = v.strip()
    else:
        # OpenSSL 3 comma format: UID = ..., CN = ..., OU = ...
        for token in re.split(r",\s*(?=[A-Za-z][A-Za-z0-9]*\s*=)", text):
            if "=" in token:
                k, v = token.split("=", 1)
                fields[k.strip()] = v.strip()
    return fields


def parse_openssl_x509_text(output_text: str) -> Dict[str, Any]:
    """Parse `openssl x509 -noout -subject -issuer -dates [-fingerprint -sha1] [-text]` output.

    Compatible with both macOS LibreSSL 3.x and OpenSSL 1.1/3.x.
    """
    subject_raw = ""
    issuer_raw = ""
    not_before_raw = ""
    not_after_raw = ""
    sha1 = ""
    sans: List[str] = []
    seen_sans: set = set()

    def _add_san(val: str) -> None:
        cleaned = val.strip()
        if cleaned and cleaned not in seen_sans:
            seen_sans.add(cleaned)
            sans.append(cleaned)

    lines = output_text.splitlines()
    in_san_block = False
    san_header_indent = -1
    saw_san_header = False

    for raw_line in lines:
        stripped = raw_line.strip()
        indent = len(raw_line) - len(raw_line.lstrip(" \t"))

        if not subject_raw and stripped.lower().startswith("subject="):
            subject_raw = stripped.split("=", 1)[1].strip()
            continue
        if not issuer_raw and stripped.lower().startswith("issuer="):
            issuer_raw = stripped.split("=", 1)[1].strip()
            continue
        if not not_before_raw and stripped.startswith("notBefore="):
            not_before_raw = stripped.split("=", 1)[1].strip()
            continue
        if not not_after_raw and stripped.startswith("notAfter="):
            not_after_raw = stripped.split("=", 1)[1].strip()
            continue
        if not sha1 and "fingerprint=" in stripped.lower():
            m = _SHA1_FP_RE.search(stripped)
            if m:
                sha1 = m.group(1).replace(":", "").upper()
            continue

        if "X509v3 Subject Alternative Name" in stripped:
            in_san_block = True
            saw_san_header = True
            san_header_indent = indent
            # Handle inline SAN values if present on the same line after ':'
            after_colon = stripped.split(":", 1)[1] if ":" in stripped else ""
            if after_colon.strip():
                for m in re.finditer(r"(?:DNS|IP Address):([^,\s]+)", after_colon):
                    _add_san(m.group(1))
            continue

        if in_san_block:
            if not stripped:
                in_san_block = False
                continue
            if indent > san_header_indent:
                for m in re.finditer(r"(?:DNS|IP Address):([^,\s]+)", stripped):
                    _add_san(m.group(1))
                continue
            in_san_block = False

        # Fallback for snippets that only contain SAN value lines without the X509v3 header
        if not saw_san_header and ("DNS:" in stripped or "IP Address:" in stripped):
            for m in re.finditer(r"(?:DNS|IP Address):([^,\s]+)", stripped):
                _add_san(m.group(1))

    subj_fields = parse_x509_subject_fields(subject_raw)
    issuer_fields = parse_x509_subject_fields(issuer_raw)

    return {
        "subject": subject_raw,
        "common_name": subj_fields.get("CN", ""),
        "team_ou": subj_fields.get("OU", ""),
        "organization": subj_fields.get("O", ""),
        "issuer": issuer_fields.get("CN") or issuer_raw,
        "issuer_raw": issuer_raw,
        "not_before": parse_openssl_date(not_before_raw),
        "not_after": parse_openssl_date(not_after_raw),
        "sha1": sha1,
        "sans": sans,
    }


def inspect_keychain_certificates(
    *,
    expected_team_id: str = DEFAULT_TEAM_ID,
    warn_days: int = DEFAULT_WARN_DAYS,
    warn_soon_days: int = DEFAULT_WARN_SOON_DAYS,
    critical_days: int = DEFAULT_CRITICAL_DAYS,
    now: Optional[datetime.datetime] = None,
    run_cmd: Callable[..., Tuple[int, bytes, bytes]] = default_run_cmd,
) -> Dict[str, Any]:
    ref_now = to_utc(now or utc_now())
    try:
        rc, out, err = run_cmd(["security", "find-identity", "-v", "-p", "codesigning"])
    except FileNotFoundError:
        return {
            "keychain_accessible": False,
            "error": "macOS `security` command not found",
            "expected_team_id": expected_team_id,
            "team_identity_present": False,
            "items": [],
        }
    except Exception as exc:
        return {
            "keychain_accessible": False,
            "error": f"security find-identity failed: {exc}",
            "expected_team_id": expected_team_id,
            "team_identity_present": False,
            "items": [],
        }

    out_text = out.decode("utf-8", errors="replace")
    err_text = err.decode("utf-8", errors="replace").strip()

    if rc != 0:
        hint = err_text or f"exit code {rc}"
        if "interaction is not allowed" in hint.lower() or "errsecinteractionnotallowed" in hint.lower():
            hint = f"Keychain locked ({hint})"
        return {
            "keychain_accessible": False,
            "error": hint,
            "expected_team_id": expected_team_id,
            "team_identity_present": False,
            "items": [],
        }

    identities: List[Tuple[str, str, str]] = []
    for line in out_text.splitlines():
        m = _IDENTITY_RE.match(line)
        if m:
            sha1 = m.group(1).upper()
            name = m.group(2)
            note = m.group(3) or ""
            identities.append((sha1, name, note))

    items: List[Dict[str, Any]] = []
    team_identity_present = False
    seen_sha1: set = set()

    for sha1, name, note in identities:
        if sha1 in seen_sha1:
            continue
        seen_sha1.add(sha1)

        parsed_cert: Optional[Dict[str, Any]] = None
        cert_error: Optional[str] = None

        try:
            c_rc, c_out, c_err = run_cmd(["security", "find-certificate", "-a", "-c", name, "-p"])
            if c_rc == 0 and c_out:
                pem_blocks = _PEM_BLOCK_RE.findall(c_out.decode("utf-8", errors="replace"))
                fallback_parsed: Optional[Dict[str, Any]] = None
                for pem in pem_blocks:
                    o_rc, o_out, o_err = run_cmd(
                        [
                            "openssl",
                            "x509",
                            "-noout",
                            "-subject",
                            "-issuer",
                            "-dates",
                            "-fingerprint",
                            "-sha1",
                        ],
                        input_bytes=pem.encode("utf-8"),
                    )
                    if o_rc == 0:
                        info = parse_openssl_x509_text(o_out.decode("utf-8", errors="replace"))
                        if fallback_parsed is None:
                            fallback_parsed = info
                        if info.get("sha1") == sha1:
                            parsed_cert = info
                            break
                if parsed_cert is None:
                    parsed_cert = fallback_parsed
                if parsed_cert is None:
                    cert_error = "Could not parse PEM certificate with openssl x509"
            else:
                cert_error = c_err.decode("utf-8", errors="replace").strip() or "Certificate PEM not found in keychain"
        except Exception as exc:
            cert_error = f"openssl x509 inspection failed: {exc}"

        if parsed_cert is not None and parsed_cert.get("not_after") is not None:
            exp_dt = parsed_cert["not_after"]
            nb_dt = parsed_cert.get("not_before")
            rem = days_until(exp_dt, ref_now)
            status = classify_expiry(
                rem,
                warn_days=warn_days,
                warn_soon_days=warn_soon_days,
                critical_days=critical_days,
            )
            team_ou = parsed_cert.get("team_ou", "")
            subject = parsed_cert.get("subject", "")
            issuer = parsed_cert.get("issuer", "")
            if team_ou == expected_team_id and status != "expired" and not note:
                team_identity_present = True
            items.append(
                {
                    "name": name,
                    "subject": subject,
                    "team_ou": team_ou,
                    "issuer": issuer,
                    "sha1": sha1,
                    "not_before": iso_utc(nb_dt),
                    "not_after": iso_utc(exp_dt),
                    "days_remaining": rem,
                    "status": status,
                    "valid_identity_note": note or None,
                    "matches_expected_team": team_ou == expected_team_id,
                    "error": cert_error,
                }
            )
        else:
            items.append(
                {
                    "name": name,
                    "subject": "",
                    "team_ou": "",
                    "issuer": "",
                    "sha1": sha1,
                    "not_before": "",
                    "not_after": "",
                    "days_remaining": None,
                    "status": "error",
                    "valid_identity_note": note or None,
                    "matches_expected_team": False,
                    "error": cert_error or "Unknown certificate error",
                }
            )

    return {
        "keychain_accessible": True,
        "error": None,
        "expected_team_id": expected_team_id,
        "team_identity_present": team_identity_present,
        "items": items,
    }


# ---------------------------------------------------------------------------
# Layer 2: Xcode Provisioning Profiles
# ---------------------------------------------------------------------------


def classify_profile_type(plist_data: Mapping[str, Any]) -> Tuple[str, bool]:
    """Return (profile_type, is_ios_ota_relevant)."""
    platforms = [str(p) for p in plist_data.get("Platform", [])]
    entitlements = plist_data.get("Entitlements") or {}
    get_task_allow = bool(entitlements.get("get-task-allow", False))
    devices = plist_data.get("ProvisionedDevices") or []
    provisions_all = bool(plist_data.get("ProvisionsAllDevices", False))

    platforms_lower = {p.lower() for p in platforms}
    if platforms_lower and "ios" not in platforms_lower:
        if "tvos" in platforms_lower:
            return "tvos", False
        if "osx" in platforms_lower or "macos" in platforms_lower:
            return "macos", False
        return platforms[0].lower(), False

    if provisions_all:
        return "enterprise", True
    if devices:
        if get_task_allow:
            return "development", True
        return "ad_hoc", True
    return "app_store", False


def extract_bundle_id_pattern(app_id: str, team_ids: Sequence[str]) -> str:
    if not app_id:
        return ""
    for tid in team_ids:
        prefix = f"{tid}."
        if app_id.startswith(prefix):
            return app_id[len(prefix) :]
    if "." in app_id:
        return app_id.split(".", 1)[1]
    return app_id


def parse_mobileprovision_plist(
    plist_data: Mapping[str, Any],
    *,
    file_path: str,
    family_devices: Sequence[Tuple[str, str]],
    expected_team_id: str = DEFAULT_TEAM_ID,
    warn_days: int = DEFAULT_WARN_DAYS,
    warn_soon_days: int = DEFAULT_WARN_SOON_DAYS,
    critical_days: int = DEFAULT_CRITICAL_DAYS,
    now: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    ref_now = to_utc(now or utc_now())
    name = str(plist_data.get("Name") or Path(file_path).stem)
    uuid_str = str(plist_data.get("UUID") or Path(file_path).stem)
    team_ids = [str(t) for t in plist_data.get("TeamIdentifier", [])]
    team_name = str(plist_data.get("TeamName") or "")
    platforms = [str(p) for p in plist_data.get("Platform", [])]
    entitlements = plist_data.get("Entitlements") or {}
    app_id = str(entitlements.get("application-identifier") or entitlements.get("com.apple.application-identifier") or "")
    bundle_pattern = extract_bundle_id_pattern(app_id, team_ids)
    devices = [str(d) for d in plist_data.get("ProvisionedDevices", [])]
    provisions_all = bool(plist_data.get("ProvisionsAllDevices", False))
    profile_type, is_ios_ota = classify_profile_type(plist_data)

    creation_dt = plist_data.get("CreationDate")
    expiration_dt = plist_data.get("ExpirationDate")
    if isinstance(expiration_dt, datetime.datetime):
        rem = days_until(expiration_dt, ref_now)
        expiry_status = classify_expiry(
            rem,
            warn_days=warn_days,
            warn_soon_days=warn_soon_days,
            critical_days=critical_days,
        )
        exp_iso = iso_utc(expiration_dt)
    else:
        rem = None
        expiry_status = "error"
        exp_iso = ""

    created_iso = iso_utc(creation_dt) if isinstance(creation_dt, datetime.datetime) else ""

    device_set = {d.upper() for d in devices}
    coverage: Dict[str, bool] = {}
    missing_devices: List[Dict[str, str]] = []
    if is_ios_ota:
        for label, udid in family_devices:
            covered = provisions_all or (udid.upper() in device_set)
            coverage[label] = covered
            if not covered:
                missing_devices.append({"name": label, "udid": udid})

    covers_all_family = (not is_ios_ota) or (len(missing_devices) == 0)

    return {
        "uuid": uuid_str,
        "name": name,
        "filename": Path(file_path).name,
        "path": str(file_path),
        "team_ids": team_ids,
        "team_name": team_name,
        "matches_expected_team": expected_team_id in team_ids,
        "app_id": app_id,
        "bundle_id_pattern": bundle_pattern,
        "platforms": platforms,
        "profile_type": profile_type,
        "is_ios_ota_relevant": is_ios_ota,
        "creation_date": created_iso,
        "expiration_date": exp_iso,
        "days_remaining": rem,
        "status": expiry_status,
        "provisioned_device_count": len(devices),
        "provisioned_devices": devices,
        "provisions_all_devices": provisions_all,
        "family_device_coverage": coverage,
        "missing_family_devices": missing_devices,
        "covers_all_family_devices": covers_all_family,
    }


def inspect_provisioning_profiles(
    *,
    profile_dirs: Optional[Sequence[str]] = None,
    family_devices: Sequence[Tuple[str, str]] = DEFAULT_FAMILY_DEVICES,
    expected_team_id: str = DEFAULT_TEAM_ID,
    warn_days: int = DEFAULT_WARN_DAYS,
    warn_soon_days: int = DEFAULT_WARN_SOON_DAYS,
    critical_days: int = DEFAULT_CRITICAL_DAYS,
    now: Optional[datetime.datetime] = None,
    run_cmd: Callable[..., Tuple[int, bytes, bytes]] = default_run_cmd,
) -> Dict[str, Any]:
    dirs_to_scan = list(profile_dirs) if profile_dirs is not None else list(DEFAULT_PROFILE_DIRS)
    expanded_dirs: List[str] = []
    files: List[str] = []
    seen_paths: set = set()

    for raw_dir in dirs_to_scan:
        expanded = os.path.expanduser(raw_dir)
        expanded_dirs.append(expanded)
        if os.path.isdir(expanded):
            for path in sorted(glob.glob(os.path.join(expanded, "*.mobileprovision"))):
                real = os.path.realpath(path)
                if real not in seen_paths:
                    seen_paths.add(real)
                    files.append(path)

    items: List[Dict[str, Any]] = []
    parse_errors: List[Dict[str, str]] = []

    for path in files:
        try:
            rc, out, err = run_cmd(["security", "cms", "-D", "-i", path])
            if rc != 0 or not out:
                parse_errors.append(
                    {
                        "path": path,
                        "error": err.decode("utf-8", errors="replace").strip() or f"security cms exit {rc}",
                    }
                )
                continue
            pl = plistlib.loads(out)
            items.append(
                parse_mobileprovision_plist(
                    pl,
                    file_path=path,
                    family_devices=family_devices,
                    expected_team_id=expected_team_id,
                    warn_days=warn_days,
                    warn_soon_days=warn_soon_days,
                    critical_days=critical_days,
                    now=now,
                )
            )
        except Exception as exc:
            parse_errors.append({"path": path, "error": str(exc)})

    ios_ota_items = [p for p in items if p["is_ios_ota_relevant"] and p["matches_expected_team"]]
    active_ios_ota = [p for p in ios_ota_items if p["status"] != "expired"]
    expired_items = [p for p in items if p["status"] == "expired"]
    missing_udid_items = [p for p in active_ios_ota if not p["covers_all_family_devices"]]

    return {
        "search_dirs": expanded_dirs,
        "total": len(items),
        "ios_ota_count": len(ios_ota_items),
        "active_ios_ota_count": len(active_ios_ota),
        "missing_family_udid_count": len(missing_udid_items),
        "expired_count": len(expired_items),
        "parse_errors": parse_errors,
        "items": items,
    }


# ---------------------------------------------------------------------------
# Optional Apps Config Validation (--check-apps-config)
# ---------------------------------------------------------------------------


def load_apps_config(path: Path) -> Tuple[List[Dict[str, Any]], Dict[str, str], List[str], str]:
    """Parse cli/apps.json (dict or list format).

    Returns (apps_list, device_labels_map, default_required_udids, default_team_id).
    """
    raw = json.loads(path.read_text(encoding="utf-8"))
    device_labels: Dict[str, str] = {}
    default_required_udids: List[str] = []
    default_team_id = DEFAULT_TEAM_ID
    apps_list: List[Dict[str, Any]] = []

    if isinstance(raw, dict):
        default_team_id = str(raw.get("default_team_id") or DEFAULT_TEAM_ID)
        if isinstance(raw.get("device_labels"), dict):
            device_labels = {str(k): str(v) for k, v in raw["device_labels"].items()}
        if isinstance(raw.get("default_required_udids"), list):
            default_required_udids = [str(u) for u in raw["default_required_udids"]]
        raw_apps = raw.get("apps")
        if isinstance(raw_apps, dict):
            for slug_key, app_obj in raw_apps.items():
                if isinstance(app_obj, dict):
                    entry = dict(app_obj)
                    entry.setdefault("slug", str(slug_key))
                    apps_list.append(entry)
        elif isinstance(raw_apps, list):
            for app_obj in raw_apps:
                if isinstance(app_obj, dict):
                    apps_list.append(dict(app_obj))
    elif isinstance(raw, list):
        for app_obj in raw:
            if isinstance(app_obj, dict):
                apps_list.append(dict(app_obj))

    return apps_list, device_labels, default_required_udids, default_team_id


def profile_matches_bundle_id(bundle_pattern: str, bundle_id: str) -> bool:
    if not bundle_pattern or not bundle_id:
        return False
    if bundle_pattern == bundle_id:
        return True
    if "*" in bundle_pattern:
        return fnmatch.fnmatchcase(bundle_id, bundle_pattern)
    return False


def validate_apps_against_local_state(
    apps_config_path: Path,
    *,
    certs_section: Mapping[str, Any],
    profiles_section: Mapping[str, Any],
    family_devices: Sequence[Tuple[str, str]] = DEFAULT_FAMILY_DEVICES,
) -> Dict[str, Any]:
    if not apps_config_path.is_file():
        return {
            "config_path": str(apps_config_path),
            "checked": False,
            "error": f"Apps config file not found: {apps_config_path}",
            "items": [],
        }

    try:
        apps_list, device_labels, default_udids, default_team = load_apps_config(apps_config_path)
    except Exception as exc:
        return {
            "config_path": str(apps_config_path),
            "checked": False,
            "error": f"Failed to parse apps config: {exc}",
            "items": [],
        }

    udid_to_name = {udid.upper(): name for name, udid in family_devices}
    for udid, name in device_labels.items():
        udid_to_name[udid.upper()] = name

    cert_items = certs_section.get("items", [])
    profile_items = profiles_section.get("items", [])

    results: List[Dict[str, Any]] = []
    for app in apps_list:
        slug = str(app.get("slug") or "")
        display_name = str(app.get("display_name") or slug)
        bundle_id = str(app.get("bundle_id") or "")
        team_id = str(app.get("team_id") or default_team)
        audience = str(app.get("audience") or "family")
        method = str(app.get("method") or "debugging")

        req_udids = app.get("required_udids")
        if isinstance(req_udids, list) and req_udids:
            expected_udids = [str(u) for u in req_udids]
        elif default_udids:
            expected_udids = list(default_udids)
        elif audience == "owner_only" and family_devices:
            expected_udids = [family_devices[0][1]]
        else:
            expected_udids = [u for _, u in family_devices]

        has_team_cert = any(
            c.get("team_ou") == team_id and c.get("status") not in ("expired", "error")
            for c in cert_items
        )

        # Match iOS OTA relevant profiles for this team & bundle_id (exact preferred over wildcard)
        matching_profiles = [
            p
            for p in profile_items
            if p.get("is_ios_ota_relevant")
            and team_id in (p.get("team_ids") or [])
            and profile_matches_bundle_id(str(p.get("bundle_id_pattern") or ""), bundle_id)
        ]
        # Prefer exact bundle match, then non-expired, then longest remaining days
        matching_profiles.sort(
            key=lambda p: (
                p.get("bundle_id_pattern") == bundle_id,
                p.get("status") != "expired",
                p.get("days_remaining") if p.get("days_remaining") is not None else -99999,
            ),
            reverse=True,
        )

        best_profile = matching_profiles[0] if matching_profiles else None
        issues: List[str] = []
        severity = "ok"

        if not has_team_cert:
            issues.append(f"Missing valid signing certificate for Team {team_id}")
            severity = "critical"

        missing_udids: List[Dict[str, str]] = []
        matched_profile_summary: Optional[Dict[str, Any]] = None

        if best_profile is None:
            issues.append(f"No matching iOS provisioning profile found for {bundle_id} (Team {team_id})")
            severity = "critical"
        else:
            matched_profile_summary = {
                "name": best_profile["name"],
                "uuid": best_profile["uuid"],
                "bundle_id_pattern": best_profile["bundle_id_pattern"],
                "profile_type": best_profile["profile_type"],
                "expiration_date": best_profile["expiration_date"],
                "days_remaining": best_profile["days_remaining"],
                "status": best_profile["status"],
                "is_wildcard": "*" in str(best_profile["bundle_id_pattern"]),
            }
            prof_sev = expiry_status_severity(str(best_profile["status"]))
            severity = worst_severity(severity, prof_sev)
            if prof_sev != "ok":
                issues.append(
                    f"Matching profile '{best_profile['name']}' status is {best_profile['status']} "
                    f"({best_profile['days_remaining']}d)"
                )

            if not best_profile.get("provisions_all_devices"):
                prov_set = {u.upper() for u in best_profile.get("provisioned_devices", [])}
                for udid in expected_udids:
                    if udid.upper() not in prov_set:
                        missing_udids.append(
                            {"name": udid_to_name.get(udid.upper(), udid), "udid": udid}
                        )
                if missing_udids:
                    names = ", ".join(m["name"] for m in missing_udids)
                    issues.append(f"Matching profile missing required device(s): {names}")
                    severity = worst_severity(severity, "warning")

        results.append(
            {
                "slug": slug,
                "display_name": display_name,
                "bundle_id": bundle_id,
                "team_id": team_id,
                "audience": audience,
                "method": method,
                "has_team_cert": has_team_cert,
                "matched_profile": matched_profile_summary,
                "missing_required_devices": missing_udids,
                "status": severity,
                "issues": issues,
            }
        )

    return {
        "config_path": str(apps_config_path),
        "checked": True,
        "error": None,
        "items": results,
    }


# ---------------------------------------------------------------------------
# Layer 3: Public & Internal TLS Certificates
# ---------------------------------------------------------------------------


def _extract_peer_name_dict(rdn_tuples: Any) -> Dict[str, str]:
    out: Dict[str, str] = {}
    if not rdn_tuples:
        return out
    for rdn in rdn_tuples:
        for k, v in rdn:
            out[str(k)] = str(v)
    return out


def parse_der_cert_with_openssl(
    der_bytes: bytes,
    *,
    run_cmd: Callable[..., Tuple[int, bytes, bytes]] = default_run_cmd,
) -> Optional[Dict[str, Any]]:
    """Decode a DER-encoded X.509 certificate using LibreSSL + OpenSSL compatible flags."""
    if not der_bytes:
        return None
    commands = [
        ["openssl", "x509", "-inform", "DER", "-noout", "-subject", "-issuer", "-dates", "-text"],
        ["openssl", "x509", "-inform", "DER", "-noout", "-subject", "-issuer", "-dates"],
    ]
    for cmd in commands:
        try:
            rc, out, _ = run_cmd(cmd, input_bytes=der_bytes, timeout=10.0)
            if rc == 0 and out:
                return parse_openssl_x509_text(out.decode("utf-8", errors="replace"))
        except Exception:
            continue
    return None


def _inspect_unverified_der_cert(
    host: str,
    port: int,
    timeout: float,
    run_cmd: Callable[..., Tuple[int, bytes, bytes]],
) -> Optional[Dict[str, Any]]:
    """Fallback when TLS verification fails (e.g. expired/self-signed) to still extract cert dates."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            with ctx.wrap_socket(sock, server_hostname=host) as ssock:
                der_bytes = ssock.getpeercert(binary_form=True)
    except Exception:
        return None
    if not der_bytes:
        return None
    return parse_der_cert_with_openssl(der_bytes, run_cmd=run_cmd)


def inspect_single_tls_endpoint(
    label: str,
    host: str,
    port: int,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    warn_days: int = DEFAULT_WARN_DAYS,
    warn_soon_days: int = DEFAULT_WARN_SOON_DAYS,
    critical_days: int = DEFAULT_CRITICAL_DAYS,
    now: Optional[datetime.datetime] = None,
    run_cmd: Callable[..., Tuple[int, bytes, bytes]] = default_run_cmd,
) -> Dict[str, Any]:
    ref_now = to_utc(now or utc_now())
    target = f"{host}:{port}"

    try:
        ctx = ssl.create_default_context()
        with socket.create_connection((host, port), timeout=timeout) as sock:
            with ctx.wrap_socket(sock, server_hostname=host) as ssock:
                cert = ssock.getpeercert()
                tls_version = ssock.version() or ""
    except ssl.SSLCertVerificationError as exc:
        verify_err = str(exc)
        fallback = _inspect_unverified_der_cert(host, port, timeout, run_cmd)
        if fallback and fallback.get("not_after") is not None:
            exp_dt = fallback["not_after"]
            rem = days_until(exp_dt, ref_now)
            status = "expired" if rem < 0 else "untrusted"
            return {
                "label": label,
                "target": target,
                "host": host,
                "port": port,
                "reachable": True,
                "trusted": False,
                "tls_version": "",
                "subject": fallback.get("common_name") or fallback.get("subject", ""),
                "issuer": fallback.get("issuer", ""),
                "sans": fallback.get("sans", []),
                "not_before": iso_utc(fallback.get("not_before")),
                "not_after": iso_utc(exp_dt),
                "days_remaining": rem,
                "status": status,
                "error": verify_err,
            }
        return {
            "label": label,
            "target": target,
            "host": host,
            "port": port,
            "reachable": True,
            "trusted": False,
            "tls_version": "",
            "subject": "",
            "issuer": "",
            "sans": [],
            "not_before": "",
            "not_after": "",
            "days_remaining": None,
            "status": "untrusted",
            "error": verify_err,
        }
    except ssl.SSLError as exc:
        msg = str(exc)
        hint = msg
        if "unrecognized_name" in msg.lower() or "unrecognized name" in msg.lower():
            hint = f"TLS SNI not configured on proxy yet ({msg})"
        return {
            "label": label,
            "target": target,
            "host": host,
            "port": port,
            "reachable": False,
            "trusted": False,
            "tls_version": "",
            "subject": "",
            "issuer": "",
            "sans": [],
            "not_before": "",
            "not_after": "",
            "days_remaining": None,
            "status": "unreachable",
            "error": hint,
        }
    except (socket.gaierror, socket.timeout, TimeoutError, ConnectionRefusedError, OSError) as exc:
        return {
            "label": label,
            "target": target,
            "host": host,
            "port": port,
            "reachable": False,
            "trusted": False,
            "tls_version": "",
            "subject": "",
            "issuer": "",
            "sans": [],
            "not_before": "",
            "not_after": "",
            "days_remaining": None,
            "status": "unreachable",
            "error": f"{type(exc).__name__}: {exc}",
        }

    subj = _extract_peer_name_dict(cert.get("subject"))
    iss = _extract_peer_name_dict(cert.get("issuer"))
    sans = [str(val) for typ, val in cert.get("subjectAltName", ()) if typ == "DNS"]
    nb_dt = parse_openssl_date(str(cert.get("notBefore") or ""))
    na_dt = parse_openssl_date(str(cert.get("notAfter") or ""))

    if na_dt is not None:
        rem = days_until(na_dt, ref_now)
        status = classify_expiry(
            rem,
            warn_days=warn_days,
            warn_soon_days=warn_soon_days,
            critical_days=critical_days,
        )
    else:
        rem = None
        status = "error"

    return {
        "label": label,
        "target": target,
        "host": host,
        "port": port,
        "reachable": True,
        "trusted": True,
        "tls_version": tls_version,
        "subject": subj.get("commonName", ""),
        "issuer": iss.get("commonName") or iss.get("organizationName", ""),
        "sans": sans,
        "not_before": iso_utc(nb_dt),
        "not_after": iso_utc(na_dt),
        "days_remaining": rem,
        "status": status,
        "error": None,
    }


def inspect_tls_endpoints(
    targets: Sequence[Tuple[str, str, int]],
    *,
    timeout: float = DEFAULT_TIMEOUT,
    warn_days: int = DEFAULT_WARN_DAYS,
    warn_soon_days: int = DEFAULT_WARN_SOON_DAYS,
    critical_days: int = DEFAULT_CRITICAL_DAYS,
    now: Optional[datetime.datetime] = None,
    run_cmd: Callable[..., Tuple[int, bytes, bytes]] = default_run_cmd,
    skip: bool = False,
) -> Dict[str, Any]:
    if skip:
        return {"skipped": True, "items": []}
    items = [
        inspect_single_tls_endpoint(
            label,
            host,
            port,
            timeout=timeout,
            warn_days=warn_days,
            warn_soon_days=warn_soon_days,
            critical_days=critical_days,
            now=now,
            run_cmd=run_cmd,
        )
        for label, host, port in targets
    ]
    return {"skipped": False, "items": items}


# ---------------------------------------------------------------------------
# Layer 4: OTA Service Health (/healthz)
# ---------------------------------------------------------------------------


def _is_direct_private_host(url: str) -> bool:
    """Return True if URL targets loopback, RFC1918 LAN, or Tailscale CGNAT (100.64.0.0/10)."""
    try:
        host = (urllib.parse.urlsplit(url).hostname or "").strip().lower()
    except ValueError:
        return False
    if not host:
        return False
    if host in ("localhost", "localhost.localdomain") or host.endswith(".local") or host.endswith(".lan"):
        return True
    try:
        ip = ipaddress.ip_address(host)
        cgnat = ipaddress.ip_network("100.64.0.0/10")
        return ip.is_loopback or ip.is_private or (ip.version == 4 and ip in cgnat)
    except ValueError:
        return False


def _urlopen_smart(req: urllib.request.Request, timeout: float):
    """Bypass system HTTP proxies for LAN / loopback / Tailscale direct connections."""
    if _is_direct_private_host(req.full_url):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        return opener.open(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout)


def probe_health_endpoint(
    label: str,
    url: str,
    *,
    timeout: float = DEFAULT_TIMEOUT,
) -> Dict[str, Any]:
    start = time.monotonic()
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": "XiaobaiOTA-Doctor/1.0",
        },
        method="GET",
    )
    try:
        with _urlopen_smart(req, timeout=timeout) as resp:
            http_status = int(getattr(resp, "status", None) or resp.getcode())
            body_raw = resp.read(4096).decode("utf-8", errors="replace").strip()
            latency_ms = round((time.monotonic() - start) * 1000.0, 1)
            ok_body = False
            try:
                parsed = json.loads(body_raw)
                ok_body = isinstance(parsed, dict) and parsed.get("status") == "ok"
            except ValueError:
                ok_body = False
            if http_status == 200 and ok_body:
                return {
                    "label": label,
                    "url": url,
                    "reachable": True,
                    "http_status": http_status,
                    "latency_ms": latency_ms,
                    "status": "ok",
                    "error": None,
                }
            return {
                "label": label,
                "url": url,
                "reachable": True,
                "http_status": http_status,
                "latency_ms": latency_ms,
                "status": "error",
                "error": f"Unexpected /healthz response (HTTP {http_status})",
            }
    except urllib.error.HTTPError as exc:
        latency_ms = round((time.monotonic() - start) * 1000.0, 1)
        return {
            "label": label,
            "url": url,
            "reachable": True,
            "http_status": int(exc.code),
            "latency_ms": latency_ms,
            "status": "error",
            "error": f"HTTP {exc.code}: {exc.reason}",
        }
    except Exception as exc:
        latency_ms = round((time.monotonic() - start) * 1000.0, 1)
        return {
            "label": label,
            "url": url,
            "reachable": False,
            "http_status": None,
            "latency_ms": latency_ms,
            "status": "unreachable",
            "error": str(getattr(exc, "reason", exc)),
        }


def inspect_service_health(
    endpoints: Sequence[Tuple[str, str]],
    *,
    timeout: float = DEFAULT_TIMEOUT,
    skip: bool = False,
) -> Dict[str, Any]:
    if skip:
        return {"skipped": True, "items": []}
    items = [probe_health_endpoint(label, url, timeout=timeout) for label, url in endpoints]
    return {"skipped": False, "items": items}


# ---------------------------------------------------------------------------
# Report Assembly, Alert Aggregation & Server Reporting
# ---------------------------------------------------------------------------


def build_health_report(
    *,
    certs_section: Dict[str, Any],
    profiles_section: Dict[str, Any],
    apps_validation: Dict[str, Any],
    tls_section: Dict[str, Any],
    services_section: Dict[str, Any],
    expected_team_id: str = DEFAULT_TEAM_ID,
    family_devices: Sequence[Tuple[str, str]] = DEFAULT_FAMILY_DEVICES,
    warn_days: int = DEFAULT_WARN_DAYS,
    warn_soon_days: int = DEFAULT_WARN_SOON_DAYS,
    critical_days: int = DEFAULT_CRITICAL_DAYS,
    strict_all_profiles: bool = False,
    strict_network: bool = False,
    now: Optional[datetime.datetime] = None,
    hostname: Optional[str] = None,
) -> Dict[str, Any]:
    ref_now = to_utc(now or utc_now())
    ts = iso_utc(ref_now)
    host = hostname or socket.gethostname()
    alerts: List[Dict[str, Any]] = []
    overall = "ok"

    # 1) Certificates evaluation
    cert_items = certs_section.get("items", [])
    certs_valid = 0
    certs_warn = 0
    certs_crit = 0

    if not certs_section.get("keychain_accessible"):
        overall = worst_severity(overall, "critical")
        certs_crit += 1
        alerts.append(
            {
                "name": "Mac Keychain",
                "kind": "certificate",
                "severity": "critical",
                "status": "error",
                "days_remaining": None,
                "expires_at": "",
                "message": certs_section.get("error") or "Keychain unavailable",
            }
        )
    elif not certs_section.get("team_identity_present"):
        overall = worst_severity(overall, "critical")
        certs_crit += 1
        alerts.append(
            {
                "name": f"Team {expected_team_id} Signing Certificate",
                "kind": "certificate",
                "severity": "critical",
                "status": "missing",
                "days_remaining": None,
                "expires_at": "",
                "message": f"No valid code signing identity found for Team {expected_team_id}",
            }
        )

    for cert in cert_items:
        st = str(cert.get("status") or "error")
        sev = expiry_status_severity(st)
        if st == "ok":
            certs_valid += 1
        elif sev == "warning":
            certs_valid += 1
            certs_warn += 1
        else:
            certs_crit += 1

        if sev != "ok":
            overall = worst_severity(overall, sev)
            alerts.append(
                {
                    "name": cert.get("name") or cert.get("sha1") or "Unknown Cert",
                    "kind": "certificate",
                    "severity": sev,
                    "status": st,
                    "days_remaining": cert.get("days_remaining"),
                    "expires_at": cert.get("not_after", ""),
                    "message": cert.get("error")
                    or f"Code signing certificate {st} (Team {cert.get('team_ou') or '?'})",
                }
            )

    # 2) Provisioning profiles evaluation
    prof_items = profiles_section.get("items", [])
    ios_ota_team_profiles = [
        p for p in prof_items if p.get("is_ios_ota_relevant") and p.get("matches_expected_team")
    ]
    active_ios_ota = [p for p in ios_ota_team_profiles if p.get("status") != "expired"]
    apps_checked = bool(apps_validation.get("checked"))

    if not apps_checked:
        if ios_ota_team_profiles and not active_ios_ota:
            overall = worst_severity(overall, "critical")
            alerts.append(
                {
                    "name": f"Team {expected_team_id} iOS Provisioning Profiles",
                    "kind": "provisioning_profile",
                    "severity": "critical",
                    "status": "expired",
                    "days_remaining": min(
                        (p["days_remaining"] for p in ios_ota_team_profiles if p["days_remaining"] is not None),
                        default=-1,
                    ),
                    "expires_at": "",
                    "message": "All local iOS OTA provisioning profiles are expired",
                }
            )
        elif not ios_ota_team_profiles and prof_items:
            overall = worst_severity(overall, "warning")
            alerts.append(
                {
                    "name": f"Team {expected_team_id} iOS Provisioning Profiles",
                    "kind": "provisioning_profile",
                    "severity": "warning",
                    "status": "missing",
                    "days_remaining": None,
                    "expires_at": "",
                    "message": f"No iOS development/ad-hoc provisioning profiles found for Team {expected_team_id}",
                }
            )

        for prof in ios_ota_team_profiles:
            st = str(prof.get("status") or "error")
            sev = expiry_status_severity(st)
            if st == "expired":
                # Expired historical profiles when other active profiles exist -> warning unless strict
                eff_sev = "critical" if (strict_all_profiles or not active_ios_ota) else "warning"
                overall = worst_severity(overall, eff_sev)
                alerts.append(
                    {
                        "name": prof["name"],
                        "kind": "provisioning_profile",
                        "severity": eff_sev,
                        "status": "expired",
                        "days_remaining": prof.get("days_remaining"),
                        "expires_at": prof.get("expiration_date", ""),
                        "message": f"Provisioning profile expired ({prof['bundle_id_pattern']}); consider refreshing or cleaning stale file",
                    }
                )
            elif sev != "ok":
                overall = worst_severity(overall, sev)
                alerts.append(
                    {
                        "name": prof["name"],
                        "kind": "provisioning_profile",
                        "severity": sev,
                        "status": st,
                        "days_remaining": prof.get("days_remaining"),
                        "expires_at": prof.get("expiration_date", ""),
                        "message": f"Provisioning profile nearing expiry ({prof['bundle_id_pattern']})",
                    }
                )

            if st != "expired" and not prof.get("covers_all_family_devices"):
                missing_names = ", ".join(m["name"] for m in prof.get("missing_family_devices", []))
                overall = worst_severity(overall, "warning")
                alerts.append(
                    {
                        "name": prof["name"],
                        "kind": "provisioning_profile",
                        "severity": "warning",
                        "status": "missing_udid",
                        "days_remaining": prof.get("days_remaining"),
                        "expires_at": prof.get("expiration_date", ""),
                        "message": f"Missing family device UDID(s): {missing_names}",
                    }
                )

    # 3) Registered Apps Config validation (when --check-apps-config provided)
    if apps_validation.get("error"):
        overall = worst_severity(overall, "critical")
        alerts.append(
            {
                "name": str(apps_validation.get("config_path") or "apps-config"),
                "kind": "app_config",
                "severity": "critical",
                "status": "error",
                "days_remaining": None,
                "expires_at": "",
                "message": str(apps_validation["error"]),
            }
        )
    for app_res in apps_validation.get("items", []):
        st = str(app_res.get("status") or "ok")
        if st != "ok":
            overall = worst_severity(overall, st)
            mp = app_res.get("matched_profile") or {}
            alerts.append(
                {
                    "name": f"{app_res['display_name']} ({app_res['bundle_id']})",
                    "kind": "app_config",
                    "severity": st,
                    "status": mp.get("status") if mp else "missing",
                    "days_remaining": mp.get("days_remaining") if mp else None,
                    "expires_at": mp.get("expiration_date", "") if mp else "",
                    "message": "; ".join(app_res.get("issues") or ["App profile validation issue"]),
                }
            )

    # 4) TLS certificates evaluation
    tls_ok = 0
    tls_warn = 0
    tls_crit = 0
    tls_unreach = 0
    for item in tls_section.get("items", []):
        st = str(item.get("status") or "error")
        if st == "ok":
            tls_ok += 1
        elif st == "unreachable":
            tls_unreach += 1
            eff_sev = "critical" if strict_network else "warning"
            overall = worst_severity(overall, eff_sev)
            alerts.append(
                {
                    "name": f"TLS {item['target']} ({item['label']})",
                    "kind": "tls",
                    "severity": eff_sev,
                    "status": "unreachable",
                    "days_remaining": None,
                    "expires_at": "",
                    "message": item.get("error") or "TLS endpoint unreachable",
                }
            )
        else:
            sev = expiry_status_severity(st)
            if sev == "critical":
                tls_crit += 1
            else:
                tls_warn += 1
            overall = worst_severity(overall, sev)
            alerts.append(
                {
                    "name": f"TLS {item['target']} ({item['label']})",
                    "kind": "tls",
                    "severity": sev,
                    "status": st,
                    "days_remaining": item.get("days_remaining"),
                    "expires_at": item.get("not_after", ""),
                    "message": item.get("error")
                    or f"TLS certificate {st} (Issuer: {item.get('issuer') or '?'})",
                }
            )

    # 5) Service /healthz evaluation
    svc_items = services_section.get("items", [])
    svc_ok = sum(1 for s in svc_items if s.get("status") == "ok")
    if not services_section.get("skipped") and svc_items:
        if svc_ok == 0:
            eff_sev = "critical" if strict_network else "warning"
            overall = worst_severity(overall, eff_sev)
            alerts.append(
                {
                    "name": "OTA Service /healthz",
                    "kind": "service",
                    "severity": eff_sev,
                    "status": "unreachable",
                    "days_remaining": None,
                    "expires_at": "",
                    "message": f"0/{len(svc_items)} OTA health endpoints reachable",
                }
            )
        else:
            for svc in svc_items:
                if svc.get("status") == "error":
                    overall = worst_severity(overall, "warning")
                    alerts.append(
                        {
                            "name": f"Service {svc['label']}",
                            "kind": "service",
                            "severity": "warning",
                            "status": "error",
                            "days_remaining": None,
                            "expires_at": "",
                            "message": svc.get("error") or "Health endpoint returned error",
                        }
                    )

    alerts_crit = sum(1 for a in alerts if a["severity"] == "critical")
    alerts_warn = sum(1 for a in alerts if a["severity"] == "warning")

    summary_parts = [
        f"证书有效 {certs_valid} 个" + (f"（异常 {certs_crit}）" if certs_crit else ""),
        f"iOS描述文件活跃 {profiles_section.get('active_ios_ota_count', 0)}/{profiles_section.get('ios_ota_count', 0)}"
        + (
            f"（缺设备 {profiles_section.get('missing_family_udid_count', 0)}）"
            if profiles_section.get("missing_family_udid_count")
            else ""
        ),
    ]
    if not tls_section.get("skipped"):
        summary_parts.append(
            f"TLS 正常 {tls_ok}/{len(tls_section.get('items', []))}"
            + (f"（未就绪 {tls_unreach}）" if tls_unreach else "")
        )
    if not services_section.get("skipped"):
        summary_parts.append(f"服务探针 {svc_ok}/{len(svc_items)} 正常")

    exit_code = severity_to_exit_code(overall)
    summary_text = "；".join(summary_parts)

    alert_lines: List[str] = []
    if alerts:
        top_alerts = sorted(alerts, key=lambda a: (0 if a["severity"] == "critical" else 1))[:5]
        for a in top_alerts:
            alert_lines.append(f"[{a['severity'].upper()}] {a['name']}: {a['message']}")
    alert_message = f"{summary_text}" + (f" | {' ; '.join(alert_lines)}" if alert_lines else "")
    reporter_name = f"mac-watchdog:{host}"[:120]

    return {
        "schema_version": SCHEMA_VERSION,
        "source": "xb-ota-doctor",
        "reporter": reporter_name,
        "host": host,
        "reported_at": ts,
        "checked_at": ts,
        "overall_status": overall,
        "severity": overall,
        "status": overall,
        "alert": overall in ("warning", "critical"),
        "alert_message": alert_message if overall in ("warning", "critical") else "",
        "exit_code": exit_code,
        "summary": summary_text,
        "thresholds": {
            "warn_days": warn_days,
            "warn_soon_days": warn_soon_days,
            "critical_days": critical_days,
        },
        "expected_team_id": expected_team_id,
        "family_devices": [{"name": n, "udid": u} for n, u in family_devices],
        "counts": {
            "certificates_valid": certs_valid,
            "certificates_warning": certs_warn,
            "certificates_critical": certs_crit,
            "profiles_total": profiles_section.get("total", 0),
            "profiles_ios_ota": profiles_section.get("ios_ota_count", 0),
            "profiles_active_ios_ota": profiles_section.get("active_ios_ota_count", 0),
            "profiles_missing_family_udid": profiles_section.get("missing_family_udid_count", 0),
            "profiles_expired": profiles_section.get("expired_count", 0),
            "tls_ok": tls_ok,
            "tls_warning": tls_warn,
            "tls_critical": tls_crit,
            "tls_unreachable": tls_unreach,
            "services_ok": svc_ok,
            "services_total": len(svc_items),
            "alerts_total": len(alerts),
            "alerts_critical": alerts_crit,
            "alerts_warning": alerts_warn,
        },
        "alerts": alerts,
        "certificates": certs_section,
        "profiles": profiles_section,
        "apps_validation": apps_validation,
        "tls": tls_section,
        "services": services_section,
    }


def resolve_server_credentials(
    *,
    env: Optional[Mapping[str, str]] = None,
    env_file: Optional[Path] = None,
) -> Tuple[str, str]:
    """Resolve (OTA_SERVER_URL, OTA_ADMIN_TOKEN) from env with .local/ota.env fallback."""
    source_env = os.environ if env is None else env
    file_vars: Dict[str, str] = {}
    if env_file is not None:
        file_vars = load_env_file(env_file)
    else:
        repo_root = Path(__file__).resolve().parent.parent
        file_vars = load_env_file(repo_root / ".local" / "ota.env")

    server_url = (
        str(source_env.get("OTA_SERVER_URL") or "").strip()
        or str(file_vars.get("OTA_SERVER_URL") or "").strip()
    ).rstrip("/")
    admin_token = (
        str(source_env.get("OTA_ADMIN_TOKEN") or "").strip()
        or str(file_vars.get("OTA_ADMIN_TOKEN") or "").strip()
    )
    return server_url, admin_token


def build_server_report_payload(report: Mapping[str, Any]) -> Dict[str, Any]:
    """Build exact JSON body matching server POST /api/v1/admin/health-report (HealthReportBody)."""
    status = str(report.get("status") or report.get("overall_status") or "ok")
    if status not in ("ok", "warning", "critical"):
        status = "warning"
    reporter = str(report.get("reporter") or report.get("host") or "mac-watchdog").strip()[:120]
    if not reporter:
        reporter = "mac-watchdog"
    return {
        "reporter": reporter,
        "status": status,
        "alert": bool(report.get("alert", status in ("warning", "critical"))),
        "alert_message": str(report.get("alert_message") or report.get("summary") or ""),
        "details": dict(report),
    }


def post_report_to_server(
    report: Mapping[str, Any],
    *,
    server_url: str,
    admin_token: str,
    timeout: float = 10.0,
) -> Dict[str, Any]:
    """POST report JSON to {server_url}/api/v1/admin/health-report without exposing secrets."""
    if not server_url:
        return {"sent": False, "status_code": None, "error": "OTA_SERVER_URL not configured"}
    if not admin_token:
        return {"sent": False, "status_code": None, "error": "OTA_ADMIN_TOKEN not configured"}

    endpoint = f"{server_url.rstrip('/')}/api/v1/admin/health-report"
    payload = build_server_report_payload(report)
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=body,
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
            "Authorization": f"Bearer {admin_token}",
            "User-Agent": "XiaobaiOTA-Doctor/1.0",
        },
        method="POST",
    )
    try:
        with _urlopen_smart(req, timeout=timeout) as resp:
            code = int(getattr(resp, "status", None) or resp.getcode())
            resp.read(4096)
            return {"sent": 200 <= code < 300, "status_code": code, "endpoint": endpoint, "error": None}
    except urllib.error.HTTPError as exc:
        err_msg = redact_secrets(f"HTTP {exc.code}: {exc.reason}", [admin_token])
        return {"sent": False, "status_code": int(exc.code), "endpoint": endpoint, "error": err_msg}
    except Exception as exc:
        err_msg = redact_secrets(str(getattr(exc, "reason", exc)), [admin_token])
        return {"sent": False, "status_code": None, "endpoint": endpoint, "error": err_msg}


# ---------------------------------------------------------------------------
# Human-readable terminal renderer
# ---------------------------------------------------------------------------


def _badge(status: str) -> str:
    sev = expiry_status_severity(status)
    if status == "ok":
        return "[OK]"
    if sev == "critical":
        return "[CRIT]"
    if sev == "warning":
        return "[WARN]"
    return "[INFO]"


def format_human_report(report: Mapping[str, Any]) -> str:
    lines: List[str] = []
    overall = str(report["overall_status"]).upper()
    lines.append(f"=== Xiaobai Family iOS OTA Doctor ({overall}) ===")
    lines.append(f"Host: {report['host']} | Checked: {report['reported_at']}")
    lines.append(f"Summary: {report['summary']}")
    lines.append("")

    # 1. Certificates
    certs = report["certificates"]
    lines.append("[1/4] Mac Keychain Code Signing Certificates")
    if not certs.get("keychain_accessible"):
        lines.append(f"  [CRIT] Keychain error: {certs.get('error')}")
    elif not certs.get("items"):
        lines.append(f"  [CRIT] No valid signing identities found (expected Team {certs['expected_team_id']})")
    else:
        for c in certs["items"]:
            rem = f"{c['days_remaining']}d" if c.get("days_remaining") is not None else "?"
            lines.append(
                f"  {_badge(c['status'])} {c['name']} | Team={c.get('team_ou') or '?'} "
                f"| Expires={c.get('not_after') or '?'} ({rem}) | Status={c['status']}"
            )
    lines.append("")

    # 2. Provisioning Profiles
    profs = report["profiles"]
    lines.append(
        f"[2/4] Xcode Provisioning Profiles "
        f"(total={profs['total']}, ios_ota_active={profs['active_ios_ota_count']}, "
        f"missing_udid={profs['missing_family_udid_count']}, expired={profs['expired_count']})"
    )
    ios_items = [p for p in profs["items"] if p["is_ios_ota_relevant"] and p["matches_expected_team"]]
    if not ios_items:
        lines.append("  [WARN] No iOS OTA provisioning profiles found for expected team")
    else:
        for p in ios_items:
            rem = f"{p['days_remaining']}d" if p.get("days_remaining") is not None else "?"
            cov = "ALL_FAMILY" if p["covers_all_family_devices"] else (
                "MISSING:" + ",".join(m["name"] for m in p["missing_family_devices"])
            )
            eff_st = p["status"] if p["covers_all_family_devices"] else (
                p["status"] if p["status"] != "ok" else "missing_udid"
            )
            lines.append(
                f"  {_badge(eff_st)} {p['bundle_id_pattern']} ({p['profile_type']}) "
                f"| Expires={p['expiration_date']} ({rem}) | Devices={p['provisioned_device_count']} [{cov}]"
            )
    if profs.get("parse_errors"):
        lines.append(f"  [WARN] {len(profs['parse_errors'])} profile file(s) failed to decode")
    lines.append("")

    # Optional Apps Validation
    apps_val = report.get("apps_validation") or {}
    if apps_val.get("checked") or apps_val.get("error"):
        lines.append(f"[Apps] Registered Apps Validation ({apps_val.get('config_path')})")
        if apps_val.get("error"):
            lines.append(f"  [CRIT] {apps_val['error']}")
        for a in apps_val.get("items", []):
            mp = a.get("matched_profile") or {}
            mp_str = f"{mp.get('bundle_id_pattern')} ({mp.get('days_remaining')}d)" if mp else "NONE"
            detail = "; ".join(a.get("issues") or ["OK"])
            lines.append(
                f"  {_badge(a['status'])} {a['slug']} ({a['bundle_id']}) | Profile={mp_str} | {detail}"
            )
        lines.append("")

    # 3. TLS
    tls = report["tls"]
    lines.append("[3/4] Public & Internal TLS Certificates")
    if tls.get("skipped"):
        lines.append("  [SKIP] Network checks skipped")
    else:
        for t in tls.get("items", []):
            if t["reachable"] and t["not_after"]:
                sans_str = ",".join(t["sans"][:4])
                lines.append(
                    f"  {_badge(t['status'])} {t['label']} ({t['target']}) "
                    f"| Trusted={t['trusted']} | Issuer={t['issuer']} | SANs=[{sans_str}] "
                    f"| Expires={t['not_after']} ({t['days_remaining']}d)"
                )
            else:
                lines.append(
                    f"  {_badge(t['status'])} {t['label']} ({t['target']}) "
                    f"| Status={t['status']} | {t.get('error') or ''}"
                )
    lines.append("")

    # 4. Services
    svcs = report["services"]
    lines.append("[4/4] OTA Service Health (/healthz)")
    if svcs.get("skipped"):
        lines.append("  [SKIP] Network checks skipped")
    else:
        for s in svcs.get("items", []):
            if s["status"] == "ok":
                lines.append(f"  [OK] {s['label']} ({s['url']}) | HTTP 200 | {s['latency_ms']} ms")
            else:
                lines.append(
                    f"  {_badge(s['status'])} {s['label']} ({s['url']}) | {s['status']} | {s.get('error') or ''}"
                )

    if report.get("alerts"):
        lines.append("")
        lines.append(f"Alerts ({len(report['alerts'])}):")
        for a in report["alerts"]:
            lines.append(f"  [{a['severity'].upper()}] {a['name']} ({a['kind']}): {a['message']}")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI Argument Parsing & Main Entrypoint
# ---------------------------------------------------------------------------


def parse_device_arg(raw: str) -> Tuple[str, str]:
    if "=" in raw:
        name, udid = raw.split("=", 1)
        return name.strip(), udid.strip()
    return raw.strip(), raw.strip()


def parse_tls_target_arg(raw: str) -> Tuple[str, str, int]:
    label = ""
    hostport = raw.strip()
    if "=" in hostport:
        label, hostport = hostport.split("=", 1)
        label = label.strip()
        hostport = hostport.strip()
    if ":" in hostport:
        host, port_s = hostport.rsplit(":", 1)
        port = int(port_s)
    else:
        host = hostport
        port = 443
    return (label or host), host.strip(), port


def parse_health_url_arg(raw: str) -> Tuple[str, str]:
    if "=" in raw and not raw.startswith("http://") and not raw.startswith("https://"):
        label, url = raw.split("=", 1)
        return label.strip(), url.strip()
    parsed = urllib.parse.urlsplit(raw.strip())
    return (parsed.netloc or raw.strip()), raw.strip()


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="xb-ota-doctor",
        description="Xiaobai Family iOS OTA lifecycle watchdog (Keychain certs, Provisioning Profiles, TLS, /healthz).",
    )
    p.add_argument("--json", action="store_true", dest="json_output", help="Emit structured JSON report")
    p.add_argument(
        "--report-to-server",
        action="store_true",
        help="POST report JSON to $OTA_SERVER_URL/api/v1/admin/health-report using $OTA_ADMIN_TOKEN",
    )
    p.add_argument(
        "--env-file",
        type=Path,
        default=None,
        help="Optional env file path (defaults to <repo>/.local/ota.env)",
    )
    p.add_argument("--team-id", default=DEFAULT_TEAM_ID, help=f"Expected Apple Team ID (default: {DEFAULT_TEAM_ID})")
    p.add_argument(
        "--warn-days",
        type=int,
        default=DEFAULT_WARN_DAYS,
        help=f"Warning threshold in days (default: {DEFAULT_WARN_DAYS})",
    )
    p.add_argument(
        "--warn-soon-days",
        type=int,
        default=DEFAULT_WARN_SOON_DAYS,
        help=f"Elevated warning threshold in days (default: {DEFAULT_WARN_SOON_DAYS})",
    )
    p.add_argument(
        "--critical-days",
        type=int,
        default=DEFAULT_CRITICAL_DAYS,
        help=f"Critical threshold in days (default: {DEFAULT_CRITICAL_DAYS})",
    )
    p.add_argument(
        "--device",
        action="append",
        default=None,
        help="Required family device in 'Name=UDID' format (repeatable; overrides defaults)",
    )
    p.add_argument(
        "--profiles-dir",
        action="append",
        default=None,
        help="Override provisioning profile directory (repeatable)",
    )
    p.add_argument(
        "--check-apps-config",
        type=Path,
        default=None,
        help="Path to apps.json to validate each registered app's profile & UDID coverage",
    )
    p.add_argument(
        "--tls-target",
        action="append",
        default=None,
        help="TLS target as 'label=host:port' or 'host:port' (repeatable; overrides defaults)",
    )
    p.add_argument(
        "--include-internal-tls",
        action="store_true",
        help="Also inspect internal LAN/Tailscale TLS endpoints (ota.example.com:443, ota-t.example.com:443)",
    )
    p.add_argument(
        "--health-url",
        action="append",
        default=None,
        help="Service health URL as 'label=url' or 'url' (repeatable; overrides defaults)",
    )
    p.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT, help=f"Network probe timeout in seconds (default: {DEFAULT_TIMEOUT})")
    p.add_argument("--skip-network", action="store_true", help="Skip TLS and /healthz network probes")
    p.add_argument(
        "--strict-all-profiles",
        action="store_true",
        help="Treat any expired local iOS profile as critical even if other active profiles exist",
    )
    p.add_argument(
        "--strict-network",
        action="store_true",
        help="Treat unreachable TLS or /healthz endpoints as critical instead of warning",
    )
    return p


def resolve_tls_targets(
    explicit_targets: Optional[Sequence[str]],
    include_internal: bool = False,
) -> List[Tuple[str, str, int]]:
    """Build TLS target list; appends internal targets with (host, port) deduplication when requested."""
    if explicit_targets:
        targets = [parse_tls_target_arg(t) for t in explicit_targets]
    else:
        targets = list(DEFAULT_TLS_TARGETS)

    if include_internal:
        seen = {(host.lower(), int(port)) for _, host, port in targets}
        for label, host, port in INTERNAL_TLS_TARGETS:
            key = (host.lower(), int(port))
            if key not in seen:
                seen.add(key)
                targets.append((label, host, port))
    return targets


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    family_devices = (
        [parse_device_arg(d) for d in args.device] if args.device else list(DEFAULT_FAMILY_DEVICES)
    )

    tls_targets = resolve_tls_targets(args.tls_target, include_internal=args.include_internal_tls)

    server_url, admin_token = resolve_server_credentials(env_file=args.env_file)

    if args.health_url:
        health_endpoints = [parse_health_url_arg(u) for u in args.health_url]
    else:
        health_endpoints = list(DEFAULT_HEALTH_ENDPOINTS)
        if server_url:
            custom_health = f"{server_url.rstrip('/')}/healthz"
            if not any(u == custom_health for _, u in health_endpoints):
                health_endpoints.insert(0, ("configured_server", custom_health))

    now = utc_now()

    certs_section = inspect_keychain_certificates(
        expected_team_id=args.team_id,
        warn_days=args.warn_days,
        warn_soon_days=args.warn_soon_days,
        critical_days=args.critical_days,
        now=now,
    )
    profiles_section = inspect_provisioning_profiles(
        profile_dirs=args.profiles_dir,
        family_devices=family_devices,
        expected_team_id=args.team_id,
        warn_days=args.warn_days,
        warn_soon_days=args.warn_soon_days,
        critical_days=args.critical_days,
        now=now,
    )

    if args.check_apps_config is not None:
        apps_validation = validate_apps_against_local_state(
            args.check_apps_config,
            certs_section=certs_section,
            profiles_section=profiles_section,
            family_devices=family_devices,
        )
    else:
        apps_validation = {"config_path": None, "checked": False, "error": None, "items": []}

    tls_section = inspect_tls_endpoints(
        tls_targets,
        timeout=args.timeout,
        warn_days=args.warn_days,
        warn_soon_days=args.warn_soon_days,
        critical_days=args.critical_days,
        now=now,
        skip=args.skip_network,
    )
    services_section = inspect_service_health(
        health_endpoints,
        timeout=args.timeout,
        skip=args.skip_network,
    )

    report = build_health_report(
        certs_section=certs_section,
        profiles_section=profiles_section,
        apps_validation=apps_validation,
        tls_section=tls_section,
        services_section=services_section,
        expected_team_id=args.team_id,
        family_devices=family_devices,
        warn_days=args.warn_days,
        warn_soon_days=args.warn_soon_days,
        critical_days=args.critical_days,
        strict_all_profiles=args.strict_all_profiles,
        strict_network=args.strict_network,
        now=now,
    )

    if args.report_to_server:
        upload_result = post_report_to_server(
            report,
            server_url=server_url,
            admin_token=admin_token,
            timeout=max(args.timeout, 10.0),
        )
        report["server_report"] = upload_result

    if args.json_output:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(format_human_report(report))
        if args.report_to_server:
            sr = report.get("server_report") or {}
            if sr.get("sent"):
                print(f"\n[REPORT] Uploaded health snapshot to {sr.get('endpoint')} (HTTP {sr.get('status_code')})")
            else:
                print(f"\n[REPORT] Failed to upload snapshot: {sr.get('error')}", file=sys.stderr)

    return int(report["exit_code"])


if __name__ == "__main__":
    sys.exit(main())
