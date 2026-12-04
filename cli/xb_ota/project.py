"""Xcode project metadata reading, monotonic build guard, and pbxproj version syncing."""

from __future__ import annotations

import dataclasses
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, Optional

from .config import AppConfig
from .errors import BuildVersionError, ConfigError

CURRENT_PROJECT_VERSION_RE = re.compile(r"(\bCURRENT_PROJECT_VERSION\s*=\s*)(\"?[0-9]+\"?)(\s*;)")
MARKETING_VERSION_RE = re.compile(r"(\bMARKETING_VERSION\s*=\s*)(\"?[0-9A-Za-z._-]+\"?)(\s*;)")


@dataclasses.dataclass
class ProjectVersionInfo:
    marketing_version: str
    build_number: int
    git_commit: str
    source: str  # "pbxproj" | "xcodebuild"


def _strip_quotes(val: str) -> str:
    val = val.strip()
    if len(val) >= 2 and val[0] == '"' and val[-1] == '"':
        return val[1:-1]
    return val


def read_git_commit(project_dir: Path) -> str:
    """Return short HEAD git commit hash if directory is inside a git repo, else empty string."""
    proc = subprocess.run(
        ["git", "-C", str(project_dir), "rev-parse", "--short", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode == 0:
        return proc.stdout.strip()
    return ""


def _read_pbxproj_versions(pbxproj_path: Path) -> Optional[Dict[str, Any]]:
    if not pbxproj_path.is_file():
        return None
    text = pbxproj_path.read_text(encoding="utf-8")
    builds = [int(_strip_quotes(m.group(2))) for m in CURRENT_PROJECT_VERSION_RE.finditer(text)]
    versions = [_strip_quotes(m.group(2)) for m in MARKETING_VERSION_RE.finditer(text)]
    if not builds and not versions:
        return None
    return {
        "build_number": max(builds) if builds else 0,
        "marketing_version": versions[0] if versions else "1.0.0",
    }


def _read_xcodebuild_settings(app: AppConfig) -> Dict[str, str]:
    cmd = ["xcodebuild", "-showBuildSettings"]
    if app.workspace:
        cmd.extend(["-workspace", str(Path(app.workspace).expanduser())])
    else:
        assert app.project is not None
        cmd.extend(["-project", str(Path(app.project).expanduser())])
    cmd.extend(["-scheme", app.scheme, "-configuration", app.configuration])
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise ConfigError(
            f"xcodebuild -showBuildSettings failed for scheme '{app.scheme}': {proc.stderr.strip()}"
        )
    settings: Dict[str, str] = {}
    for line in proc.stdout.splitlines():
        if " = " in line:
            k, v = line.split(" = ", 1)
            settings[k.strip()] = v.strip()
    return settings


def read_project_version_info(app: AppConfig) -> ProjectVersionInfo:
    """Inspect MARKETING_VERSION, CURRENT_PROJECT_VERSION, and git commit for an app."""
    git_commit = read_git_commit(app.project_dir())

    if app.project:
        pbxproj = Path(app.project).expanduser().resolve() / "project.pbxproj"
        parsed = _read_pbxproj_versions(pbxproj)
        if parsed and parsed["build_number"] > 0:
            return ProjectVersionInfo(
                marketing_version=parsed["marketing_version"],
                build_number=parsed["build_number"],
                git_commit=git_commit,
                source="pbxproj",
            )

    settings = _read_xcodebuild_settings(app)
    raw_build = settings.get("CURRENT_PROJECT_VERSION", "0").strip()
    try:
        build_num = int(raw_build)
    except ValueError as exc:
        raise BuildVersionError(
            f"Non-integer CURRENT_PROJECT_VERSION '{raw_build}' in project settings for '{app.slug}'"
        ) from exc
    marketing = settings.get("MARKETING_VERSION", "1.0.0").strip() or "1.0.0"
    return ProjectVersionInfo(
        marketing_version=marketing,
        build_number=build_num,
        git_commit=git_commit,
        source="xcodebuild",
    )


def compute_next_build_number(
    *,
    local_build: int,
    server_max_build: int,
    requested_build: Optional[int] = None,
) -> int:
    """Enforce strictly monotonic CFBundleVersion guard.

    Rules:
    - When requested_build is omitted: target = max(local_build, server_max_build) + 1.
    - When requested_build is provided:
        - Must be a positive integer (>= 1).
        - Must be strictly greater than server_max_build (refuses any server regression).
        - Must not be less than local_build (refuses local regression).
    """
    if local_build < 0 or server_max_build < 0:
        raise BuildVersionError("Build numbers must be non-negative integers")

    if requested_build is not None:
        if requested_build < 1:
            raise BuildVersionError(
                f"Requested --build {requested_build} must be >= 1",
                details={"requested_build": requested_build},
            )
        if requested_build <= server_max_build:
            raise BuildVersionError(
                f"Build regression rejected: requested --build {requested_build} "
                f"must be > server latest build {server_max_build}",
                details={
                    "requested_build": requested_build,
                    "server_max_build": server_max_build,
                    "local_build": local_build,
                },
                hint=f"Use --build {max(local_build, server_max_build) + 1} or omit --build to auto-increment.",
            )
        if requested_build < local_build:
            raise BuildVersionError(
                f"Build regression rejected: requested --build {requested_build} "
                f"is lower than local project build {local_build}",
                details={
                    "requested_build": requested_build,
                    "server_max_build": server_max_build,
                    "local_build": local_build,
                },
                hint=f"Use --build {max(local_build, server_max_build) + 1} or higher.",
            )
        return requested_build

    return max(local_build, server_max_build) + 1


def update_pbxproj_versions(
    project_path: Path,
    *,
    build_number: int,
    marketing_version: Optional[str] = None,
) -> bool:
    """Atomically update CURRENT_PROJECT_VERSION (and optionally MARKETING_VERSION) in project.pbxproj."""
    pbxproj = project_path.expanduser().resolve() / "project.pbxproj"
    if not pbxproj.is_file():
        return False

    original = pbxproj.read_text(encoding="utf-8")
    updated, count_build = CURRENT_PROJECT_VERSION_RE.subn(
        rf"\g<1>{build_number}\g<3>",
        original,
    )
    count_ver = 0
    if marketing_version:
        updated, count_ver = MARKETING_VERSION_RE.subn(
            rf"\g<1>{marketing_version}\g<3>",
            updated,
        )

    if count_build == 0 and count_ver == 0:
        return False
    if updated == original:
        return True

    fd, tmp_name = tempfile.mkstemp(prefix=".pbxproj-", suffix=".tmp", dir=str(pbxproj.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(updated)
        os.replace(tmp_name, str(pbxproj))
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise
    return True
