"""Post-build IPA Save-Safety Auditor and App Icon extractor."""

from __future__ import annotations

import dataclasses
import datetime
import hashlib
import os
import plistlib
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .errors import AuditError
from .keychain import decode_mobileprovision_file, parse_provisioning_profile_dict

CHUNK_SIZE = 65536


def compute_sha256_and_size(file_path: Path) -> Tuple[str, int]:
    """Compute SHA-256 hex digest and byte length via streaming reads."""
    digest = hashlib.sha256()
    size = 0
    with file_path.open("rb") as fh:
        while True:
            chunk = fh.read(CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def _safe_extract_zip(zip_path: Path, dest_dir: Path) -> None:
    dest_resolved = dest_dir.resolve()
    try:
        zf = zipfile.ZipFile(zip_path, "r")
    except (OSError, zipfile.BadZipFile) as exc:
        raise AuditError(f"Invalid IPA archive '{zip_path}': {exc}") from exc

    with zf:
        for member in zf.infolist():
            member_path = Path(member.filename)
            if member_path.is_absolute() or ".." in member_path.parts:
                raise AuditError(
                    f"Unsafe path entry in IPA archive: {member.filename}",
                    code="IPA_UNSAFE_ARCHIVE",
                )
            target = (dest_resolved / member_path).resolve()
            if dest_resolved != target and dest_resolved not in target.parents:
                raise AuditError(
                    f"Archive entry escapes destination directory: {member.filename}",
                    code="IPA_UNSAFE_ARCHIVE",
                )
        zf.extractall(dest_resolved)


def _find_app_bundle(extract_root: Path) -> Path:
    payload_dir = extract_root / "Payload"
    if not payload_dir.is_dir():
        raise AuditError("IPA archive is missing Payload/ directory")
    apps = sorted(p for p in payload_dir.iterdir() if p.is_dir() and p.suffix == ".app")
    if not apps:
        raise AuditError("IPA archive contains no .app bundle under Payload/")
    if len(apps) > 1:
        raise AuditError(
            f"IPA archive contains multiple .app bundles under Payload/: {[a.name for a in apps]}"
        )
    return apps[0]


def _run_codesign_dv(app_bundle: Path) -> Dict[str, Any]:
    proc = subprocess.run(
        ["codesign", "-dv", "--verbose=4", str(app_bundle)],
        capture_output=True,
        text=True,
        check=False,
    )
    output = (proc.stderr or "") + "\n" + (proc.stdout or "")
    info: Dict[str, Any] = {
        "returncode": proc.returncode,
        "authorities": [],
        "team_identifier": None,
        "identifier": None,
        "format": None,
        "signed_time": None,
        "raw_error": None if proc.returncode == 0 else output.strip(),
    }
    for line in output.splitlines():
        if line.startswith("Authority="):
            info["authorities"].append(line[len("Authority="):].strip())
        elif line.startswith("TeamIdentifier="):
            val = line[len("TeamIdentifier="):].strip()
            info["team_identifier"] = None if val == "not set" else val
        elif line.startswith("Identifier="):
            info["identifier"] = line[len("Identifier="):].strip()
        elif line.startswith("Format="):
            info["format"] = line[len("Format="):].strip()
        elif line.startswith("Signed Time="):
            info["signed_time"] = line[len("Signed Time="):].strip()
    return info


def _run_codesign_verify(app_bundle: Path) -> Tuple[bool, str]:
    proc = subprocess.run(
        ["codesign", "--verify", "--deep", "--strict", str(app_bundle)],
        capture_output=True,
        text=True,
        check=False,
    )
    msg = (proc.stderr or proc.stdout or "").strip()
    return proc.returncode == 0, msg or "valid on disk"


def _run_codesign_entitlements(app_bundle: Path) -> Dict[str, Any]:
    # Prefer modern `--xml` flag; fallback to legacy `:-`
    proc = subprocess.run(
        ["codesign", "-d", "--entitlements", "-", "--xml", str(app_bundle)],
        capture_output=True,
        check=False,
    )
    raw = proc.stdout
    if proc.returncode != 0 or b"<?xml" not in raw:
        proc = subprocess.run(
            ["codesign", "-d", "--entitlements", ":-", str(app_bundle)],
            capture_output=True,
            check=False,
        )
        raw = proc.stdout

    xml_idx = raw.find(b"<?xml")
    if xml_idx == -1:
        return {}
    try:
        parsed = plistlib.loads(raw[xml_idx:])
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _is_cgbi_png(path: Path) -> bool:
    try:
        with path.open("rb") as fh:
            head = fh.read(32)
        return head.startswith(b"\x89PNG\r\n\x1a\n") and b"CgBI" in head[:24]
    except OSError:
        return False


def _probe_image_width(path: Path) -> int:
    proc = subprocess.run(
        ["sips", "-g", "pixelWidth", str(path)],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return 0
    for line in proc.stdout.splitlines():
        if "pixelWidth:" in line:
            try:
                return int(line.split("pixelWidth:", 1)[1].strip())
            except ValueError:
                return 0
    return 0


def _normalize_png(src: Path, dst: Path) -> bool:
    """Convert a potentially Apple-crushed CgBI PNG into a standard PNG."""
    if _is_cgbi_png(src):
        proc = subprocess.run(
            ["xcrun", "pngcrush", "-revert-iphone-optimizations", "-q", str(src), str(dst)],
            capture_output=True,
            check=False,
        )
        if proc.returncode == 0 and dst.is_file() and dst.stat().st_size > 0:
            return True
    shutil.copy2(src, dst)
    return dst.is_file()


def _resize_png(src: Path, dst: Path, size: int) -> bool:
    proc = subprocess.run(
        ["sips", "-s", "format", "png", "-z", str(size), str(size), str(src), "--out", str(dst)],
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode == 0 and dst.is_file() and dst.stat().st_size > 0


def _collect_bundle_icon_candidates(app_bundle: Path, info_plist: Dict[str, Any]) -> List[Path]:
    candidates: List[Path] = []
    seen = set()

    def add_path(p: Path) -> None:
        if p.is_file() and p not in seen:
            seen.add(p)
            candidates.append(p)

    # Check CFBundleIcons entries
    for key in ("CFBundleIcons", "CFBundleIcons~ipad"):
        icons_dict = info_plist.get(key)
        if isinstance(icons_dict, dict):
            primary = icons_dict.get("CFBundlePrimaryIcon")
            if isinstance(primary, dict):
                names = list(primary.get("CFBundleIconFiles") or [])
                icon_name = primary.get("CFBundleIconName")
                if icon_name:
                    names.append(icon_name)
                for name in names:
                    for p in sorted(app_bundle.glob(f"{name}*.png")):
                        add_path(p)

    # Generic AppIcon*.png scan inside bundle root
    for p in sorted(app_bundle.glob("AppIcon*.png")):
        add_path(p)

    return candidates


def extract_icons_from_app_bundle(
    app_bundle: Path,
    info_plist: Dict[str, Any],
    output_dir: Path,
    *,
    fallback_icon_path: Optional[Path] = None,
) -> Dict[str, Optional[str]]:
    """Extract crisp 57x57 and 512x512 standard PNG icons for OTA manifest display."""
    output_dir.mkdir(parents=True, exist_ok=True)
    result: Dict[str, Optional[str]] = {"icon_57": None, "icon_512": None}

    with tempfile.TemporaryDirectory(prefix="xb-ota-icon-") as tmp_str:
        tmp_dir = Path(tmp_str)
        best_bundle_png: Optional[Path] = None
        best_bundle_width = 0

        for idx, cand in enumerate(_collect_bundle_icon_candidates(app_bundle, info_plist)):
            norm = tmp_dir / f"cand_{idx}.png"
            if not _normalize_png(cand, norm):
                continue
            width = _probe_image_width(norm)
            if width > best_bundle_width:
                best_bundle_width = width
                best_bundle_png = norm

        fallback_norm: Optional[Path] = None
        fallback_width = 0
        if fallback_icon_path and fallback_icon_path.is_file():
            fnorm = tmp_dir / "fallback.png"
            if _normalize_png(fallback_icon_path, fnorm):
                fallback_width = _probe_image_width(fnorm)
                if fallback_width > 0:
                    fallback_norm = fnorm

        # Pick highest-quality source for 512px and 57px
        source_512 = best_bundle_png
        if (source_512 is None or best_bundle_width < 512) and fallback_norm is not None and fallback_width >= best_bundle_width:
            source_512 = fallback_norm

        source_57 = best_bundle_png or fallback_norm

        if source_57 is not None:
            out_57 = output_dir / "icon-57.png"
            if _resize_png(source_57, out_57, 57):
                result["icon_57"] = str(out_57)

        if source_512 is not None:
            out_512 = output_dir / "icon-512.png"
            if _resize_png(source_512, out_512, 512):
                result["icon_512"] = str(out_512)

    return result


@dataclasses.dataclass
class AuditCheck:
    name: str
    passed: bool
    detail: str

    def to_dict(self) -> Dict[str, Any]:
        return {"name": self.name, "passed": self.passed, "detail": self.detail}


@dataclasses.dataclass
class IPAAuditReport:
    ok: bool
    ipa_path: str
    ipa_sha256: str
    ipa_size_bytes: int
    app_bundle_name: str
    bundle_id: str
    display_name: str
    version: str
    build_number: Optional[int]
    raw_build_version: str
    minimum_os_version: Optional[str]
    team_id: Optional[str]
    signing_identity: Optional[str]
    signing_authorities: List[str]
    codesign_valid: bool
    entitlements_app_id: Optional[str]
    entitlements_team_id: Optional[str]
    get_task_allow: Optional[bool]
    profile_name: Optional[str]
    profile_uuid: Optional[str]
    profile_team_ids: List[str]
    profile_expires_at: Optional[str]
    profile_days_remaining: Optional[int]
    profile_expired: bool
    provisioned_devices: List[str]
    provisions_all_devices: bool
    missing_udids: List[str]
    checks: List[AuditCheck]
    warnings: List[str]
    icons: Dict[str, Optional[str]]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok,
            "ipa_path": self.ipa_path,
            "ipa_sha256": self.ipa_sha256,
            "ipa_size_bytes": self.ipa_size_bytes,
            "app_bundle_name": self.app_bundle_name,
            "bundle_id": self.bundle_id,
            "display_name": self.display_name,
            "version": self.version,
            "build_number": self.build_number,
            "raw_build_version": self.raw_build_version,
            "minimum_os_version": self.minimum_os_version,
            "team_id": self.team_id,
            "signing_identity": self.signing_identity,
            "signing_authorities": list(self.signing_authorities),
            "codesign_valid": self.codesign_valid,
            "entitlements_app_id": self.entitlements_app_id,
            "entitlements_team_id": self.entitlements_team_id,
            "get_task_allow": self.get_task_allow,
            "profile_name": self.profile_name,
            "profile_uuid": self.profile_uuid,
            "profile_team_ids": list(self.profile_team_ids),
            "profile_expires_at": self.profile_expires_at,
            "profile_days_remaining": self.profile_days_remaining,
            "profile_expired": self.profile_expired,
            "provisioned_device_count": len(self.provisioned_devices),
            "provisioned_devices": list(self.provisioned_devices),
            "provisions_all_devices": self.provisions_all_devices,
            "missing_udids": list(self.missing_udids),
            "checks": [c.to_dict() for c in self.checks],
            "warnings": list(self.warnings),
            "icons": dict(self.icons),
        }


def audit_ipa(
    ipa_path: Path,
    *,
    expected_bundle_id: str,
    expected_team_id: str,
    required_udids: Optional[List[str]] = None,
    min_build: Optional[int] = None,
    expected_method: Optional[str] = None,
    extract_icons_dir: Optional[Path] = None,
    fallback_icon_path: Optional[Path] = None,
    skip_codesign_verify: bool = False,
) -> IPAAuditReport:
    """Audit a built .ipa file for iOS OTA save-data safety and device compatibility."""
    resolved_ipa = ipa_path.expanduser().resolve()
    if not resolved_ipa.is_file():
        raise AuditError(f"IPA file not found: {resolved_ipa}")

    ipa_sha256, ipa_size = compute_sha256_and_size(resolved_ipa)
    req_udids = list(required_udids or [])

    with tempfile.TemporaryDirectory(prefix="xb-ota-audit-") as tmp_str:
        tmp_dir = Path(tmp_str)
        _safe_extract_zip(resolved_ipa, tmp_dir)
        app_bundle = _find_app_bundle(tmp_dir)

        info_plist_path = app_bundle / "Info.plist"
        if not info_plist_path.is_file():
            raise AuditError(f"Missing Info.plist inside {app_bundle.name}")
        try:
            with info_plist_path.open("rb") as fh:
                info_plist = plistlib.load(fh)
        except Exception as exc:
            raise AuditError(f"Failed to parse Info.plist in {app_bundle.name}: {exc}") from exc

        bundle_id = str(info_plist.get("CFBundleIdentifier") or "")
        version = str(info_plist.get("CFBundleShortVersionString") or "")
        raw_build = str(info_plist.get("CFBundleVersion") or "")
        display_name = str(
            info_plist.get("CFBundleDisplayName")
            or info_plist.get("CFBundleName")
            or app_bundle.stem
        )
        min_os = info_plist.get("MinimumOSVersion")
        if min_os is not None:
            min_os = str(min_os)

        build_num: Optional[int] = None
        try:
            build_num = int(raw_build)
        except ValueError:
            build_num = None

        # Provisioning profile
        profile_path = app_bundle / "embedded.mobileprovision"
        profile_info = None
        profile_error: Optional[str] = None
        if profile_path.is_file():
            try:
                profile_dict = decode_mobileprovision_file(profile_path)
                profile_info = parse_provisioning_profile_dict(profile_dict, source_path=str(profile_path))
            except Exception as exc:
                profile_error = str(exc)
        else:
            profile_error = "Missing embedded.mobileprovision inside .app bundle"

        # Codesign inspection
        cs_dv = _run_codesign_dv(app_bundle)
        if skip_codesign_verify:
            cs_valid, cs_verify_msg = (cs_dv["returncode"] == 0), "skipped (--skip-codesign-verify)"
        else:
            cs_valid, cs_verify_msg = _run_codesign_verify(app_bundle)
        entitlements = _run_codesign_entitlements(app_bundle)

        ent_app_id = entitlements.get("application-identifier")
        if ent_app_id is not None:
            ent_app_id = str(ent_app_id)
        ent_team_id = entitlements.get("com.apple.developer.team-identifier")
        if ent_team_id is not None:
            ent_team_id = str(ent_team_id)
        ent_get_task_allow = entitlements.get("get-task-allow")
        if ent_get_task_allow is not None:
            ent_get_task_allow = bool(ent_get_task_allow)
        elif profile_info is not None:
            ent_get_task_allow = profile_info.get_task_allow

        authorities = list(cs_dv["authorities"])
        signing_identity = authorities[0] if authorities else None
        effective_team_id = (
            cs_dv["team_identifier"]
            or ent_team_id
            or (profile_info.team_ids[0] if profile_info and profile_info.team_ids else None)
        )

        # Evaluate checks
        checks: List[AuditCheck] = []
        warnings: List[str] = []

        # 1. Exact Bundle ID
        bid_ok = bundle_id == expected_bundle_id
        checks.append(
            AuditCheck(
                name="bundle_id_match",
                passed=bid_ok,
                detail=f"actual='{bundle_id}' expected='{expected_bundle_id}'",
            )
        )

        # 2. Exact Team ID across codesign, entitlements, profile
        team_mismatches: List[str] = []
        if cs_dv["team_identifier"] != expected_team_id:
            team_mismatches.append(f"codesign={cs_dv['team_identifier']}")
        if ent_team_id and ent_team_id != expected_team_id:
            team_mismatches.append(f"entitlements={ent_team_id}")
        if profile_info is None:
            team_mismatches.append("profile=missing")
        elif expected_team_id not in profile_info.team_ids:
            team_mismatches.append(f"profile={profile_info.team_ids}")
        team_ok = len(team_mismatches) == 0
        checks.append(
            AuditCheck(
                name="team_id_match",
                passed=team_ok,
                detail=(
                    f"verified Team ID '{expected_team_id}' across codesign/entitlements/profile"
                    if team_ok
                    else f"Team ID mismatch (expected '{expected_team_id}'): {', '.join(team_mismatches)}"
                ),
            )
        )

        # 3. Exact application-identifier (crucial for iOS sandbox save-data preservation!)
        expected_app_id = f"{expected_team_id}.{expected_bundle_id}"
        app_id_ok = ent_app_id == expected_app_id
        checks.append(
            AuditCheck(
                name="application_identifier_match",
                passed=app_id_ok,
                detail=f"actual='{ent_app_id}' expected='{expected_app_id}'",
            )
        )

        # 4. Build number validity & monotonicity
        if build_num is None or build_num < 1:
            checks.append(
                AuditCheck(
                    name="build_number_monotonic",
                    passed=False,
                    detail=f"CFBundleVersion '{raw_build}' is not a positive integer",
                )
            )
        elif min_build is not None and build_num < min_build:
            checks.append(
                AuditCheck(
                    name="build_number_monotonic",
                    passed=False,
                    detail=f"actual build {build_num} < required minimum build {min_build}",
                )
            )
        else:
            checks.append(
                AuditCheck(
                    name="build_number_monotonic",
                    passed=True,
                    detail=f"build={build_num}" + (f" (>= min_build {min_build})" if min_build is not None else ""),
                )
            )

        # 5. Codesign integrity
        checks.append(
            AuditCheck(
                name="codesign_valid",
                passed=bool(cs_valid and cs_dv["returncode"] == 0),
                detail=f"{cs_verify_msg}; identity='{signing_identity or 'none'}'",
            )
        )

        # 6. Provisioning profile validity & expiration
        if profile_info is None:
            checks.append(
                AuditCheck(
                    name="profile_valid_not_expired",
                    passed=False,
                    detail=profile_error or "embedded.mobileprovision unreadable",
                )
            )
        else:
            prof_ok = not profile_info.expired and profile_info.matches_bundle_id(expected_bundle_id)
            detail_parts = [
                f"name='{profile_info.name}'",
                f"expires={profile_info.expiration_date}",
                f"days_remaining={profile_info.days_remaining}",
            ]
            if not profile_info.matches_bundle_id(expected_bundle_id):
                detail_parts.append(f"app_id_pattern='{profile_info.bundle_id_pattern}' does not match '{expected_bundle_id}'")
            checks.append(
                AuditCheck(
                    name="profile_valid_not_expired",
                    passed=prof_ok,
                    detail=", ".join(detail_parts),
                )
            )
            if profile_info.days_remaining is not None and 0 <= profile_info.days_remaining < 30:
                warnings.append(
                    f"Embedded provisioning profile expires in {profile_info.days_remaining} days ({profile_info.expiration_date})"
                )

        # 7. Required UDIDs coverage
        provisioned_devices = list(profile_info.provisioned_devices) if profile_info else []
        provisions_all = bool(profile_info.provisions_all_devices) if profile_info else False
        missing_udids: List[str] = []
        if req_udids:
            if not provisions_all:
                device_set = set(provisioned_devices)
                missing_udids = [u for u in req_udids if u not in device_set]
            udid_ok = len(missing_udids) == 0 and profile_info is not None
            checks.append(
                AuditCheck(
                    name="required_udids_covered",
                    passed=udid_ok,
                    detail=(
                        f"all {len(req_udids)} required UDIDs covered (total provisioned={len(provisioned_devices)})"
                        if udid_ok
                        else f"missing UDIDs: {missing_udids}"
                    ),
                )
            )

        # 8. Optional signing method consistency
        if expected_method:
            if expected_method == "debugging":
                method_ok = (
                    ent_get_task_allow is True
                    and bool(signing_identity and signing_identity.startswith(("Apple Development:", "iPhone Developer:")))
                )
            elif expected_method == "release-testing":
                method_ok = (
                    ent_get_task_allow is False
                    and bool(signing_identity and signing_identity.startswith(("Apple Distribution:", "iPhone Distribution:")))
                )
            else:
                method_ok = True
            checks.append(
                AuditCheck(
                    name="signing_method_consistent",
                    passed=method_ok,
                    detail=f"expected='{expected_method}', get-task-allow={ent_get_task_allow}, identity='{signing_identity}'",
                )
            )

        # Icon extraction (optional)
        icons: Dict[str, Optional[str]] = {"icon_57": None, "icon_512": None}
        if extract_icons_dir is not None:
            icons = extract_icons_from_app_bundle(
                app_bundle,
                info_plist,
                extract_icons_dir,
                fallback_icon_path=fallback_icon_path,
            )

        overall_ok = all(c.passed for c in checks)
        return IPAAuditReport(
            ok=overall_ok,
            ipa_path=str(resolved_ipa),
            ipa_sha256=ipa_sha256,
            ipa_size_bytes=ipa_size,
            app_bundle_name=app_bundle.name,
            bundle_id=bundle_id,
            display_name=display_name,
            version=version,
            build_number=build_num,
            raw_build_version=raw_build,
            minimum_os_version=min_os,
            team_id=effective_team_id,
            signing_identity=signing_identity,
            signing_authorities=authorities,
            codesign_valid=cs_valid,
            entitlements_app_id=ent_app_id,
            entitlements_team_id=ent_team_id,
            get_task_allow=ent_get_task_allow,
            profile_name=profile_info.name if profile_info else None,
            profile_uuid=profile_info.uuid if profile_info else None,
            profile_team_ids=profile_info.team_ids if profile_info else [],
            profile_expires_at=profile_info.expiration_date if profile_info else None,
            profile_days_remaining=profile_info.days_remaining if profile_info else None,
            profile_expired=profile_info.expired if profile_info else True,
            provisioned_devices=provisioned_devices,
            provisions_all_devices=provisions_all,
            missing_udids=missing_udids,
            checks=checks,
            warnings=warnings,
            icons=icons,
        )
