"""macOS Keychain, code-signing identity, and provisioning profile inspection."""

from __future__ import annotations

import dataclasses
import datetime
import glob
import os
import plistlib
import re
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

from .errors import PreflightError, redact_text

IDENTITY_LINE_RE = re.compile(r'^\s*\d+\)\s+([0-9A-Fa-f]{40})\s+"([^"]+)"(?:\s+\(([^)]+)\))?')
OU_RE = re.compile(r"(?:^|[/,]\s*)OU\s*=\s*([^/,]+)")
CN_RE = re.compile(r"(?:^|[/,]\s*)CN\s*=\s*([^/,]+)")

PROFILE_SEARCH_DIRS = (
    "~/Library/Developer/Xcode/UserData/Provisioning Profiles",
    "~/Library/MobileDevice/Provisioning Profiles",
)


def _utc_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def _to_utc(dt: datetime.datetime) -> datetime.datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=datetime.timezone.utc)
    return dt.astimezone(datetime.timezone.utc)


def _parse_openssl_date(raw: str) -> Optional[datetime.datetime]:
    cleaned = " ".join(raw.strip().split())
    for fmt in ("%b %d %H:%M:%S %Y %Z", "%b %d %H:%M:%S %Y"):
        try:
            dt = datetime.datetime.strptime(cleaned, fmt)
            return dt.replace(tzinfo=datetime.timezone.utc)
        except ValueError:
            continue
    return None


@dataclasses.dataclass
class SigningIdentity:
    sha1: str
    name: str
    team_id: Optional[str] = None
    not_before: Optional[str] = None
    not_after: Optional[str] = None
    days_remaining: Optional[int] = None
    expired: bool = False
    status_flag: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "sha1": self.sha1,
            "name": self.name,
            "team_id": self.team_id,
            "not_before": self.not_before,
            "not_after": self.not_after,
            "days_remaining": self.days_remaining,
            "expired": self.expired,
            "status_flag": self.status_flag,
        }


@dataclasses.dataclass
class ProvisioningProfileInfo:
    uuid: str
    name: str
    app_id: str
    bundle_id_pattern: str
    team_ids: List[str]
    provisioned_devices: List[str]
    provisions_all_devices: bool
    creation_date: Optional[str]
    expiration_date: Optional[str]
    days_remaining: Optional[int]
    expired: bool
    get_task_allow: Optional[bool]
    path: str

    def matches_bundle_id(self, bundle_id: str) -> bool:
        pattern = self.bundle_id_pattern
        if pattern == "*":
            return True
        if pattern.endswith(".*"):
            prefix = pattern[:-1]
            return bundle_id.startswith(prefix)
        return pattern == bundle_id

    def to_dict(self) -> Dict[str, Any]:
        return {
            "uuid": self.uuid,
            "name": self.name,
            "app_id": self.app_id,
            "bundle_id_pattern": self.bundle_id_pattern,
            "team_ids": list(self.team_ids),
            "provisioned_device_count": len(self.provisioned_devices),
            "provisioned_devices": list(self.provisioned_devices),
            "provisions_all_devices": self.provisions_all_devices,
            "creation_date": self.creation_date,
            "expiration_date": self.expiration_date,
            "days_remaining": self.days_remaining,
            "expired": self.expired,
            "get_task_allow": self.get_task_allow,
            "path": self.path,
        }


def _escape_security_interactive_arg(value: str) -> str:
    """Safely quote an argument for `security -i` stdin without exposing secrets in argv."""
    if "\n" in value or "\r" in value or "\x00" in value:
        raise PreflightError(
            "Keychain path or password contains forbidden control characters",
            code="INVALID_KEYCHAIN_INPUT",
        )
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def check_keychain(
    keychain_path: Path,
    *,
    unlock_password: Optional[str] = None,
) -> Dict[str, Any]:
    """Inspect keychain status; unlock non-interactively via `security -i` stdin if password is provided."""
    kc_str = str(keychain_path)
    exists = keychain_path.is_file()
    unlocked_by_cli = False

    if not exists:
        return {
            "path": kc_str,
            "exists": False,
            "accessible": False,
            "info": "Keychain file not found",
            "unlocked_by_cli": False,
        }

    # Unlock BEFORE `show-keychain-info`, because `show-keychain-info` prompts/blocks on a locked keychain.
    # Passing credentials over `security -i` stdin keeps passwords completely out of process argv (`ps`).
    if unlock_password:
        stdin_cmd = (
            f"unlock-keychain -p {_escape_security_interactive_arg(unlock_password)} "
            f"{_escape_security_interactive_arg(kc_str)}\n"
        )
        unlock_proc = subprocess.run(
            ["security", "-i"],
            input=stdin_cmd,
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        stderr_clean = redact_text((unlock_proc.stderr or "").strip(), [unlock_password])
        if unlock_proc.returncode != 0 or stderr_clean:
            detail_msg = f": {stderr_clean}" if stderr_clean else ""
            raise PreflightError(
                f"Failed to unlock keychain {kc_str} with OTA_KEYCHAIN_PASSWORD{detail_msg}",
                hint="Verify OTA_KEYCHAIN_PASSWORD matches the login keychain password.",
            )
        unlocked_by_cli = True

    try:
        info_proc = subprocess.run(
            ["security", "show-keychain-info", kc_str],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
        info_text = (info_proc.stderr or info_proc.stdout or "").strip()
        accessible = info_proc.returncode == 0
    except subprocess.TimeoutExpired:
        info_text = "Keychain appears locked (show-keychain-info timed out waiting for interactive unlock)"
        accessible = False

    return {
        "path": kc_str,
        "exists": True,
        "accessible": accessible,
        "info": info_text,
        "no_timeout": "no-timeout" in info_text,
        "lock_on_sleep": "lock-on-sleep" in info_text,
        "unlocked_by_cli": unlocked_by_cli,
    }


def _inspect_certificate_pem(cert_pem: bytes) -> Dict[str, Any]:
    proc = subprocess.run(
        ["openssl", "x509", "-noout", "-subject", "-dates", "-fingerprint", "-sha1"],
        input=cert_pem,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        return {}
    text = proc.stdout.decode("utf-8", errors="replace")
    result: Dict[str, Any] = {}
    now = _utc_now()
    for line in text.splitlines():
        if line.startswith("subject="):
            subj = line[len("subject="):].strip()
            ou_match = OU_RE.search(subj)
            if ou_match:
                result["team_id"] = ou_match.group(1).strip()
            cn_match = CN_RE.search(subj)
            if cn_match:
                result["cn"] = cn_match.group(1).strip()
        elif line.startswith("notBefore="):
            dt = _parse_openssl_date(line[len("notBefore="):])
            if dt:
                result["not_before"] = dt.isoformat().replace("+00:00", "Z")
        elif line.startswith("notAfter="):
            dt = _parse_openssl_date(line[len("notAfter="):])
            if dt:
                result["not_after"] = dt.isoformat().replace("+00:00", "Z")
                delta = dt - now
                result["days_remaining"] = int(delta.total_seconds() // 86400)
                result["expired"] = dt <= now
        elif "Fingerprint=" in line:
            fp = line.split("Fingerprint=", 1)[1].replace(":", "").strip().upper()
            result["sha1"] = fp
    return result


def _load_cert_details_by_sha1(keychain_path: Optional[Path] = None) -> Dict[str, Dict[str, Any]]:
    cmd = ["security", "find-certificate", "-a", "-p"]
    if keychain_path and keychain_path.is_file():
        cmd.append(str(keychain_path))
    proc = subprocess.run(cmd, capture_output=True, check=False)
    if proc.returncode != 0 or not proc.stdout:
        return {}

    marker = b"-----BEGIN CERTIFICATE-----"
    end_marker = b"-----END CERTIFICATE-----"
    certs: Dict[str, Dict[str, Any]] = {}
    raw = proc.stdout
    pos = 0
    while True:
        start = raw.find(marker, pos)
        if start == -1:
            break
        end = raw.find(end_marker, start)
        if end == -1:
            break
        pem = raw[start : end + len(end_marker)]
        pos = end + len(end_marker)
        details = _inspect_certificate_pem(pem)
        sha1 = details.get("sha1")
        if sha1:
            certs[sha1] = details
    return certs


def list_signing_identities(keychain_path: Optional[Path] = None) -> List[SigningIdentity]:
    """List valid code-signing identities and enrich with X.509 expiration and Team ID."""
    cmd = ["security", "find-identity", "-v", "-p", "codesigning"]
    if keychain_path and keychain_path.is_file():
        cmd.append(str(keychain_path))
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        return []

    cert_map = _load_cert_details_by_sha1(keychain_path)
    identities: List[SigningIdentity] = []
    seen_sha1 = set()
    for line in proc.stdout.splitlines():
        match = IDENTITY_LINE_RE.match(line)
        if not match:
            continue
        sha1 = match.group(1).upper()
        if sha1 in seen_sha1:
            continue
        seen_sha1.add(sha1)
        name = match.group(2)
        status_flag = match.group(3)
        cert = cert_map.get(sha1, {})
        identities.append(
            SigningIdentity(
                sha1=sha1,
                name=name,
                team_id=cert.get("team_id"),
                not_before=cert.get("not_before"),
                not_after=cert.get("not_after"),
                days_remaining=cert.get("days_remaining"),
                expired=bool(cert.get("expired", False)),
                status_flag=status_flag,
            )
        )
    return identities


def decode_mobileprovision_file(path: Path) -> Dict[str, Any]:
    """Decode CMS-signed .mobileprovision file into a Python plist dictionary."""
    proc = subprocess.run(
        ["security", "cms", "-D", "-i", str(path)],
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise PreflightError(f"Failed to decode provisioning profile {path}: {err}")
    try:
        return plistlib.loads(proc.stdout)
    except Exception as exc:
        raise PreflightError(f"Failed to parse plist from {path}: {exc}") from exc


def parse_provisioning_profile_dict(data: Dict[str, Any], source_path: str = "") -> ProvisioningProfileInfo:
    now = _utc_now()
    entitlements = data.get("Entitlements") or {}
    app_id = str(entitlements.get("application-identifier") or "")
    team_ids = [str(t) for t in (data.get("TeamIdentifier") or [])]

    bundle_pattern = app_id
    for tid in team_ids:
        prefix = f"{tid}."
        if app_id.startswith(prefix):
            bundle_pattern = app_id[len(prefix):]
            break

    creation_raw = data.get("CreationDate")
    creation_iso = _to_utc(creation_raw).isoformat().replace("+00:00", "Z") if isinstance(creation_raw, datetime.datetime) else None

    exp_raw = data.get("ExpirationDate")
    exp_iso: Optional[str] = None
    days_remaining: Optional[int] = None
    expired = False
    if isinstance(exp_raw, datetime.datetime):
        exp_utc = _to_utc(exp_raw)
        exp_iso = exp_utc.isoformat().replace("+00:00", "Z")
        days_remaining = int((exp_utc - now).total_seconds() // 86400)
        expired = exp_utc <= now

    devices = [str(d) for d in (data.get("ProvisionedDevices") or [])]
    provisions_all = bool(data.get("ProvisionsAllDevices", False))
    get_task_allow = entitlements.get("get-task-allow")
    if get_task_allow is not None:
        get_task_allow = bool(get_task_allow)

    return ProvisioningProfileInfo(
        uuid=str(data.get("UUID") or ""),
        name=str(data.get("Name") or ""),
        app_id=app_id,
        bundle_id_pattern=bundle_pattern,
        team_ids=team_ids,
        provisioned_devices=devices,
        provisions_all_devices=provisions_all,
        creation_date=creation_iso,
        expiration_date=exp_iso,
        days_remaining=days_remaining,
        expired=expired,
        get_task_allow=get_task_allow,
        path=source_path,
    )


def list_provisioning_profiles(extra_dirs: Optional[List[Path]] = None) -> List[ProvisioningProfileInfo]:
    """Scan standard Xcode provisioning profile directories."""
    search_dirs: List[Path] = [Path(os.path.expanduser(d)) for d in PROFILE_SEARCH_DIRS]
    if extra_dirs:
        search_dirs.extend(extra_dirs)

    profiles: List[ProvisioningProfileInfo] = []
    seen_uuids = set()
    for directory in search_dirs:
        if not directory.is_dir():
            continue
        for file_path in sorted(glob.glob(str(directory / "*.mobileprovision"))):
            p = Path(file_path)
            try:
                data = decode_mobileprovision_file(p)
                info = parse_provisioning_profile_dict(data, source_path=str(p))
            except PreflightError:
                continue
            if info.uuid and info.uuid in seen_uuids:
                continue
            if info.uuid:
                seen_uuids.add(info.uuid)
            profiles.append(info)
    return profiles


def identity_matches_method(identity_name: str, method: str) -> bool:
    if method == "debugging":
        return identity_name.startswith(("Apple Development:", "iPhone Developer:"))
    if method == "release-testing":
        return identity_name.startswith(("Apple Distribution:", "iPhone Distribution:"))
    return True


def verify_signing_preflight(
    *,
    keychain_path: Path,
    team_id: str,
    method: str,
    unlock_password: Optional[str] = None,
) -> Dict[str, Any]:
    """Fail fast with actionable diagnostics if keychain or signing certificate is unusable."""
    kc = check_keychain(keychain_path, unlock_password=unlock_password)
    if not kc["exists"] or not kc["accessible"]:
        raise PreflightError(
            f"Keychain is not accessible: {kc['path']} ({kc['info']})",
            hint="Ensure login keychain is unlocked or set OTA_KEYCHAIN_PASSWORD in .local/ota.env.",
            details={"keychain": kc},
        )

    identities = list_signing_identities(keychain_path)
    valid_for_team = [
        ident
        for ident in identities
        if not ident.expired
        and (ident.team_id == team_id or ident.team_id is None)
        and identity_matches_method(ident.name, method)
    ]

    if not valid_for_team:
        expected_prefix = "Apple Development" if method == "debugging" else "Apple Distribution"
        raise PreflightError(
            f"No valid non-expired '{expected_prefix}' signing identity found for Team {team_id}",
            hint=(
                "Run `security find-identity -v -p codesigning` to verify installed certificates, "
                "or use `--method debugging` if only an Apple Development certificate is installed."
            ),
            details={
                "team_id": team_id,
                "method": method,
                "available_identities": [i.to_dict() for i in identities],
            },
        )

    # Prefer identity explicitly matching OU == team_id and longest remaining validity
    valid_for_team.sort(
        key=lambda i: (
            1 if i.team_id == team_id else 0,
            i.days_remaining if i.days_remaining is not None else -1,
        ),
        reverse=True,
    )
    selected = valid_for_team[0]
    warnings: List[str] = []
    if selected.days_remaining is not None and selected.days_remaining < 30:
        warnings.append(
            f"Signing certificate '{selected.name}' expires in {selected.days_remaining} days ({selected.not_after})"
        )

    return {
        "keychain": kc,
        "selected_identity": selected.to_dict(),
        "matching_identities": [i.to_dict() for i in valid_for_team],
        "warnings": warnings,
    }
