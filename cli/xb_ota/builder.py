"""Headless xcodebuild archive & exportArchive pipeline with dynamic ExportOptions.plist."""

from __future__ import annotations

import dataclasses
import os
import plistlib
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import AppConfig
from .errors import XcodeBuildError, redact_text


def build_export_options(
    *,
    method: str,
    team_id: str,
    signing_style: str = "automatic",
    embed_odr: bool = True,
    strip_swift_symbols: bool = True,
) -> Dict[str, Any]:
    """Generate Apple ExportOptions.plist dictionary."""
    return {
        "method": method,
        "teamID": team_id,
        "signingStyle": signing_style,
        "embedOnDemandResourcesAssetPacksInBundle": bool(embed_odr),
        "stripSwiftSymbols": bool(strip_swift_symbols),
    }


def write_export_options_plist(path: Path, options: Dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as fh:
        plistlib.dump(options, fh, fmt=plistlib.FMT_XML)
    return path


@dataclasses.dataclass
class BuildResult:
    ipa_path: Path
    archive_path: Optional[Path]
    export_options_path: Path
    archive_duration_sec: float
    export_duration_sec: float
    export_options: Dict[str, Any]


def _tail_lines(text: str, max_lines: int = 40) -> str:
    lines = text.splitlines()
    if len(lines) <= max_lines:
        return text.strip()
    return "\n".join(lines[-max_lines:]).strip()


def _write_secure_xcconfig(path: Path, overrides: Dict[str, str]) -> Path:
    """Write sensitive build overrides (e.g. OTA_CLIENT_TOKEN) to a 0600 xcconfig so argv never exposes secrets."""
    lines = [f"{k} = {v}" for k, v in overrides.items()]
    content = "\n".join(lines) + "\n"
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(content)
    return path


def archive_and_export_ipa(
    app: AppConfig,
    *,
    build_number: int,
    marketing_version: str,
    method: str,
    output_dir: Path,
    log_dir: Optional[Path] = None,
    extra_secret_settings: Optional[Dict[str, str]] = None,
    keep_archive: bool = False,
) -> BuildResult:
    """Run non-interactive xcodebuild archive + -exportArchive and place the signed .ipa in output_dir."""
    output_dir.mkdir(parents=True, exist_ok=True)
    secret_vals = list((extra_secret_settings or {}).values())

    work_dir = Path(tempfile.mkdtemp(prefix=f"xb-ota-build-{app.slug}-"))
    archive_path = work_dir / f"{app.scheme}.xcarchive"
    raw_export_dir = work_dir / "export"
    export_options_path = work_dir / "ExportOptions.plist"
    xcconfig_path = work_dir / "overrides.xcconfig"

    export_opts = build_export_options(
        method=method,
        team_id=app.team_id,
        signing_style=app.signing_style,
        embed_odr=app.embed_odr,
        strip_swift_symbols=app.strip_swift_symbols,
    )
    write_export_options_plist(export_options_path, export_opts)

    try:
        # 1. xcodebuild archive
        archive_cmd: List[str] = ["xcodebuild", "archive"]
        if app.workspace:
            archive_cmd.extend(["-workspace", str(Path(app.workspace).expanduser().resolve())])
        else:
            assert app.project is not None
            archive_cmd.extend(["-project", str(Path(app.project).expanduser().resolve())])

        archive_cmd.extend(
            [
                "-scheme",
                app.scheme,
                "-configuration",
                app.configuration,
                "-destination",
                "generic/platform=iOS",
                "-archivePath",
                str(archive_path),
                "-allowProvisioningUpdates",
            ]
        )

        if extra_secret_settings:
            _write_secure_xcconfig(xcconfig_path, extra_secret_settings)
            archive_cmd.extend(["-xcconfig", str(xcconfig_path)])

        archive_cmd.extend(
            [
                f"DEVELOPMENT_TEAM={app.team_id}",
                f"CURRENT_PROJECT_VERSION={build_number}",
                f"MARKETING_VERSION={marketing_version}",
            ]
        )
        if app.override_product_bundle_id:
            archive_cmd.append(f"PRODUCT_BUNDLE_IDENTIFIER={app.bundle_id}")
        for k, v in sorted(app.extra_build_settings.items()):
            archive_cmd.append(f"{k}={v}")

        t0 = time.monotonic()
        arch_proc = subprocess.run(
            archive_cmd,
            capture_output=True,
            text=True,
            check=False,
        )
        archive_dur = round(time.monotonic() - t0, 2)

        if log_dir is not None:
            log_dir.mkdir(parents=True, exist_ok=True)
            log_file = log_dir / f"{app.slug}-b{build_number}-archive.log"
            log_file.write_text(
                redact_text((arch_proc.stdout or "") + "\n" + (arch_proc.stderr or ""), secret_vals),
                encoding="utf-8",
            )

        if arch_proc.returncode != 0 or not archive_path.is_dir():
            combined = redact_text((arch_proc.stderr or "") + "\n" + (arch_proc.stdout or ""), secret_vals)
            raise XcodeBuildError(
                f"xcodebuild archive failed for '{app.slug}' (exit {arch_proc.returncode})",
                details={
                    "stage": "archive",
                    "returncode": arch_proc.returncode,
                    "duration_sec": archive_dur,
                    "log_tail": _tail_lines(combined, 40),
                },
                hint="Inspect archive log tail; confirm signing cert & Apple Developer account are active in Xcode.",
            )

        # 2. xcodebuild -exportArchive
        export_cmd: List[str] = [
            "xcodebuild",
            "-exportArchive",
            "-archivePath",
            str(archive_path),
            "-exportPath",
            str(raw_export_dir),
            "-exportOptionsPlist",
            str(export_options_path),
            "-allowProvisioningUpdates",
        ]

        t1 = time.monotonic()
        exp_proc = subprocess.run(
            export_cmd,
            capture_output=True,
            text=True,
            check=False,
        )
        export_dur = round(time.monotonic() - t1, 2)

        if log_dir is not None:
            log_file = log_dir / f"{app.slug}-b{build_number}-export.log"
            log_file.write_text(
                redact_text((exp_proc.stdout or "") + "\n" + (exp_proc.stderr or ""), secret_vals),
                encoding="utf-8",
            )

        if exp_proc.returncode != 0:
            combined = redact_text((exp_proc.stderr or "") + "\n" + (exp_proc.stdout or ""), secret_vals)
            raise XcodeBuildError(
                f"xcodebuild -exportArchive failed for '{app.slug}' (exit {exp_proc.returncode})",
                details={
                    "stage": "exportArchive",
                    "returncode": exp_proc.returncode,
                    "duration_sec": export_dur,
                    "export_options": export_opts,
                    "log_tail": _tail_lines(combined, 40),
                },
                hint="Verify provisioning profile and ExportOptions method ('debugging' vs 'release-testing').",
            )

        ipas = sorted(raw_export_dir.glob("*.ipa"))
        if not ipas:
            raise XcodeBuildError(
                f"xcodebuild -exportArchive succeeded but produced no .ipa in {raw_export_dir}",
                details={"stage": "exportArchive"},
            )

        final_ipa = output_dir / f"{app.slug}-{marketing_version}-b{build_number}.ipa"
        shutil.copy2(ipas[0], final_ipa)

        final_export_plist = output_dir / "ExportOptions.plist"
        shutil.copy2(export_options_path, final_export_plist)

        final_archive: Optional[Path] = None
        if keep_archive:
            final_archive = output_dir / f"{app.slug}-{marketing_version}-b{build_number}.xcarchive"
            if final_archive.exists():
                shutil.rmtree(final_archive)
            shutil.copytree(archive_path, final_archive)

        return BuildResult(
            ipa_path=final_ipa,
            archive_path=final_archive,
            export_options_path=final_export_plist,
            archive_duration_sec=archive_dur,
            export_duration_sec=export_dur,
            export_options=export_opts,
        )
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
