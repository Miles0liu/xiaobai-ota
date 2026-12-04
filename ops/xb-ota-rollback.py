#!/usr/bin/env python3
"""Xiaobai Family iOS OTA — Standalone Rollback Helper (ops/xb-ota-rollback.py).

Pure Python 3.9+ standard library tool to atomically switch an app's active
`current_release_id` pointer back to a previous non-revoked release via:
  POST {OTA_SERVER_URL}/api/v1/admin/apps/{slug}/rollback

Secrets (`OTA_ADMIN_TOKEN`, `OTA_SERVER_URL`) are loaded from environment
variables or `.local/ota.env` (chmod 600) and are NEVER printed or logged.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Sequence, Tuple

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,31}$")
_RELEASE_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{6,64}$")
_BEARER_RE = re.compile(r"(Bearer\s+)[^\s\"']+", re.IGNORECASE)


def load_env_file(path: Path) -> Dict[str, str]:
    out: Dict[str, str] = {}
    if not path.is_file():
        return out
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return out
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
            v = v[1:-1]
        if k:
            out[k] = v
    return out


def resolve_credentials(
    *,
    env: Optional[Mapping[str, str]] = None,
    env_file: Optional[Path] = None,
    server_url_override: Optional[str] = None,
) -> Tuple[str, str]:
    src = os.environ if env is None else env
    file_vars = load_env_file(
        env_file if env_file is not None else Path(__file__).resolve().parent.parent / ".local" / "ota.env"
    )
    server_url = (
        (server_url_override or "").strip()
        or str(src.get("OTA_SERVER_URL") or "").strip()
        or str(file_vars.get("OTA_SERVER_URL") or "").strip()
    ).rstrip("/")
    admin_token = (
        str(src.get("OTA_ADMIN_TOKEN") or "").strip()
        or str(file_vars.get("OTA_ADMIN_TOKEN") or "").strip()
    )
    return server_url, admin_token


def redact(text: str, secrets: Sequence[str] = ()) -> str:
    cleaned = str(text or "")
    for sec in secrets:
        if sec and len(sec) >= 4:
            cleaned = cleaned.replace(sec, "[REDACTED]")
    return _BEARER_RE.sub(r"\1[REDACTED]", cleaned)


def validate_slug(slug: str) -> str:
    if not _SLUG_RE.match(slug):
        raise ValueError(f"Invalid app slug '{slug}' (must match ^[a-z0-9][a-z0-9-]{{1,31}}$)")
    return slug


def _is_direct_private_host(url: str) -> bool:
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
    if _is_direct_private_host(req.full_url):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        return opener.open(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout)


def api_request(
    method: str,
    url: str,
    *,
    admin_token: str,
    payload: Optional[Dict[str, Any]] = None,
    timeout: float = 10.0,
) -> Tuple[int, Any]:
    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {admin_token}",
        "User-Agent": "XiaobaiOTA-Rollback/1.0",
    }
    data: Optional[bytes] = None
    if payload is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with _urlopen_smart(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", None) or resp.getcode())
            raw = resp.read(65536).decode("utf-8", errors="replace")
            try:
                return status, json.loads(raw) if raw.strip() else {}
            except ValueError:
                return status, {"raw": raw[:500]}
    except urllib.error.HTTPError as exc:
        body_raw = ""
        try:
            if exc.fp is not None:
                body_raw = exc.fp.read(4096).decode("utf-8", errors="replace").strip()
        except Exception:
            body_raw = ""
        safe_body = redact(body_raw, [admin_token])
        raise RuntimeError(f"HTTP {exc.code} {exc.reason}: {safe_body}") from None
    except Exception as exc:
        raise RuntimeError(redact(str(getattr(exc, "reason", exc)), [admin_token])) from None


def perform_rollback(
    *,
    slug: str,
    server_url: str,
    admin_token: str,
    build_number: Optional[int] = None,
    release_id: Optional[str] = None,
    dry_run: bool = False,
    timeout: float = 10.0,
) -> Dict[str, Any]:
    validate_slug(slug)
    if (build_number is None) == (release_id is None):
        raise ValueError("Specify exactly one of --to-build or --to-release")

    body: Dict[str, Any] = {}
    if build_number is not None:
        if build_number <= 0:
            raise ValueError("--to-build must be a positive integer")
        body["build_number"] = int(build_number)
    else:
        assert release_id is not None
        if not _RELEASE_ID_RE.match(release_id):
            raise ValueError(f"Invalid release_id '{release_id}'")
        body["release_id"] = release_id

    endpoint = f"{server_url.rstrip('/')}/api/v1/admin/apps/{slug}/rollback"
    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "slug": slug,
            "endpoint": endpoint,
            "payload": body,
            "note": "Dry-run only; no mutation sent to server.",
        }

    if not server_url:
        raise ValueError("OTA_SERVER_URL is not configured (set env or .local/ota.env)")
    if not admin_token:
        raise ValueError("OTA_ADMIN_TOKEN is not configured (set env or .local/ota.env)")

    status_code, resp_data = api_request(
        "POST",
        endpoint,
        admin_token=admin_token,
        payload=body,
        timeout=timeout,
    )
    return {
        "ok": 200 <= status_code < 300,
        "dry_run": False,
        "slug": slug,
        "http_status": status_code,
        "endpoint": endpoint,
        "request": body,
        "response": resp_data,
    }


def fetch_admin_apps(
    *,
    server_url: str,
    admin_token: str,
    timeout: float = 10.0,
) -> Dict[str, Any]:
    if not server_url:
        raise ValueError("OTA_SERVER_URL is not configured (set env or .local/ota.env)")
    if not admin_token:
        raise ValueError("OTA_ADMIN_TOKEN is not configured (set env or .local/ota.env)")
    endpoint = f"{server_url.rstrip('/')}/api/v1/admin/apps"
    status_code, data = api_request("GET", endpoint, admin_token=admin_token, timeout=timeout)
    return {"ok": 200 <= status_code < 300, "http_status": status_code, "endpoint": endpoint, "data": data}


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="xb-ota-rollback",
        description="Atomically roll back an app's active release pointer on the Xiaobai OTA server.",
    )
    p.add_argument("slug", nargs="?", help="App slug (e.g. canary, mygame)")
    target = p.add_mutually_exclusive_group()
    target.add_argument("--to-build", type=int, default=None, help="Target historical build_number")
    target.add_argument("--to-release", default=None, help="Target historical release_id")
    p.add_argument("--list-apps", action="store_true", help="List registered apps and current pointers via admin API")
    p.add_argument("--server-url", default=None, help="Override OTA_SERVER_URL (must be internal LAN/Tailscale URL)")
    p.add_argument("--env-file", type=Path, default=None, help="Optional env file (default: <repo>/.local/ota.env)")
    p.add_argument("--dry-run", action="store_true", help="Validate parameters and print target request without sending")
    p.add_argument("--timeout", type=float, default=10.0, help="HTTP timeout seconds (default: 10)")
    p.add_argument("--json", action="store_true", dest="json_output", help="Emit JSON output")
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    server_url, admin_token = resolve_credentials(
        env_file=args.env_file,
        server_url_override=args.server_url,
    )

    try:
        if args.list_apps:
            res = fetch_admin_apps(server_url=server_url, admin_token=admin_token, timeout=args.timeout)
        else:
            if not args.slug:
                raise ValueError("App slug is required (or pass --list-apps)")
            res = perform_rollback(
                slug=args.slug,
                server_url=server_url,
                admin_token=admin_token,
                build_number=args.to_build,
                release_id=args.to_release,
                dry_run=args.dry_run,
                timeout=args.timeout,
            )
    except Exception as exc:
        err_obj = {"ok": False, "error": redact(str(exc), [admin_token])}
        if args.json_output:
            print(json.dumps(err_obj, ensure_ascii=False, indent=2))
        else:
            print(f"[ERROR] {err_obj['error']}", file=sys.stderr)
        return 1

    if args.json_output:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        if args.list_apps:
            print(f"[OK] Admin apps from {res['endpoint']}:")
            print(json.dumps(res["data"], ensure_ascii=False, indent=2))
        elif res.get("dry_run"):
            print(f"[DRY-RUN] POST {res['endpoint']} payload={json.dumps(res['payload'])}")
        else:
            print(
                f"[OK] Rolled back '{res['slug']}' via {res['endpoint']} "
                f"(HTTP {res['http_status']}): {json.dumps(res['response'], ensure_ascii=False)}"
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())
