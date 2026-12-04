"""Configuration, environment loading, and app registry management for xb-ota."""

from __future__ import annotations

import dataclasses
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .errors import ConfigError

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,31}$")
RELEASE_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{6,64}$")
TEAM_ID_RE = re.compile(r"^[A-Z0-9]{10}$")
BUNDLE_ID_RE = re.compile(r"^[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$")
VALID_METHODS = ("debugging", "release-testing")
VALID_CHANNELS = ("stable", "beta")
VALID_AUDIENCES = ("family", "owner_only")
VALID_CATEGORIES = ("game", "media", "productivity", "utility", "life", "other")
BUILD_SETTING_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def validate_slug(slug: str) -> str:
    if not isinstance(slug, str) or not SLUG_RE.match(slug):
        raise ConfigError(
            f"Invalid slug '{slug}': must match {SLUG_RE.pattern}",
            code="INVALID_SLUG",
            details={"slug": str(slug)},
        )
    return slug


def validate_release_id(release_id: str) -> str:
    if not isinstance(release_id, str) or not RELEASE_ID_RE.match(release_id):
        raise ConfigError(
            f"Invalid release_id '{release_id}': must match {RELEASE_ID_RE.pattern}",
            code="INVALID_RELEASE_ID",
            details={"release_id": str(release_id)},
        )
    return release_id


def validate_build_number(build_number: int) -> int:
    if isinstance(build_number, bool) or not isinstance(build_number, int) or build_number < 1:
        raise ConfigError(
            f"Invalid build_number '{build_number}': must be an integer >= 1",
            code="INVALID_BUILD_NUMBER",
            details={"build_number": build_number},
        )
    return build_number

DEFAULT_SERVER_URLS = (
    "http://192.168.1.100:18820",
    "http://100.64.0.10:18820",
)
DEFAULT_REQUIRED_UDIDS = (
    "00008150-0000000000000001",
    "00008150-0000000000000002",
)


def detect_repo_root() -> Path:
    """Resolve /path/to/xiaobai-ota or OTA_ROOT override."""
    env_root = os.environ.get("OTA_ROOT")
    if env_root:
        return Path(env_root).expanduser().resolve()
    # cli/xb_ota/config.py -> repo root is 3 levels up
    return Path(__file__).resolve().parents[2]


def parse_env_file(path: Path) -> Dict[str, str]:
    """Parse KEY=VALUE lines from an env file without executing shell code."""
    values: Dict[str, str] = {}
    if not path.is_file():
        return values
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"Failed to read env file {path}: {exc}") from exc

    for idx, line in enumerate(raw.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("export "):
            stripped = stripped[len("export "):].strip()
        if "=" not in stripped:
            raise ConfigError(f"Malformed line {idx} in {path}: expected KEY=VALUE")
        key, val = stripped.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and ((val[0] == '"' and val[-1] == '"') or (val[0] == "'" and val[-1] == "'")):
            val = val[1:-1]
        if key:
            values[key] = val
    return values


@dataclasses.dataclass
class RuntimeEnv:
    repo_root: Path
    env_file: Path
    apps_config_path: Path
    apps_config_source: str  # "local" | "example" | "custom"
    server_urls: List[str]
    admin_token: Optional[str]
    keychain_path: Path
    keychain_password: Optional[str]

    def secret_values(self) -> List[str]:
        vals: List[str] = []
        if self.admin_token:
            vals.append(self.admin_token)
        if self.keychain_password:
            vals.append(self.keychain_password)
        return vals


@dataclasses.dataclass
class AppConfig:
    slug: str
    display_name: str
    bundle_id: str
    team_id: str
    scheme: str
    project: Optional[str] = None
    workspace: Optional[str] = None
    configuration: str = "Release"
    method: str = "debugging"
    signing_style: str = "automatic"
    embed_odr: bool = True
    strip_swift_symbols: bool = True
    channel: str = "stable"
    audience: str = "family"
    category: Optional[str] = None
    subtitle: Optional[str] = None
    url_scheme: Optional[str] = None
    featured: Optional[bool] = None
    sync_project_version: bool = True
    override_product_bundle_id: bool = True
    extra_build_settings: Dict[str, str] = dataclasses.field(default_factory=dict)
    client_token_file: Optional[str] = None
    icon_source_path: Optional[str] = None
    required_udids: List[str] = dataclasses.field(default_factory=list)

    def validate(self) -> None:
        if not SLUG_RE.match(self.slug):
            raise ConfigError(
                f"Invalid slug '{self.slug}': must match {SLUG_RE.pattern}",
                details={"slug": self.slug},
            )
        if not BUNDLE_ID_RE.match(self.bundle_id):
            raise ConfigError(
                f"Invalid bundle_id '{self.bundle_id}'",
                details={"bundle_id": self.bundle_id},
            )
        if not TEAM_ID_RE.match(self.team_id):
            raise ConfigError(
                f"Invalid team_id '{self.team_id}': expected 10-character Apple Team ID",
                details={"team_id": self.team_id},
            )
        if not self.scheme or not self.scheme.strip():
            raise ConfigError(f"App '{self.slug}' missing Xcode scheme")
        if not self.project and not self.workspace:
            raise ConfigError(f"App '{self.slug}' must configure either 'project' or 'workspace'")
        if self.project and self.workspace:
            raise ConfigError(f"App '{self.slug}' cannot set both 'project' and 'workspace'")
        if self.method not in VALID_METHODS:
            raise ConfigError(
                f"Invalid signing method '{self.method}' for app '{self.slug}': expected one of {VALID_METHODS}"
            )
        if self.channel not in VALID_CHANNELS:
            raise ConfigError(
                f"Invalid channel '{self.channel}' for app '{self.slug}': expected one of {VALID_CHANNELS}"
            )
        if self.audience not in VALID_AUDIENCES:
            raise ConfigError(
                f"Invalid audience '{self.audience}' for app '{self.slug}': expected one of {VALID_AUDIENCES}"
            )
        if self.category is not None and self.category not in VALID_CATEGORIES:
            raise ConfigError(
                f"Invalid category '{self.category}' for app '{self.slug}': expected one of {VALID_CATEGORIES}"
            )
        for k in self.extra_build_settings:
            if not BUILD_SETTING_KEY_RE.match(k):
                raise ConfigError(
                    f"Invalid build setting key '{k}' for app '{self.slug}'"
                )

    def to_dict(self) -> Dict[str, Any]:
        data: Dict[str, Any] = {
            "slug": self.slug,
            "display_name": self.display_name,
            "bundle_id": self.bundle_id,
            "team_id": self.team_id,
            "audience": self.audience,
            "scheme": self.scheme,
            "configuration": self.configuration,
            "method": self.method,
            "signing_style": self.signing_style,
            "embed_odr": self.embed_odr,
            "strip_swift_symbols": self.strip_swift_symbols,
            "channel": self.channel,
            "sync_project_version": self.sync_project_version,
            "required_udids": list(self.required_udids),
        }
        if self.project:
            data["project"] = self.project
        if self.workspace:
            data["workspace"] = self.workspace
        if self.client_token_file:
            data["client_token_file"] = self.client_token_file
        if self.icon_source_path:
            data["icon_source_path"] = self.icon_source_path
        if self.category is not None:
            data["category"] = self.category
        if self.subtitle is not None:
            data["subtitle"] = self.subtitle
        if self.url_scheme is not None:
            data["url_scheme"] = self.url_scheme
        if self.featured is not None:
            data["featured"] = bool(self.featured)
        if not self.override_product_bundle_id:
            data["override_product_bundle_id"] = False
        if self.extra_build_settings:
            data["extra_build_settings"] = dict(sorted(self.extra_build_settings.items()))
        return data

    def project_dir(self) -> Path:
        raw = self.workspace or self.project
        assert raw is not None
        return Path(raw).expanduser().resolve().parent

    def read_client_token(self) -> Optional[str]:
        """Read app-scoped read-only client token from configured local file if present."""
        if not self.client_token_file:
            return None
        token_path = Path(self.client_token_file).expanduser()
        if not token_path.is_file():
            return None
        token = token_path.read_text(encoding="utf-8").strip()
        return token or None


@dataclasses.dataclass
class AppsRegistry:
    schema_version: int
    default_team_id: str
    default_required_udids: List[str]
    device_labels: Dict[str, str]
    apps: Dict[str, AppConfig]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "default_team_id": self.default_team_id,
            "default_required_udids": list(self.default_required_udids),
            "device_labels": dict(self.device_labels),
            "apps": {slug: app.to_dict() for slug, app in sorted(self.apps.items())},
        }


def load_runtime_env(
    *,
    config_path: Optional[str] = None,
    env_file: Optional[str] = None,
    server_url: Optional[str] = None,
) -> RuntimeEnv:
    repo_root = detect_repo_root()
    resolved_env_file = (
        Path(env_file).expanduser().resolve()
        if env_file
        else Path(os.environ.get("OTA_ENV_FILE", str(repo_root / ".local" / "ota.env"))).expanduser().resolve()
    )
    file_env = parse_env_file(resolved_env_file)

    def get_var(key: str) -> Optional[str]:
        val = os.environ.get(key)
        if val is not None and val != "":
            return val
        fval = file_env.get(key)
        if fval is not None and fval != "":
            return fval
        return None

    # Server URLs priority: explicit arg > OTA_SERVER_URL > defaults (LAN first, Tailscale fallback)
    raw_urls = server_url or get_var("OTA_SERVER_URL")
    if raw_urls:
        server_urls = [u.strip().rstrip("/") for u in raw_urls.split(",") if u.strip()]
    else:
        server_urls = list(DEFAULT_SERVER_URLS)

    admin_token = get_var("OTA_ADMIN_TOKEN")
    keychain_password = get_var("OTA_KEYCHAIN_PASSWORD")
    keychain_raw = get_var("OTA_KEYCHAIN_PATH") or "~/Library/Keychains/login.keychain-db"
    keychain_path = Path(keychain_raw).expanduser()

    local_apps = repo_root / ".local" / "apps.json"
    example_apps = repo_root / "cli" / "apps.example.json"

    if config_path:
        apps_path = Path(config_path).expanduser().resolve()
        source = "custom"
    elif os.environ.get("OTA_APPS_CONFIG"):
        apps_path = Path(os.environ["OTA_APPS_CONFIG"]).expanduser().resolve()
        source = "custom"
    elif local_apps.is_file():
        apps_path = local_apps
        source = "local"
    else:
        apps_path = example_apps
        source = "example"

    return RuntimeEnv(
        repo_root=repo_root,
        env_file=resolved_env_file,
        apps_config_path=apps_path,
        apps_config_source=source,
        server_urls=server_urls,
        admin_token=admin_token,
        keychain_path=keychain_path,
        keychain_password=keychain_password,
    )


def load_apps_registry(path: Path) -> AppsRegistry:
    if not path.is_file():
        raise ConfigError(
            f"Apps config file not found: {path}",
            hint="Copy cli/apps.example.json to .local/apps.json or pass --config <path>",
        )
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"Failed to parse apps config {path}: {exc}") from exc

    if not isinstance(raw, dict) or not isinstance(raw.get("apps"), dict):
        raise ConfigError(f"Invalid apps config schema in {path}: expected top-level 'apps' object")

    default_team_id = str(raw.get("default_team_id") or "TEAMID1234")
    default_udids = [str(u) for u in raw.get("default_required_udids", list(DEFAULT_REQUIRED_UDIDS))]
    device_labels = {str(k): str(v) for k, v in (raw.get("device_labels") or {}).items()}

    apps: Dict[str, AppConfig] = {}
    for key_slug, item in raw["apps"].items():
        if not isinstance(item, dict):
            raise ConfigError(f"App entry '{key_slug}' in {path} must be a JSON object")
        slug = str(item.get("slug") or key_slug)
        if slug != key_slug:
            raise ConfigError(f"App key '{key_slug}' mismatches internal slug '{slug}'")
        app = AppConfig(
            slug=slug,
            display_name=str(item.get("display_name") or slug),
            bundle_id=str(item.get("bundle_id") or ""),
            team_id=str(item.get("team_id") or default_team_id),
            scheme=str(item.get("scheme") or ""),
            project=item.get("project"),
            workspace=item.get("workspace"),
            configuration=str(item.get("configuration") or "Release"),
            method=str(item.get("method") or "debugging"),
            signing_style=str(item.get("signing_style") or "automatic"),
            embed_odr=bool(item.get("embed_odr", True)),
            strip_swift_symbols=bool(item.get("strip_swift_symbols", True)),
            channel=str(item.get("channel") or "stable"),
            audience=str(item.get("audience") or "family"),
            category=item.get("category"),
            subtitle=item.get("subtitle"),
            url_scheme=item.get("url_scheme"),
            featured=bool(item["featured"]) if "featured" in item and item["featured"] is not None else None,
            sync_project_version=bool(item.get("sync_project_version", True)),
            override_product_bundle_id=bool(item.get("override_product_bundle_id", True)),
            extra_build_settings={
                str(k): str(v) for k, v in (item.get("extra_build_settings") or {}).items()
            },
            client_token_file=item.get("client_token_file"),
            icon_source_path=item.get("icon_source_path"),
            required_udids=[str(u) for u in item.get("required_udids", default_udids)],
        )
        app.validate()
        apps[slug] = app

    return AppsRegistry(
        schema_version=int(raw.get("schema_version", 1)),
        default_team_id=default_team_id,
        default_required_udids=default_udids,
        device_labels=device_labels,
        apps=apps,
    )


def save_apps_registry(registry: AppsRegistry, path: Path) -> None:
    """Atomically write apps.json with 0600 permissions inside parent directory."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(registry.to_dict(), ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".apps-", suffix=".json.tmp", dir=str(path.parent))
    try:
        os.chmod(tmp_name, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
        os.replace(tmp_name, str(path))
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def resolve_writable_apps_path(env: RuntimeEnv) -> Tuple[Path, AppsRegistry]:
    """Return the writable apps.json path (migrating from example to .local/apps.json on write)."""
    if env.apps_config_source == "example":
        target = env.repo_root / ".local" / "apps.json"
        if env.apps_config_path.is_file():
            registry = load_apps_registry(env.apps_config_path)
        else:
            registry = AppsRegistry(
                schema_version=1,
                default_team_id="TEAMID1234",
                default_required_udids=list(DEFAULT_REQUIRED_UDIDS),
                device_labels={
                    "00008150-0000000000000001": "Owner-iPhone",
                    "00008150-0000000000000002": "Family-iPhone",
                },
                apps={},
            )
        return target, registry
    if env.apps_config_path.is_file():
        return env.apps_config_path, load_apps_registry(env.apps_config_path)
    return env.apps_config_path, AppsRegistry(
        schema_version=1,
        default_team_id="TEAMID1234",
        default_required_udids=list(DEFAULT_REQUIRED_UDIDS),
        device_labels={},
        apps={},
    )
