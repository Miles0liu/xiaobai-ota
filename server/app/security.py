"""Security primitives: HMAC signing, origin allowlist, validators, rate limiting, admin guard."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import re
import threading
import time
import urllib.parse
from collections import defaultdict, deque
from pathlib import Path

from fastapi import HTTPException, Request

from .config import Settings

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,31}$")
RELEASE_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{6,64}$")
NONCE_RE = re.compile(r"^[a-f0-9]{16,64}$")
SHA256_HEX_RE = re.compile(r"^[a-f0-9]{64}$")
CHANNEL_RE = re.compile(r"^(stable|beta)$")
SIGNING_METHOD_RE = re.compile(r"^(debugging|release-testing)$")
AUDIENCE_RE = re.compile(r"^(family|owner_only)$")
ROLE_RE = re.compile(r"^(family|owner)$")
BUNDLE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]{1,127}$")
TEAM_ID_RE = re.compile(r"^[A-Z0-9]{5,20}$")
ALLOWED_ICON_SIZES = frozenset({"57", "512"})

_TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")


def sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def constant_time_equal(a: str, b: str) -> bool:
    if not a or not b:
        return False
    return hmac.compare_digest(sha256_hex(a), sha256_hex(b))


def validate_slug(slug: str) -> str:
    if not isinstance(slug, str) or not SLUG_RE.fullmatch(slug):
        raise HTTPException(status_code=400, detail="Invalid app slug")
    return slug


def validate_release_id(release_id: str) -> str:
    if not isinstance(release_id, str) or not RELEASE_ID_RE.fullmatch(release_id):
        raise HTTPException(status_code=403, detail="Forbidden")
    return release_id


def validate_nonce(nonce: str) -> str:
    if not isinstance(nonce, str) or not NONCE_RE.fullmatch(nonce):
        raise HTTPException(status_code=403, detail="Forbidden")
    return nonce


def canonical_payload(kind: str, slug: str, release_id: str, resource: str, exp: int) -> str:
    return f"{kind}:{slug}:{release_id}:{resource}:{exp}"


def sign_ota_resource(
    secret: str, kind: str, slug: str, release_id: str, resource: str, exp: int
) -> str:
    if not secret:
        raise RuntimeError("OTA_HMAC_SECRET is not configured")
    payload = canonical_payload(kind, slug, release_id, resource, exp)
    return hmac.new(
        secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256
    ).hexdigest()


def verify_ota_signature(
    secret: str,
    kind: str,
    slug: str,
    release_id: str,
    resource: str,
    exp: int | None,
    sig: str | None,
    now: int | None = None,
) -> bool:
    if not secret or exp is None or not sig:
        return False
    if not SLUG_RE.fullmatch(slug) or not RELEASE_ID_RE.fullmatch(release_id):
        return False
    if not SHA256_HEX_RE.fullmatch(sig):
        return False
    current_ts = int(time.time()) if now is None else int(now)
    if current_ts > int(exp):
        return False
    expected = sign_ota_resource(secret, kind, slug, release_id, resource, int(exp))
    return hmac.compare_digest(sig, expected)


def build_install_url(manifest_url: str) -> str:
    """Percent-encode the full manifest URL so iOS itms-services never truncates &sig=..."""
    encoded = urllib.parse.quote(manifest_url, safe="")
    return f"itms-services://?action=download-manifest&url={encoded}"


def safe_artifact_path(base_dir: Path, *parts: str) -> Path:
    base_resolved = base_dir.resolve()
    candidate = base_resolved.joinpath(*parts).resolve()
    try:
        candidate.relative_to(base_resolved)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="Forbidden") from exc
    return candidate


def is_private_ip(host: str | None) -> bool:
    if not host:
        return False
    cleaned = host.strip().lower()
    if cleaned in {"testclient", "localhost"}:
        return True
    if cleaned.startswith("[") and cleaned.endswith("]"):
        cleaned = cleaned[1:-1]
    if "%" in cleaned:
        cleaned = cleaned.split("%", 1)[0]
    try:
        ip = ipaddress.ip_address(cleaned)
    except ValueError:
        return False
    if ip.is_loopback or ip.is_private or ip.is_link_local:
        return True
    if isinstance(ip, ipaddress.IPv4Address) and ip in _TAILSCALE_NET:
        return True
    return False


def get_client_ip(request: Request, settings: Settings) -> str:
    peer = request.client.host if request.client else ""
    if settings.trust_proxy_headers and is_private_ip(peer):
        real_ip = request.headers.get("x-real-ip", "").strip()
        if real_ip:
            return real_ip
        xff = request.headers.get("x-forwarded-for", "").strip()
        if xff:
            return xff.split(",", 1)[0].strip()
    return peer or "unknown"


def resolve_origin(request: Request, settings: Settings) -> str:
    """Resolve an origin strictly against OTA_ALLOWED_ORIGINS to block Host header injection."""
    peer = request.client.host if request.client else ""
    candidate_proto: str | None = None
    candidate_host: str | None = None

    if settings.trust_proxy_headers and is_private_ip(peer):
        xf_proto = request.headers.get("x-forwarded-proto", "").strip().lower()
        xf_host = request.headers.get("x-forwarded-host", "").strip().lower()
        if xf_proto in {"http", "https"} and xf_host and "," not in xf_host and " " not in xf_host:
            candidate_proto = xf_proto
            candidate_host = xf_host

    if not candidate_host:
        raw_host = request.headers.get("host", "").strip().lower()
        if raw_host and "," not in raw_host and " " not in raw_host:
            candidate_host = raw_host
            candidate_proto = (request.url.scheme or "https").lower()

    if candidate_proto in {"http", "https"} and candidate_host:
        origin = f"{candidate_proto}://{candidate_host}".rstrip("/")
        if origin in settings.allowed_origins:
            return origin

    return settings.default_public_origin


def should_set_secure_cookie(request: Request, settings: Settings) -> bool:
    if settings.cookie_secure_mode == "true":
        return True
    if settings.cookie_secure_mode == "false":
        return False
    origin = resolve_origin(request, settings)
    return origin.startswith("https://")


def require_admin(request: Request, settings: Settings) -> None:
    """Enforce BOTH private-network origin isolation and constant-time Admin Bearer token."""
    # 1. Always reject any request carrying public proxy marker headers (defense in depth).
    pub_marker = request.headers.get("x-xb-public-channel", "").strip().lower()
    if pub_marker and pub_marker not in {"0", "false", "no"}:
        raise HTTPException(status_code=403, detail="Admin endpoints are not available on public channels")

    access_channel = request.headers.get("x-xb-access-channel", "").strip().lower()
    if access_channel in {"frp", "public", "ipv6-public"}:
        raise HTTPException(status_code=403, detail="Admin endpoints are not available on public channels")

    # 2. Enforce private peer/source when configured.
    if settings.admin_require_private_source:
        peer = request.client.host if request.client else ""
        if not is_private_ip(peer):
            raise HTTPException(status_code=403, detail="Admin endpoints require a private network source")
        if settings.trust_proxy_headers:
            real_ip = request.headers.get("x-real-ip", "").strip()
            if real_ip and not is_private_ip(real_ip):
                raise HTTPException(status_code=403, detail="Admin endpoints require a private network source")

    # 3. Validate Bearer token in constant time (fail closed if token not configured).
    if not settings.admin_token:
        raise HTTPException(status_code=503, detail="Admin token is not configured")

    auth_header = request.headers.get("authorization", "")
    parts = auth_header.split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise HTTPException(status_code=401, detail="Unauthorized")
    provided_token = parts[1].strip()
    if not constant_time_equal(provided_token, settings.admin_token):
        raise HTTPException(status_code=401, detail="Unauthorized")


class SlidingWindowRateLimiter:
    """In-memory per-IP sliding window failure rate limiter."""

    def __init__(self, max_failures: int = 10, window_seconds: int = 300) -> None:
        self.max_failures = max_failures
        self.window_seconds = window_seconds
        self._lock = threading.Lock()
        self._failures: dict[str, deque[float]] = defaultdict(deque)

    def _prune(self, bucket: deque[float], now: float) -> None:
        cutoff = now - self.window_seconds
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()

    def check_allowed(self, key: str, now: float | None = None) -> tuple[bool, int]:
        ts = time.monotonic() if now is None else now
        with self._lock:
            bucket = self._failures[key]
            self._prune(bucket, ts)
            if len(bucket) >= self.max_failures:
                retry_after = max(1, int(self.window_seconds - (ts - bucket[0])))
                return False, retry_after
            return True, 0

    def record_failure(self, key: str, now: float | None = None) -> None:
        ts = time.monotonic() if now is None else now
        with self._lock:
            bucket = self._failures[key]
            self._prune(bucket, ts)
            bucket.append(ts)

    def reset(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)
