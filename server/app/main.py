"""FastAPI application for Xiaobai Family iOS OTA distribution backend."""

from __future__ import annotations

import datetime
import hashlib
import json
import mimetypes
import os
import plistlib
import re
import secrets
import shutil
import time
from pathlib import Path
from typing import Any, Iterator

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, StreamingResponse
from pydantic import BaseModel, Field

from .config import Settings
from .db import Database, utc_now_iso
from .default_icons import get_default_icon_png, is_valid_png
from .ipa_inspector import IPAInspectionError, inspect_ipa
from .notifier import OptionalNotifier
from .security import (
    ALLOWED_ICON_SIZES,
    AUDIENCE_RE,
    BUNDLE_ID_RE,
    CHANNEL_RE,
    NONCE_RE,
    RELEASE_ID_RE,
    ROLE_RE,
    SHA256_HEX_RE,
    SIGNING_METHOD_RE,
    SLUG_RE,
    TEAM_ID_RE,
    SlidingWindowRateLimiter,
    build_install_url,
    constant_time_equal,
    get_client_ip,
    require_admin,
    resolve_origin,
    safe_artifact_path,
    sha256_hex,
    should_set_secure_cookie,
    sign_ota_resource,
    validate_nonce,
    validate_release_id,
    validate_slug,
    verify_ota_signature,
)

FALLBACK_GATE_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
  <meta name="robots" content="noindex,nofollow,noarchive">
  <title>Xiaobai Family OTA</title>
  <style>
    :root { color-scheme: light dark; font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", sans-serif; }
    body { margin: 0; min-height: 100vh; display: grid; place-items: center; padding: 24px; background: #0f172a; color: #f8fafc; }
    .card { width: 100%; max-width: 360px; background: #1e293b; border-radius: 18px; padding: 28px; box-shadow: 0 20px 50px rgba(0,0,0,.35); }
    h1 { margin: 0 0 8px; font-size: 20px; }
    p { margin: 0 0 20px; font-size: 14px; color: #94a3b8; }
    input { width: 100%; box-sizing: border-box; padding: 12px 14px; border-radius: 12px; border: 1px solid #334155; background: #0f172a; color: #f8fafc; font-size: 16px; margin-bottom: 12px; }
    button { width: 100%; padding: 12px 16px; border: 0; border-radius: 12px; background: #2563eb; color: #fff; font-size: 16px; font-weight: 600; cursor: pointer; }
    #msg { margin-top: 12px; font-size: 13px; color: #f87171; min-height: 18px; }
  </style>
</head>
<body>
  <main class="card">
    <h1>家庭应用分发门户</h1>
    <p>请输入家庭访问码以继续。</p>
    <form id="f">
      <input id="pin" type="password" inputmode="numeric" autocomplete="current-password" placeholder="访问码" required>
      <button type="submit">进入</button>
    </form>
    <div id="msg" role="alert"></div>
  </main>
  <script>
    const f = document.getElementById('f'), msg = document.getElementById('msg');
    f.addEventListener('submit', async (e) => {
      e.preventDefault();
      msg.textContent = '';
      const r = await fetch('/api/v1/auth/login', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({pin: document.getElementById('pin').value})
      });
      if (r.ok) { location.reload(); return; }
      msg.textContent = r.status === 429 ? '尝试次数过多，请稍后再试' : '访问码无效';
    });
  </script>
</body>
</html>
"""

_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")


class PinLoginBody(BaseModel):
    pin: str = Field(min_length=1, max_length=128)


class MagicLoginBody(BaseModel):
    token: str = Field(min_length=8, max_length=256)


class InstallLinkBody(BaseModel):
    release_id: str | None = None


_ALLOWED_CATEGORIES = frozenset({"game", "media", "productivity", "utility", "life", "other"})
_URL_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]{1,31}$")


class AdminAppUpsertBody(BaseModel):
    slug: str
    display_name: str = Field(min_length=1, max_length=120)
    bundle_id: str
    team_id: str
    audience: str = "family"
    category: str | None = None
    subtitle: str | None = Field(default=None, max_length=160)
    url_scheme: str | None = Field(default=None, max_length=32)
    featured: bool | None = None
    min_supported_build: int = Field(default=0, ge=0)
    rotate_client_token: bool = False
    allow_destructive_override: bool = False


class RollbackBody(BaseModel):
    release_id: str | None = None
    build_number: int | None = Field(default=None, ge=1)


class CreateMagicTokenBody(BaseModel):
    role: str = "family"
    label: str = Field(min_length=1, max_length=120)
    expires_in_days: int | None = Field(default=None, ge=1, le=3650)
    max_uses: int = Field(default=0, ge=0, le=10000)


class HealthReportBody(BaseModel):
    reporter: str = Field(default="mac-watchdog", min_length=1, max_length=120)
    status: str = "ok"
    details: dict[str, Any] = Field(default_factory=dict)
    alert: bool = False
    alert_message: str = ""


def _iso_from_epoch(ts: int) -> str:
    return datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_single_byte_range(range_header: str, total_size: int) -> tuple[int, int] | None:
    """Parse a single HTTP byte range header. Returns (start, end) inclusive, or None if invalid/416."""
    if total_size <= 0:
        return None
    header = range_header.strip()
    if "," in header:
        # Multi-range not needed for OTA; reject cleanly with 416
        return None
    match = _RANGE_RE.fullmatch(header)
    if not match:
        return None
    start_s, end_s = match.group(1), match.group(2)
    if not start_s and not end_s:
        return None
    if not start_s:
        # Suffix range: bytes=-N
        suffix = int(end_s)
        if suffix <= 0:
            return None
        if suffix >= total_size:
            return 0, total_size - 1
        return total_size - suffix, total_size - 1
    start = int(start_s)
    if start >= total_size:
        return None
    if not end_s:
        return start, total_size - 1
    end = int(end_s)
    if end < start:
        return None
    return start, min(end, total_size - 1)


def _iter_file_range(path: Path, start: int, end: int, chunk_size: int = 65536) -> Iterator[bytes]:
    remaining = end - start + 1
    with path.open("rb") as fh:
        fh.seek(start)
        while remaining > 0:
            chunk = fh.read(min(chunk_size, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk


def _build_signed_manifest_pair(
    settings: Settings, origin: str, slug: str, release_id: str, now: int | None = None
) -> tuple[str, str, str]:
    ts = int(time.time()) if now is None else int(now)
    exp = ts + settings.manifest_ttl_seconds
    sig = sign_ota_resource(settings.hmac_secret, "manifest", slug, release_id, "manifest.plist", exp)
    manifest_url = f"{origin}/ota/m/{slug}/{release_id}.plist?exp={exp}&sig={sig}"
    install_url = build_install_url(manifest_url)
    return manifest_url, install_url, _iso_from_epoch(exp)


def _build_signed_icon_url(
    settings: Settings, origin: str, slug: str, release_id: str, size: str = "512", now: int | None = None
) -> str:
    ts = int(time.time()) if now is None else int(now)
    exp = ts + settings.artifact_ttl_seconds
    resource = f"{size}.png"
    sig = sign_ota_resource(settings.hmac_secret, "icon", slug, release_id, resource, exp)
    return f"{origin}/ota/icon/{slug}/{release_id}/{size}.png?exp={exp}&sig={sig}"


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or Settings.from_env()
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.artifacts_dir.mkdir(parents=True, exist_ok=True)

    db = Database(cfg.db_path)
    limiter = SlidingWindowRateLimiter(
        max_failures=cfg.rate_limit_max_failures,
        window_seconds=cfg.rate_limit_window_seconds,
    )
    notifier = OptionalNotifier(cfg.notify_dir)

    app = FastAPI(
        title="Xiaobai Family iOS OTA",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.settings = cfg
    app.state.db = db
    app.state.limiter = limiter
    app.state.notifier = notifier

    @app.middleware("http")
    async def security_headers_middleware(request: Request, call_next):
        response: Response = await call_next(request)
        response.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        path = request.url.path
        if "Cache-Control" not in response.headers:
            if path.startswith("/assets/") or path in {"/favicon.ico", "/favicon.svg", "/apple-touch-icon.png"}:
                response.headers["Cache-Control"] = "public, max-age=3600"
            elif path.startswith("/ota/icon/"):
                response.headers["Cache-Control"] = "private, max-age=300"
            else:
                response.headers["Cache-Control"] = "no-store"
        return response

    def _get_session(request: Request) -> dict[str, Any] | None:
        raw_cookie = request.cookies.get(cfg.session_cookie_name, "").strip()
        if not raw_cookie:
            return None
        return db.get_active_session(sha256_hex(raw_cookie))

    def _require_session(request: Request) -> dict[str, Any]:
        sess = _get_session(request)
        if sess is None:
            raise HTTPException(status_code=401, detail="Unauthorized")
        return sess

    def _set_session_cookie(response: Response, request: Request, raw_token: str) -> None:
        response.set_cookie(
            key=cfg.session_cookie_name,
            value=raw_token,
            max_age=cfg.session_ttl_days * 86400,
            path="/",
            httponly=True,
            secure=should_set_secure_cookie(request, cfg),
            samesite="lax",
        )

    def _issue_session(
        response: Response,
        request: Request,
        *,
        role: str,
        member_name: str,
        magic_token_id: str | None = None,
    ) -> dict[str, Any]:
        raw_token = secrets.token_urlsafe(32)
        session_id = f"ses_{secrets.token_hex(12)}"
        expires_epoch = int(time.time()) + cfg.session_ttl_days * 86400
        db.create_session(
            session_id=session_id,
            token_hash=sha256_hex(raw_token),
            role=role,
            member_name=member_name,
            expires_at=_iso_from_epoch(expires_epoch),
            magic_token_id=magic_token_id,
        )
        _set_session_cookie(response, request, raw_token)
        return {"role": role, "member_name": member_name}

    # ---------- Blocked documentation routes ----------

    @app.api_route("/docs", methods=["GET", "HEAD"])
    @app.api_route("/redoc", methods=["GET", "HEAD"])
    @app.api_route("/openapi.json", methods=["GET", "HEAD"])
    def block_openapi_routes() -> JSONResponse:
        return JSONResponse(status_code=403, content={"detail": "Forbidden"})

    # ---------- Health & Robots ----------

    @app.api_route("/healthz", methods=["GET", "HEAD"])
    def healthz(request: Request) -> Response:
        if request.method == "HEAD":
            return Response(status_code=200, media_type="application/json")
        return JSONResponse(status_code=200, content={"status": "ok"})

    @app.api_route("/robots.txt", methods=["GET", "HEAD"])
    def robots_txt(request: Request) -> Response:
        if request.method == "HEAD":
            return Response(status_code=200, media_type="text/plain; charset=utf-8")
        return PlainTextResponse("User-agent: *\nDisallow: /\n", media_type="text/plain; charset=utf-8")

    # ---------- Portal Static Files & Fallback Gate ----------

    def _serve_portal_file(rel_path: str, no_store: bool = False) -> Response:
        portal_root = cfg.portal_dir.resolve()
        if not portal_root.exists():
            raise HTTPException(status_code=404, detail="Not found")
        if rel_path.startswith("/") or ".." in Path(rel_path).parts:
            raise HTTPException(status_code=403, detail="Forbidden")
        target = (portal_root / rel_path).resolve()
        try:
            target.relative_to(portal_root)
        except ValueError as exc:
            raise HTTPException(status_code=403, detail="Forbidden") from exc
        if not target.is_file():
            raise HTTPException(status_code=404, detail="Not found")
        media_type, _ = mimetypes.guess_type(str(target))
        headers = {"Cache-Control": "no-store"} if no_store else None
        return FileResponse(target, media_type=media_type, headers=headers)

    @app.api_route("/", methods=["GET", "HEAD"])
    @app.api_route("/index.html", methods=["GET", "HEAD"])
    def portal_index(request: Request) -> Response:
        index_path = cfg.portal_dir / "index.html"
        if request.method == "HEAD":
            return Response(
                status_code=200,
                media_type="text/html; charset=utf-8",
                headers={"Cache-Control": "no-store"},
            )
        if index_path.is_file():
            return FileResponse(
                index_path,
                media_type="text/html; charset=utf-8",
                headers={"Cache-Control": "no-store"},
            )
        return HTMLResponse(
            content=FALLBACK_GATE_HTML,
            status_code=200,
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/manifest.webmanifest")
    def portal_manifest() -> Response:
        return _serve_portal_file("manifest.webmanifest", no_store=True)

    @app.get("/sw.js")
    def portal_sw() -> Response:
        return _serve_portal_file("sw.js", no_store=True)

    @app.get("/favicon.ico")
    def portal_favicon_ico() -> Response:
        return _serve_portal_file("favicon.ico")

    @app.get("/favicon.svg")
    def portal_favicon_svg() -> Response:
        return _serve_portal_file("favicon.svg")

    @app.get("/apple-touch-icon.png")
    def portal_apple_touch_icon() -> Response:
        icon_file = cfg.portal_dir / "apple-touch-icon.png"
        if icon_file.is_file():
            return FileResponse(icon_file, media_type="image/png")
        return Response(content=get_default_icon_png(512), media_type="image/png")

    @app.get("/assets/{file_path:path}")
    def portal_assets(file_path: str) -> Response:
        return _serve_portal_file(f"assets/{file_path}")

    # ---------- Auth API ----------

    @app.post("/api/v1/auth/login")
    def auth_login(body: PinLoginBody, request: Request, response: Response) -> dict[str, Any]:
        client_ip = get_client_ip(request, cfg)
        allowed, retry_after = limiter.check_allowed(client_ip)
        if not allowed:
            raise HTTPException(
                status_code=429,
                detail="Too many failed login attempts",
                headers={"Retry-After": str(retry_after)},
            )

        pin = body.pin.strip()
        role: str | None = None
        member_name = ""
        if cfg.owner_pin and constant_time_equal(pin, cfg.owner_pin):
            role = "owner"
            member_name = "主人"
        elif cfg.family_pin and constant_time_equal(pin, cfg.family_pin):
            role = "family"
            member_name = "家人"

        if role is None:
            limiter.record_failure(client_ip)
            raise HTTPException(status_code=401, detail="Invalid PIN")

        limiter.reset(client_ip)
        return _issue_session(response, request, role=role, member_name=member_name)

    @app.post("/api/v1/auth/magic")
    def auth_magic(body: MagicLoginBody, request: Request, response: Response) -> dict[str, Any]:
        client_ip = get_client_ip(request, cfg)
        allowed, retry_after = limiter.check_allowed(client_ip)
        if not allowed:
            raise HTTPException(
                status_code=429,
                detail="Too many failed login attempts",
                headers={"Retry-After": str(retry_after)},
            )

        token_row = db.redeem_magic_token(sha256_hex(body.token.strip()))
        if token_row is None:
            limiter.record_failure(client_ip)
            raise HTTPException(status_code=401, detail="Invalid or expired invite link")

        limiter.reset(client_ip)
        return _issue_session(
            response,
            request,
            role=token_row["role"],
            member_name=token_row["label"],
            magic_token_id=token_row["id"],
        )

    @app.post("/api/v1/auth/logout")
    def auth_logout(request: Request, response: Response) -> dict[str, bool]:
        raw_cookie = request.cookies.get(cfg.session_cookie_name, "").strip()
        if raw_cookie:
            db.revoke_session(sha256_hex(raw_cookie))
        response.delete_cookie(key=cfg.session_cookie_name, path="/")
        return {"ok": True}

    @app.get("/api/v1/auth/me")
    def auth_me(request: Request) -> dict[str, Any]:
        sess = _require_session(request)
        return {
            "authenticated": True,
            "role": sess["role"],
            "member_name": sess["member_name"],
            "origin": resolve_origin(request, cfg),
        }

    # ---------- Portal Data API ----------

    @app.get("/api/v1/portal/apps")
    def portal_list_apps(request: Request) -> dict[str, Any]:
        sess = _require_session(request)
        origin = resolve_origin(request, cfg)
        audience_filter = "family" if sess["role"] == "family" else None
        apps = db.list_apps(audience=audience_filter)

        items: list[dict[str, Any]] = []
        for app_row in apps:
            rel = db.get_active_release_for_channel(app_row, "stable")
            rel_summary: dict[str, Any] | None = None
            if rel is not None:
                rel_summary = {
                    "release_id": rel["release_id"],
                    "version": rel["version"],
                    "build_number": rel["build_number"],
                    "channel": rel["channel"],
                    "signing_method": rel["signing_method"],
                    "release_notes": rel["release_notes"],
                    "ipa_size_bytes": rel["ipa_size_bytes"],
                    "created_at": rel["created_at"],
                    "icon_url": _build_signed_icon_url(cfg, origin, app_row["slug"], rel["release_id"], "512"),
                }
            items.append(
                {
                    "slug": app_row["slug"],
                    "display_name": app_row["display_name"],
                    "bundle_id": app_row["bundle_id"],
                    "audience": app_row["audience"],
                    "category": app_row.get("category") or "other",
                    "subtitle": app_row.get("subtitle") or "",
                    "url_scheme": app_row.get("url_scheme") or "",
                    "featured": bool(app_row.get("featured", 0)),
                    "min_supported_build": app_row["min_supported_build"],
                    "current_release": rel_summary,
                }
            )

        payload: dict[str, Any] = {
            "role": sess["role"],
            "member_name": sess["member_name"],
            "origin": origin,
            "apps": items,
        }
        if sess["role"] == "owner":
            latest_health = db.get_latest_health_report()
            if latest_health:
                payload["health_summary"] = {
                    "id": latest_health["id"],
                    "reporter": latest_health["reporter"],
                    "status": latest_health["status"],
                    "details": json.loads(latest_health["report_json"]),
                    "created_at": latest_health["created_at"],
                }
            else:
                payload["health_summary"] = None
        return payload

    @app.get("/api/v1/portal/apps/{slug}/releases")
    def portal_app_releases(slug: str, request: Request) -> dict[str, Any]:
        sess = _require_session(request)
        validate_slug(slug)
        app_row = db.get_app(slug)
        if app_row is None or (sess["role"] == "family" and app_row["audience"] != "family"):
            raise HTTPException(status_code=404, detail="App not found")

        include_revoked = sess["role"] == "owner"
        releases = db.list_releases(slug, include_revoked=include_revoked)
        items = [
            {
                "release_id": r["release_id"],
                "version": r["version"],
                "build_number": r["build_number"],
                "channel": r["channel"],
                "signing_method": r["signing_method"],
                "release_notes": r["release_notes"],
                "ipa_size_bytes": r["ipa_size_bytes"],
                "is_current": r["release_id"] == app_row["current_release_id"],
                "revoked": bool(r["revoked"]),
                "created_at": r["created_at"],
            }
            for r in releases
        ]
        return {
            "slug": app_row["slug"],
            "display_name": app_row["display_name"],
            "bundle_id": app_row["bundle_id"],
            "current_release_id": app_row["current_release_id"],
            "releases": items,
        }

    @app.post("/api/v1/portal/apps/{slug}/install-link")
    def portal_install_link(
        slug: str, request: Request, body: InstallLinkBody | None = None
    ) -> dict[str, Any]:
        sess = _require_session(request)
        validate_slug(slug)
        app_row = db.get_app(slug)
        if app_row is None or (sess["role"] == "family" and app_row["audience"] != "family"):
            raise HTTPException(status_code=404, detail="App not found")

        target_id = body.release_id if body and body.release_id else app_row["current_release_id"]
        if not target_id:
            raise HTTPException(status_code=404, detail="No active release for this app")
        if not RELEASE_ID_RE.fullmatch(target_id):
            raise HTTPException(status_code=400, detail="Invalid release_id")

        rel = db.get_release(slug, target_id)
        if rel is None or int(rel["revoked"]) != 0:
            raise HTTPException(status_code=404, detail="Release not available")

        origin = resolve_origin(request, cfg)
        manifest_url, install_url, expires_at = _build_signed_manifest_pair(
            cfg, origin, slug, rel["release_id"]
        )
        return {
            "slug": slug,
            "release_id": rel["release_id"],
            "version": rel["version"],
            "build_number": rel["build_number"],
            "manifest_url": manifest_url,
            "install_url": install_url,
            "expires_at": expires_at,
        }

    # ---------- In-App Update Check API (App-Scoped Read-Only Token) ----------

    @app.get("/api/v1/apps/{slug}/check")
    def app_check_update(
        slug: str,
        request: Request,
        build: int = Query(default=0, ge=0),
        version: str = Query(default=""),
        channel: str = Query(default="stable"),
    ) -> dict[str, Any]:
        if not SLUG_RE.fullmatch(slug):
            raise HTTPException(status_code=401, detail="Unauthorized")
        if not CHANNEL_RE.fullmatch(channel):
            raise HTTPException(status_code=400, detail="Invalid channel")

        provided_token = request.headers.get("x-app-token", "").strip()
        if not provided_token:
            raise HTTPException(status_code=401, detail="Unauthorized")

        app_row = db.get_app(slug)
        if app_row is None:
            raise HTTPException(status_code=401, detail="Unauthorized")

        # Constant-time check strictly scoped to this slug's client_token_hash
        if not constant_time_equal(sha256_hex(provided_token), app_row["client_token_hash"]):
            raise HTTPException(status_code=401, detail="Unauthorized")

        rel = db.get_active_release_for_channel(app_row, channel)
        if rel is None:
            return {
                "slug": app_row["slug"],
                "display_name": app_row["display_name"],
                "bundle_id": app_row["bundle_id"],
                "current_build": build,
                "latest_version": version,
                "latest_build": 0,
                "update_available": False,
                "force_update": False,
                "release_id": None,
                "release_notes": "",
                "ipa_size_bytes": 0,
                "published_at": None,
                "manifest_url": None,
                "install_url": None,
                "expires_at": None,
            }

        origin = resolve_origin(request, cfg)
        manifest_url, install_url, expires_at = _build_signed_manifest_pair(
            cfg, origin, slug, rel["release_id"]
        )
        latest_build = int(rel["build_number"])
        update_available = latest_build > build
        min_supported = int(app_row["min_supported_build"])
        force_update = bool(update_available and min_supported > 0 and build < min_supported)

        return {
            "slug": app_row["slug"],
            "display_name": app_row["display_name"],
            "bundle_id": app_row["bundle_id"],
            "current_build": build,
            "latest_version": rel["version"],
            "latest_build": latest_build,
            "update_available": update_available,
            "force_update": force_update,
            "release_id": rel["release_id"],
            "release_notes": rel["release_notes"],
            "ipa_size_bytes": int(rel["ipa_size_bytes"]),
            "published_at": rel["created_at"],
            "manifest_url": manifest_url,
            "install_url": install_url,
            "expires_at": expires_at,
        }

    # ---------- Signed OTA Resource Endpoints (Cookie-less for itunesstored) ----------

    @app.get("/ota/m/{slug}/{release_id}.plist")
    def ota_manifest(
        slug: str,
        release_id: str,
        request: Request,
        exp: int | None = Query(default=None),
        sig: str | None = Query(default=None),
    ) -> Response:
        if not verify_ota_signature(
            cfg.hmac_secret, "manifest", slug, release_id, "manifest.plist", exp, sig
        ):
            raise HTTPException(status_code=403, detail="Forbidden")

        app_row = db.get_app(slug)
        rel = db.get_release(slug, release_id)
        if app_row is None or rel is None or int(rel["revoked"]) != 0:
            raise HTTPException(status_code=403, detail="Forbidden")

        origin = resolve_origin(request, cfg)
        now = int(time.time())
        artifact_exp = now + cfg.artifact_ttl_seconds

        nonce = rel["artifact_nonce"]
        ipa_sig = sign_ota_resource(
            cfg.hmac_secret, "ipa", slug, release_id, f"{nonce}.ipa", artifact_exp
        )
        icon57_sig = sign_ota_resource(
            cfg.hmac_secret, "icon", slug, release_id, "57.png", artifact_exp
        )
        icon512_sig = sign_ota_resource(
            cfg.hmac_secret, "icon", slug, release_id, "512.png", artifact_exp
        )

        ipa_url = f"{origin}/ota/dl/{slug}/{release_id}/{nonce}.ipa?exp={artifact_exp}&sig={ipa_sig}"
        icon57_url = f"{origin}/ota/icon/{slug}/{release_id}/57.png?exp={artifact_exp}&sig={icon57_sig}"
        icon512_url = f"{origin}/ota/icon/{slug}/{release_id}/512.png?exp={artifact_exp}&sig={icon512_sig}"

        manifest_obj = {
            "items": [
                {
                    "assets": [
                        {"kind": "software-package", "url": ipa_url},
                        {"kind": "display-image", "needs-shine": False, "url": icon57_url},
                        {"kind": "full-size-image", "needs-shine": False, "url": icon512_url},
                    ],
                    "metadata": {
                        "bundle-identifier": rel["bundle_id"],
                        "bundle-version": rel["version"],
                        "kind": "software",
                        "title": app_row["display_name"],
                    },
                }
            ]
        }
        xml_bytes = plistlib.dumps(manifest_obj, fmt=plistlib.FMT_XML)
        return Response(
            content=xml_bytes,
            status_code=200,
            media_type="application/xml; charset=utf-8",
            headers={
                "Cache-Control": "no-store",
                "X-Robots-Tag": "noindex, nofollow, noarchive",
            },
        )

    @app.api_route("/ota/dl/{slug}/{release_id}/{nonce}.ipa", methods=["GET", "HEAD"])
    def ota_download_ipa(
        slug: str,
        release_id: str,
        nonce: str,
        request: Request,
        exp: int | None = Query(default=None),
        sig: str | None = Query(default=None),
    ) -> Response:
        if not NONCE_RE.fullmatch(nonce):
            raise HTTPException(status_code=403, detail="Forbidden")
        if not verify_ota_signature(
            cfg.hmac_secret, "ipa", slug, release_id, f"{nonce}.ipa", exp, sig
        ):
            raise HTTPException(status_code=403, detail="Forbidden")

        rel = db.get_release(slug, release_id)
        if rel is None or int(rel["revoked"]) != 0 or rel["artifact_nonce"] != nonce:
            raise HTTPException(status_code=403, detail="Forbidden")

        ipa_path = safe_artifact_path(cfg.artifacts_dir, slug, release_id, f"{nonce}.ipa")
        if not ipa_path.is_file():
            raise HTTPException(status_code=404, detail="Artifact missing")

        total_size = ipa_path.stat().st_size
        base_headers = {
            "Accept-Ranges": "bytes",
            "Content-Type": "application/octet-stream",
            "ETag": f'"{rel["ipa_sha256"]}"',
            "Content-Disposition": f'attachment; filename="{slug}-{release_id}.ipa"',
            "Cache-Control": "private, no-store",
        }

        range_header = request.headers.get("range")
        if range_header:
            parsed_range = _parse_single_byte_range(range_header, total_size)
            if parsed_range is None:
                return Response(
                    status_code=416,
                    headers={
                        "Content-Range": f"bytes */{total_size}",
                        "Accept-Ranges": "bytes",
                    },
                )
            start, end = parsed_range
            length = end - start + 1
            headers = {
                **base_headers,
                "Content-Range": f"bytes {start}-{end}/{total_size}",
                "Content-Length": str(length),
            }
            if request.method == "HEAD":
                return Response(status_code=206, headers=headers)
            return StreamingResponse(
                _iter_file_range(ipa_path, start, end),
                status_code=206,
                media_type="application/octet-stream",
                headers=headers,
            )

        headers = {**base_headers, "Content-Length": str(total_size)}
        if request.method == "HEAD":
            return Response(status_code=200, headers=headers)
        return StreamingResponse(
            _iter_file_range(ipa_path, 0, total_size - 1) if total_size > 0 else iter(()),
            status_code=200,
            media_type="application/octet-stream",
            headers=headers,
        )

    @app.api_route("/ota/icon/{slug}/{release_id}/{size}.png", methods=["GET", "HEAD"])
    def ota_icon(
        slug: str,
        release_id: str,
        size: str,
        request: Request,
        exp: int | None = Query(default=None),
        sig: str | None = Query(default=None),
    ) -> Response:
        if size not in ALLOWED_ICON_SIZES:
            raise HTTPException(status_code=403, detail="Forbidden")
        if not verify_ota_signature(
            cfg.hmac_secret, "icon", slug, release_id, f"{size}.png", exp, sig
        ):
            raise HTTPException(status_code=403, detail="Forbidden")

        rel = db.get_release(slug, release_id)
        if rel is None or int(rel["revoked"]) != 0:
            raise HTTPException(status_code=403, detail="Forbidden")

        icon_path = safe_artifact_path(cfg.artifacts_dir, slug, release_id, f"{size}.png")
        if icon_path.is_file():
            content = icon_path.read_bytes()
        else:
            content = get_default_icon_png(int(size))

        headers = {
            "Content-Length": str(len(content)),
            "Cache-Control": "private, max-age=300",
        }
        if request.method == "HEAD":
            return Response(status_code=200, media_type="image/png", headers=headers)
        return Response(content=content, status_code=200, media_type="image/png", headers=headers)

    # ---------- Admin & Publish API (LAN/Tailscale + Bearer Token ONLY) ----------

    @app.get("/api/v1/admin/apps")
    def admin_list_apps(request: Request) -> dict[str, Any]:
        require_admin(request, cfg)
        apps = db.list_apps()
        result: list[dict[str, Any]] = []
        for app_row in apps:
            max_build = db.get_max_build_number(app_row["slug"])
            current_rel = None
            if app_row["current_release_id"]:
                current_rel = db.get_release(app_row["slug"], app_row["current_release_id"])
            result.append(
                {
                    "slug": app_row["slug"],
                    "display_name": app_row["display_name"],
                    "bundle_id": app_row["bundle_id"],
                    "team_id": app_row["team_id"],
                    "audience": app_row["audience"],
                    "category": app_row.get("category") or "other",
                    "subtitle": app_row.get("subtitle") or "",
                    "url_scheme": app_row.get("url_scheme") or "",
                    "featured": bool(app_row.get("featured", 0)),
                    "current_release_id": app_row["current_release_id"],
                    "min_supported_build": app_row["min_supported_build"],
                    "max_build_number": max_build,
                    "created_at": app_row["created_at"],
                    "updated_at": app_row["updated_at"],
                    "current_release": (
                        {
                            "release_id": current_rel["release_id"],
                            "version": current_rel["version"],
                            "build_number": current_rel["build_number"],
                            "channel": current_rel["channel"],
                            "signing_method": current_rel["signing_method"],
                            "signing_identity": current_rel["signing_identity"],
                            "provisioned_devices": json.loads(current_rel["provisioned_devices_json"]),
                            "profile_expires_at": current_rel["profile_expires_at"],
                            "ipa_sha256": current_rel["ipa_sha256"],
                            "ipa_size_bytes": current_rel["ipa_size_bytes"],
                            "created_at": current_rel["created_at"],
                        }
                        if current_rel
                        else None
                    ),
                }
            )
        return {"apps": result}

    @app.post("/api/v1/admin/apps")
    def admin_upsert_app(body: AdminAppUpsertBody, request: Request) -> JSONResponse:
        require_admin(request, cfg)
        validate_slug(body.slug)
        if not BUNDLE_ID_RE.fullmatch(body.bundle_id.strip()):
            raise HTTPException(status_code=400, detail="Invalid bundle_id")
        if not TEAM_ID_RE.fullmatch(body.team_id.strip()):
            raise HTTPException(status_code=400, detail="Invalid team_id")
        if not AUDIENCE_RE.fullmatch(body.audience):
            raise HTTPException(status_code=400, detail="Invalid audience")
        clean_category: str | None = None
        if body.category is not None:
            cat = body.category.strip().lower()
            if cat not in _ALLOWED_CATEGORIES:
                raise HTTPException(status_code=400, detail="Invalid category")
            clean_category = cat
        clean_subtitle: str | None = None
        if body.subtitle is not None:
            clean_subtitle = body.subtitle.strip()
        clean_scheme: str | None = None
        if body.url_scheme is not None:
            sc = body.url_scheme.strip().rstrip(":/")
            if sc and not _URL_SCHEME_RE.fullmatch(sc):
                raise HTTPException(status_code=400, detail="Invalid url_scheme")
            clean_scheme = sc

        existing = db.get_app(body.slug)
        issued_token: str | None = None
        token_hash: str | None = None
        if existing is None or body.rotate_client_token:
            issued_token = secrets.token_urlsafe(32)
            token_hash = sha256_hex(issued_token)

        try:
            app_row, created = db.upsert_app(
                slug=body.slug,
                display_name=body.display_name.strip(),
                bundle_id=body.bundle_id.strip(),
                team_id=body.team_id.strip(),
                audience=body.audience,
                min_supported_build=body.min_supported_build,
                new_client_token_hash=token_hash,
                allow_destructive_override=body.allow_destructive_override,
                category=clean_category,
                subtitle=clean_subtitle,
                url_scheme=clean_scheme,
                featured=body.featured,
            )
        except ValueError as exc:
            msg = str(exc)
            if msg.startswith("CONFLICT:"):
                raise HTTPException(status_code=409, detail=msg.removeprefix("CONFLICT:")) from exc
            raise HTTPException(status_code=400, detail=msg) from exc

        payload: dict[str, Any] = {
            "slug": app_row["slug"],
            "display_name": app_row["display_name"],
            "bundle_id": app_row["bundle_id"],
            "team_id": app_row["team_id"],
            "audience": app_row["audience"],
            "category": app_row.get("category") or "other",
            "subtitle": app_row.get("subtitle") or "",
            "url_scheme": app_row.get("url_scheme") or "",
            "featured": bool(app_row.get("featured", 0)),
            "min_supported_build": app_row["min_supported_build"],
            "current_release_id": app_row["current_release_id"],
            "created": created,
            "created_at": app_row["created_at"],
            "updated_at": app_row["updated_at"],
        }
        if issued_token is not None:
            payload["client_token"] = issued_token
        return JSONResponse(status_code=201 if created else 200, content=payload)

    async def _handle_publish(
        request: Request,
        slug: str,
        version: str,
        build_number: int,
        channel: str,
        signing_method: str,
        signing_identity: str,
        bundle_id: str,
        team_id: str,
        provisioned_devices_json: str,
        profile_expires_at: str,
        ipa_sha256: str,
        release_notes: str,
        git_commit: str,
        ipa: UploadFile,
        icon_57: UploadFile | None,
        icon_512: UploadFile | None,
    ) -> JSONResponse:
        require_admin(request, cfg)
        validate_slug(slug)
        if not CHANNEL_RE.fullmatch(channel):
            raise HTTPException(status_code=400, detail="Invalid channel")
        if not SIGNING_METHOD_RE.fullmatch(signing_method):
            raise HTTPException(status_code=400, detail="Invalid signing_method")
        if build_number <= 0:
            raise HTTPException(status_code=400, detail="build_number must be positive")
        expected_sha = ipa_sha256.strip().lower()
        if not SHA256_HEX_RE.fullmatch(expected_sha):
            raise HTTPException(status_code=400, detail="Invalid ipa_sha256 format")

        app_row = db.get_app(slug)
        if app_row is None:
            raise HTTPException(status_code=404, detail=f"App '{slug}' is not registered")

        if bundle_id.strip() != app_row["bundle_id"]:
            raise HTTPException(
                status_code=409,
                detail=f"bundle_id mismatch: expected locked '{app_row['bundle_id']}', got '{bundle_id}'",
            )
        if team_id.strip() != app_row["team_id"]:
            raise HTTPException(
                status_code=409,
                detail=f"team_id mismatch: expected locked '{app_row['team_id']}', got '{team_id}'",
            )

        # Quick pre-check before heavy upload processing (re-checked atomically under DB lock)
        current_max_build = db.get_max_build_number(slug)
        if build_number <= current_max_build:
            raise HTTPException(
                status_code=409,
                detail=f"build_number {build_number} must be strictly greater than existing max build {current_max_build}",
            )

        tmp_dir = cfg.artifacts_dir / ".tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        tmp_ipa = tmp_dir / f"upload_{secrets.token_hex(12)}.ipa"
        release_dir: Path | None = None

        try:
            hasher = hashlib.sha256()
            total_bytes = 0
            with tmp_ipa.open("wb") as out_fh:
                while True:
                    chunk = await ipa.read(256 * 1024)
                    if not chunk:
                        break
                    total_bytes += len(chunk)
                    if total_bytes > cfg.max_ipa_bytes:
                        raise HTTPException(status_code=413, detail="IPA exceeds maximum allowed size")
                    hasher.update(chunk)
                    out_fh.write(chunk)

            actual_sha = hasher.hexdigest()
            if actual_sha != expected_sha:
                raise HTTPException(
                    status_code=400,
                    detail=f"IPA SHA-256 mismatch: expected {expected_sha}, computed {actual_sha}",
                )

            # Independent server-side IPA binary inspection (Save-Data Safety second line of defense)
            try:
                inspected = inspect_ipa(tmp_ipa)
            except IPAInspectionError as exc:
                raise HTTPException(status_code=422, detail=f"IPA inspection failed: {exc}") from exc

            if inspected.bundle_id != app_row["bundle_id"]:
                raise HTTPException(
                    status_code=409,
                    detail=f"IPA CFBundleIdentifier '{inspected.bundle_id}' != locked '{app_row['bundle_id']}'",
                )
            if inspected.team_id != app_row["team_id"]:
                raise HTTPException(
                    status_code=409,
                    detail=f"IPA TeamIdentifier '{inspected.team_id}' != locked '{app_row['team_id']}'",
                )
            if inspected.build_number != build_number:
                raise HTTPException(
                    status_code=409,
                    detail=f"IPA CFBundleVersion ({inspected.build_number}) != form build_number ({build_number})",
                )
            if version.strip() and inspected.version != version.strip():
                raise HTTPException(
                    status_code=409,
                    detail=f"IPA CFBundleShortVersionString '{inspected.version}' != form version '{version.strip()}'",
                )
            if inspected.profile_expires_at <= utc_now_iso():
                raise HTTPException(
                    status_code=422,
                    detail=f"Embedded provisioning profile is expired ({inspected.profile_expires_at})",
                )

            # Validate optional uploaded icons
            icon_57_bytes: bytes | None = None
            icon_512_bytes: bytes | None = None
            if icon_57 is not None:
                raw_57 = await icon_57.read()
                if raw_57:
                    if len(raw_57) > 2 * 1024 * 1024 or not is_valid_png(raw_57):
                        raise HTTPException(status_code=400, detail="icon_57 must be a valid PNG <= 2 MiB")
                    icon_57_bytes = raw_57
            if icon_512 is not None:
                raw_512 = await icon_512.read()
                if raw_512:
                    if len(raw_512) > 5 * 1024 * 1024 or not is_valid_png(raw_512):
                        raise HTTPException(status_code=400, detail="icon_512 must be a valid PNG <= 5 MiB")
                    icon_512_bytes = raw_512

            utc_day = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d")
            release_id = f"rel_{utc_day}_b{build_number:04d}_{secrets.token_hex(4)}"
            artifact_nonce = secrets.token_hex(16)

            release_dir = safe_artifact_path(cfg.artifacts_dir, slug, release_id)
            release_dir.mkdir(parents=True, exist_ok=False)
            final_ipa = safe_artifact_path(release_dir, f"{artifact_nonce}.ipa")
            os.replace(tmp_ipa, final_ipa)

            if icon_57_bytes is not None:
                safe_artifact_path(release_dir, "57.png").write_bytes(icon_57_bytes)
            if icon_512_bytes is not None:
                safe_artifact_path(release_dir, "512.png").write_bytes(icon_512_bytes)

            try:
                rel_row = db.insert_release_and_activate(
                    release_id=release_id,
                    slug=slug,
                    version=inspected.version,
                    build_number=inspected.build_number,
                    channel=channel,
                    signing_method=signing_method,
                    signing_identity=signing_identity.strip(),
                    bundle_id=inspected.bundle_id,
                    team_id=inspected.team_id,
                    provisioned_devices=inspected.provisioned_devices,
                    profile_expires_at=inspected.profile_expires_at,
                    ipa_sha256=actual_sha,
                    ipa_size_bytes=total_bytes,
                    artifact_nonce=artifact_nonce,
                    has_custom_icon_57=icon_57_bytes is not None,
                    has_custom_icon_512=icon_512_bytes is not None,
                    release_notes=release_notes.strip(),
                    git_commit=git_commit.strip(),
                )
            except ValueError as exc:
                shutil.rmtree(release_dir, ignore_errors=True)
                msg = str(exc)
                if msg.startswith("CONFLICT:"):
                    raise HTTPException(status_code=409, detail=msg.removeprefix("CONFLICT:")) from exc
                if msg.startswith("NOT_FOUND:"):
                    raise HTTPException(status_code=404, detail=msg.removeprefix("NOT_FOUND:")) from exc
                raise HTTPException(status_code=400, detail=msg) from exc

            _, install_url_public, _ = _build_signed_manifest_pair(
                cfg, cfg.default_public_origin, slug, release_id
            )
            _, install_url_ipv6, _ = _build_signed_manifest_pair(
                cfg, cfg.default_ipv6_origin, slug, release_id
            )
            portal_url = f"{cfg.default_public_origin}/"

            notify_receipt = notifier.notify_release(
                {
                    "slug": slug,
                    "display_name": app_row["display_name"],
                    "bundle_id": inspected.bundle_id,
                    "version": inspected.version,
                    "build_number": inspected.build_number,
                    "channel": channel,
                    "release_id": release_id,
                    "release_notes": release_notes.strip(),
                    "ipa_size_bytes": total_bytes,
                    "signing_method": signing_method,
                    "profile_expires_at": inspected.profile_expires_at,
                    "provisioned_devices_count": len(inspected.provisioned_devices),
                    "portal_url": portal_url,
                    "install_url_public": install_url_public,
                    "install_url_ipv6": install_url_ipv6,
                }
            )

            return JSONResponse(
                status_code=201,
                content={
                    "release_id": rel_row["release_id"],
                    "slug": slug,
                    "version": rel_row["version"],
                    "build_number": int(rel_row["build_number"]),
                    "channel": rel_row["channel"],
                    "bundle_id": rel_row["bundle_id"],
                    "team_id": rel_row["team_id"],
                    "ipa_sha256": rel_row["ipa_sha256"],
                    "ipa_size_bytes": int(rel_row["ipa_size_bytes"]),
                    "provisioned_devices": inspected.provisioned_devices,
                    "profile_expires_at": rel_row["profile_expires_at"],
                    "install_url_public": install_url_public,
                    "install_url_ipv6": install_url_ipv6,
                    "portal_url": portal_url,
                    "notified": notify_receipt,
                    "created_at": rel_row["created_at"],
                },
            )
        finally:
            if tmp_ipa.exists():
                try:
                    tmp_ipa.unlink()
                except OSError:
                    pass

    @app.post("/api/v1/admin/publish")
    async def admin_publish(
        request: Request,
        slug: str = Form(...),
        version: str = Form(...),
        build_number: int = Form(...),
        channel: str = Form(default="stable"),
        signing_method: str = Form(default="debugging"),
        signing_identity: str = Form(default=""),
        bundle_id: str = Form(...),
        team_id: str = Form(...),
        provisioned_devices_json: str = Form(default="[]"),
        profile_expires_at: str = Form(default=""),
        ipa_sha256: str = Form(...),
        release_notes: str = Form(default=""),
        git_commit: str = Form(default=""),
        ipa: UploadFile = File(...),
        icon_57: UploadFile | None = File(default=None),
        icon_512: UploadFile | None = File(default=None),
    ) -> JSONResponse:
        return await _handle_publish(
            request=request,
            slug=slug,
            version=version,
            build_number=build_number,
            channel=channel,
            signing_method=signing_method,
            signing_identity=signing_identity,
            bundle_id=bundle_id,
            team_id=team_id,
            provisioned_devices_json=provisioned_devices_json,
            profile_expires_at=profile_expires_at,
            ipa_sha256=ipa_sha256,
            release_notes=release_notes,
            git_commit=git_commit,
            ipa=ipa,
            icon_57=icon_57,
            icon_512=icon_512,
        )

    @app.post("/api/v1/publish")
    async def publish_alias(
        request: Request,
        slug: str = Form(...),
        version: str = Form(...),
        build_number: int = Form(...),
        channel: str = Form(default="stable"),
        signing_method: str = Form(default="debugging"),
        signing_identity: str = Form(default=""),
        bundle_id: str = Form(...),
        team_id: str = Form(...),
        provisioned_devices_json: str = Form(default="[]"),
        profile_expires_at: str = Form(default=""),
        ipa_sha256: str = Form(...),
        release_notes: str = Form(default=""),
        git_commit: str = Form(default=""),
        ipa: UploadFile = File(...),
        icon_57: UploadFile | None = File(default=None),
        icon_512: UploadFile | None = File(default=None),
    ) -> JSONResponse:
        return await _handle_publish(
            request=request,
            slug=slug,
            version=version,
            build_number=build_number,
            channel=channel,
            signing_method=signing_method,
            signing_identity=signing_identity,
            bundle_id=bundle_id,
            team_id=team_id,
            provisioned_devices_json=provisioned_devices_json,
            profile_expires_at=profile_expires_at,
            ipa_sha256=ipa_sha256,
            release_notes=release_notes,
            git_commit=git_commit,
            ipa=ipa,
            icon_57=icon_57,
            icon_512=icon_512,
        )

    @app.post("/api/v1/admin/apps/{slug}/rollback")
    def admin_rollback(slug: str, body: RollbackBody, request: Request) -> dict[str, Any]:
        require_admin(request, cfg)
        validate_slug(slug)
        if body.release_id is None and body.build_number is None:
            raise HTTPException(status_code=400, detail="Provide release_id or build_number")
        try:
            previous_id, target = db.rollback_app(
                slug, release_id=body.release_id, build_number=body.build_number
            )
        except ValueError as exc:
            msg = str(exc)
            if msg.startswith("NOT_FOUND:"):
                raise HTTPException(status_code=404, detail=msg.removeprefix("NOT_FOUND:")) from exc
            if msg.startswith("CONFLICT:"):
                raise HTTPException(status_code=409, detail=msg.removeprefix("CONFLICT:")) from exc
            raise HTTPException(status_code=400, detail=msg) from exc

        return {
            "slug": slug,
            "previous_release_id": previous_id,
            "current_release_id": target["release_id"],
            "version": target["version"],
            "build_number": int(target["build_number"]),
        }

    @app.post("/api/v1/admin/apps/{slug}/releases/{release_id}/revoke")
    def admin_revoke_release(slug: str, release_id: str, request: Request) -> dict[str, Any]:
        require_admin(request, cfg)
        validate_slug(slug)
        validate_release_id(release_id)
        try:
            return db.revoke_release(slug, release_id)
        except ValueError as exc:
            msg = str(exc)
            if msg.startswith("NOT_FOUND:"):
                raise HTTPException(status_code=404, detail=msg.removeprefix("NOT_FOUND:")) from exc
            raise HTTPException(status_code=400, detail=msg) from exc

    @app.post("/api/v1/admin/magic-tokens")
    def admin_create_magic_token(body: CreateMagicTokenBody, request: Request) -> JSONResponse:
        require_admin(request, cfg)
        if not ROLE_RE.fullmatch(body.role):
            raise HTTPException(status_code=400, detail="Invalid role")

        raw_token = secrets.token_urlsafe(32)
        token_id = f"mag_{secrets.token_hex(8)}"
        expires_at = None
        if body.expires_in_days is not None:
            expires_at = _iso_from_epoch(int(time.time()) + body.expires_in_days * 86400)

        row = db.create_magic_token(
            token_id=token_id,
            token_hash=sha256_hex(raw_token),
            role=body.role,
            label=body.label.strip(),
            max_uses=body.max_uses,
            expires_at=expires_at,
        )
        return JSONResponse(
            status_code=201,
            content={
                **row,
                "revoked": bool(row["revoked"]),
                "token": raw_token,
                "magic_url_public": f"{cfg.default_public_origin}/#magic={raw_token}",
                "magic_url_ipv6": f"{cfg.default_ipv6_origin}/#magic={raw_token}",
            },
        )

    @app.get("/api/v1/admin/magic-tokens")
    def admin_list_magic_tokens(request: Request) -> dict[str, Any]:
        require_admin(request, cfg)
        rows = db.list_magic_tokens()
        return {
            "magic_tokens": [
                {**r, "revoked": bool(r["revoked"])}
                for r in rows
            ]
        }

    @app.delete("/api/v1/admin/magic-tokens/{token_id}")
    def admin_delete_magic_token(token_id: str, request: Request) -> dict[str, Any]:
        require_admin(request, cfg)
        found, revoked_sessions = db.revoke_magic_token(token_id)
        if not found:
            raise HTTPException(status_code=404, detail="Magic token not found")
        return {
            "id": token_id,
            "revoked": True,
            "revoked_sessions": revoked_sessions,
        }

    @app.post("/api/v1/admin/health-report")
    def admin_post_health_report(body: HealthReportBody, request: Request) -> JSONResponse:
        require_admin(request, cfg)
        if body.status not in {"ok", "warning", "critical"}:
            raise HTTPException(status_code=400, detail="status must be ok, warning, or critical")

        row = db.insert_health_report(body.reporter.strip(), body.status, body.details)
        notified: dict[str, Any] = {"enabled": False, "sent": False}
        if body.status in {"warning", "critical"} or body.alert:
            notified = notifier.notify_expiry_alert(
                {
                    "reporter": body.reporter.strip(),
                    "status": body.status,
                    "message": body.alert_message,
                    "details": body.details,
                    "reported_at": row["created_at"],
                }
            )
        return JSONResponse(
            status_code=201,
            content={
                "id": row["id"],
                "reporter": row["reporter"],
                "status": row["status"],
                "created_at": row["created_at"],
                "notified": notified,
            },
        )

    @app.get("/api/v1/admin/health")
    def admin_get_health(request: Request) -> dict[str, Any]:
        require_admin(request, cfg)
        reports = db.list_health_reports(limit=20)
        parsed_reports = [
            {
                "id": r["id"],
                "reporter": r["reporter"],
                "status": r["status"],
                "details": json.loads(r["report_json"]),
                "created_at": r["created_at"],
            }
            for r in reports
        ]
        return {
            "status": "ok",
            "latest_report": parsed_reports[0] if parsed_reports else None,
            "recent_reports": parsed_reports,
            "counts": db.get_counts(),
        }

    return app


_default_app: FastAPI | None = None


async def app(scope, receive, send):  # pragma: no cover - lazy ASGI entrypoint
    global _default_app
    if _default_app is None:
        _default_app = create_app()
    await _default_app(scope, receive, send)

