"""Configuration loading for Xiaobai Family iOS OTA backend."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


DEFAULT_ALLOWED_ORIGINS = (
    "https://openota.example.com,"
    "https://ota.example.com:20000,"
    "https://ota.example.com,"
    "https://ota-t.example.com"
)


def _parse_bool(raw: str | None, default: bool) -> bool:
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _parse_origins(raw: str) -> frozenset[str]:
    origins: set[str] = set()
    for part in raw.split(","):
        cleaned = part.strip().rstrip("/")
        if cleaned and (cleaned.startswith("https://") or cleaned.startswith("http://")):
            origins.add(cleaned)
    return frozenset(origins)


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    portal_dir: Path
    notify_dir: Path | None
    hmac_secret: str
    admin_token: str
    family_pin: str
    owner_pin: str
    allowed_origins: frozenset[str]
    default_public_origin: str
    default_ipv6_origin: str
    manifest_ttl_seconds: int = 900
    artifact_ttl_seconds: int = 1800
    session_ttl_days: int = 180
    max_ipa_bytes: int = 512 * 1024 * 1024
    rate_limit_max_failures: int = 10
    rate_limit_window_seconds: int = 300
    admin_require_private_source: bool = True
    trust_proxy_headers: bool = True
    cookie_secure_mode: str = "auto"  # "true" | "false" | "auto"
    session_cookie_name: str = "xb_ota_session"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "ota.db"

    @property
    def artifacts_dir(self) -> Path:
        return self.data_dir / "artifacts"

    @classmethod
    def from_env(cls) -> "Settings":
        data_dir = Path(os.environ.get("OTA_DATA_DIR", "/data")).resolve()
        portal_dir = Path(os.environ.get("OTA_PORTAL_DIR", "/app/portal")).resolve()
        notify_dir_raw = os.environ.get("OTA_NOTIFY_DIR", "/app").strip()
        notify_dir = Path(notify_dir_raw).resolve() if notify_dir_raw else None

        allowed_raw = os.environ.get("OTA_ALLOWED_ORIGINS", DEFAULT_ALLOWED_ORIGINS)
        extra_raw = os.environ.get("OTA_EXTRA_ALLOWED_ORIGINS", "")
        combined_origins = f"{allowed_raw},{extra_raw}" if extra_raw else allowed_raw

        default_public = os.environ.get(
            "OTA_DEFAULT_PUBLIC_ORIGIN", "https://openota.example.com"
        ).strip().rstrip("/")
        default_ipv6 = os.environ.get(
            "OTA_DEFAULT_IPV6_ORIGIN", "https://ota.example.com:20000"
        ).strip().rstrip("/")

        cookie_mode = os.environ.get("OTA_COOKIE_SECURE", "auto").strip().lower()
        if cookie_mode not in {"auto", "true", "false"}:
            cookie_mode = "true"

        return cls(
            data_dir=data_dir,
            portal_dir=portal_dir,
            notify_dir=notify_dir,
            hmac_secret=os.environ.get("OTA_HMAC_SECRET", "").strip(),
            admin_token=os.environ.get("OTA_ADMIN_TOKEN", "").strip(),
            family_pin=os.environ.get("OTA_FAMILY_PIN", "").strip(),
            owner_pin=os.environ.get("OTA_OWNER_PIN", "").strip(),
            allowed_origins=_parse_origins(combined_origins),
            default_public_origin=default_public,
            default_ipv6_origin=default_ipv6,
            manifest_ttl_seconds=int(os.environ.get("OTA_MANIFEST_TTL", "900")),
            artifact_ttl_seconds=int(os.environ.get("OTA_ARTIFACT_TTL", "1800")),
            session_ttl_days=int(os.environ.get("OTA_SESSION_TTL_DAYS", "180")),
            max_ipa_bytes=int(os.environ.get("OTA_MAX_IPA_BYTES", str(512 * 1024 * 1024))),
            rate_limit_max_failures=int(os.environ.get("OTA_RATE_LIMIT_MAX_FAILURES", "10")),
            rate_limit_window_seconds=int(os.environ.get("OTA_RATE_LIMIT_WINDOW_SECONDS", "300")),
            admin_require_private_source=_parse_bool(
                os.environ.get("OTA_ADMIN_REQUIRE_PRIVATE_SOURCE"), True
            ),
            trust_proxy_headers=_parse_bool(
                os.environ.get("OTA_TRUST_PROXY_HEADERS"), True
            ),
            cookie_secure_mode=cookie_mode,
        )
