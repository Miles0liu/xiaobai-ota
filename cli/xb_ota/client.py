"""Pure Python stdlib HTTP client with true streaming multipart/form-data upload."""

from __future__ import annotations

import http.client
import json
import mimetypes
import os
import secrets
import ssl
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .config import validate_build_number, validate_release_id, validate_slug
from .errors import ConfigError, ServerError, redact_text

STREAM_CHUNK_SIZE = 65536


def _open_connection(base_url: str, timeout: float) -> Tuple[http.client.HTTPConnection, str]:
    parsed = urllib.parse.urlsplit(base_url)
    scheme = parsed.scheme.lower()
    host = parsed.hostname
    if not host:
        raise ServerError(f"Invalid server URL: {base_url}")
    port = parsed.port
    base_path = parsed.path.rstrip("/")
    if scheme == "https":
        ctx = ssl.create_default_context()
        conn: http.client.HTTPConnection = http.client.HTTPSConnection(
            host,
            port or 443,
            timeout=timeout,
            context=ctx,
        )
    elif scheme == "http":
        conn = http.client.HTTPConnection(host, port or 80, timeout=timeout)
    else:
        raise ServerError(f"Unsupported URL scheme '{scheme}' in {base_url}")
    return conn, base_path


def _parse_json_response(
    status: int,
    raw_body: bytes,
    *,
    url: str,
    secret_values: List[str],
) -> Dict[str, Any]:
    text = raw_body.decode("utf-8", errors="replace")
    parsed: Any = None
    if text.strip():
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            parsed = {"raw": redact_text(text[:500], secret_values)}

    if status < 200 or status >= 300:
        msg = f"OTA server returned HTTP {status} for {url}"
        if isinstance(parsed, dict) and parsed.get("detail"):
            msg = f"{msg}: {redact_text(str(parsed['detail']), secret_values)}"
        raise ServerError(
            msg,
            code=f"SERVER_HTTP_{status}",
            details={
                "status_code": status,
                "url": url,
                "response": parsed if isinstance(parsed, dict) else {"body": str(parsed)[:500]},
            },
        )

    if isinstance(parsed, dict):
        return parsed
    return {"data": parsed}


def _escape_disposition(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\r", "").replace("\n", "")


class OTAServerClient:
    """Communicate with the Unraid Xiaobai OTA Admin API over LAN / Tailscale."""

    def __init__(
        self,
        server_urls: List[str],
        admin_token: Optional[str],
        *,
        timeout: float = 15.0,
        upload_timeout: float = 600.0,
    ) -> None:
        self.server_urls = [u.rstrip("/") for u in server_urls if u.strip()]
        self.admin_token = admin_token
        self.timeout = timeout
        self.upload_timeout = upload_timeout
        self._active_url: Optional[str] = None

    def _secrets(self) -> List[str]:
        return [self.admin_token] if self.admin_token else []

    def _require_token(self) -> str:
        if not self.admin_token:
            raise ServerError(
                "OTA_ADMIN_TOKEN is not configured",
                code="MISSING_ADMIN_TOKEN",
                hint="Set OTA_ADMIN_TOKEN in /path/to/xiaobai-ota/.local/ota.env (chmod 600) or environment.",
            )
        return self.admin_token

    def check_health(self, url: str) -> Dict[str, Any]:
        conn, base_path = _open_connection(url, timeout=min(self.timeout, 5.0))
        path = f"{base_path}/healthz"
        try:
            conn.request("GET", path, headers={"Accept": "application/json"})
            resp = conn.getresponse()
            body = resp.read()
            if resp.status == 200:
                data = json.loads(body.decode("utf-8", errors="replace"))
                return {"url": url, "reachable": True, "status_code": resp.status, "body": data}
            return {"url": url, "reachable": False, "status_code": resp.status, "error": f"HTTP {resp.status}"}
        except Exception as exc:
            return {"url": url, "reachable": False, "status_code": None, "error": str(exc)}
        finally:
            conn.close()

    def probe_all_endpoints(self) -> List[Dict[str, Any]]:
        results = [self.check_health(u) for u in self.server_urls]
        for r in results:
            if r["reachable"]:
                self._active_url = r["url"]
                break
        return results

    def resolve_active_url(self) -> str:
        if self._active_url:
            return self._active_url
        if not self.server_urls:
            raise ServerError("No OTA server URLs configured")
        errors: List[str] = []
        for url in self.server_urls:
            probe = self.check_health(url)
            if probe["reachable"]:
                self._active_url = url
                return url
            errors.append(f"{url}: {probe.get('error')}")
        raise ServerError(
            "Unable to reach any configured OTA server endpoint",
            code="SERVER_UNREACHABLE",
            details={"attempts": errors},
            hint="Verify Unraid LAN (192.168.1.100:18820) or Tailscale (100.64.0.10:18820) connectivity.",
        )

    def _request_json(
        self,
        method: str,
        endpoint_path: str,
        *,
        body_obj: Optional[Dict[str, Any]] = None,
        require_auth: bool = True,
    ) -> Dict[str, Any]:
        base_url = self.resolve_active_url()
        conn, base_path = _open_connection(base_url, timeout=self.timeout)
        full_path = f"{base_path}{endpoint_path}"
        headers: Dict[str, str] = {"Accept": "application/json"}
        if require_auth:
            headers["Authorization"] = f"Bearer {self._require_token()}"

        body_bytes: Optional[bytes] = None
        if body_obj is not None:
            body_bytes = json.dumps(body_obj, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
            headers["Content-Length"] = str(len(body_bytes))

        try:
            conn.request(method, full_path, body=body_bytes, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
        except OSError as exc:
            raise ServerError(f"HTTP {method} {base_url}{endpoint_path} failed: {exc}") from exc
        finally:
            conn.close()

        return _parse_json_response(
            resp.status,
            raw,
            url=f"{base_url}{endpoint_path}",
            secret_values=self._secrets(),
        )

    def list_apps(self) -> List[Dict[str, Any]]:
        data = self._request_json("GET", "/api/v1/admin/apps")
        if "apps" in data and isinstance(data["apps"], list):
            return data["apps"]
        if "data" in data and isinstance(data["data"], list):
            return data["data"]
        return []

    def get_app(self, slug: str) -> Optional[Dict[str, Any]]:
        for app in self.list_apps():
            if app.get("slug") == slug:
                return app
        return None

    def register_app(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        return self._request_json("POST", "/api/v1/admin/apps", body_obj=payload)

    def rollback_app(
        self,
        slug: str,
        *,
        build_number: Optional[int] = None,
        release_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        safe_slug = validate_slug(slug)
        payload: Dict[str, Any] = {}
        if release_id is not None and build_number is not None:
            raise ConfigError("rollback_app accepts only one of build_number or release_id")
        if release_id is not None:
            payload["release_id"] = validate_release_id(release_id)
        elif build_number is not None:
            payload["build_number"] = validate_build_number(build_number)
        else:
            raise ConfigError("rollback_app requires either build_number or release_id")
        return self._request_json("POST", f"/api/v1/admin/apps/{safe_slug}/rollback", body_obj=payload)

    def publish_release(
        self,
        *,
        fields: Dict[str, str],
        files: Dict[str, Path],
    ) -> Dict[str, Any]:
        """Stream multipart/form-data upload to /api/v1/admin/publish without loading files into RAM."""
        base_url = self.resolve_active_url()
        token = self._require_token()
        boundary = f"----XBOTABoundary{secrets.token_hex(16)}"
        boundary_bytes = boundary.encode("ascii")

        # Build text parts and pre-calculate exact Content-Length for file parts
        text_chunks: List[bytes] = []
        for name, val in fields.items():
            safe_name = _escape_disposition(name)
            part = (
                b"--" + boundary_bytes + b"\r\n"
                + f'Content-Disposition: form-data; name="{safe_name}"\r\n\r\n'.encode("utf-8")
                + str(val).encode("utf-8")
                + b"\r\n"
            )
            text_chunks.append(part)

        file_parts: List[Tuple[bytes, Path, int]] = []
        for field_name, file_path in files.items():
            resolved = file_path.expanduser().resolve()
            if not resolved.is_file():
                raise ServerError(f"Upload file not found: {resolved}")
            file_size = resolved.stat().st_size
            ctype, _ = mimetypes.guess_type(resolved.name)
            if not ctype:
                ctype = "application/octet-stream"
            safe_field = _escape_disposition(field_name)
            safe_fname = _escape_disposition(resolved.name)
            header = (
                b"--" + boundary_bytes + b"\r\n"
                + f'Content-Disposition: form-data; name="{safe_field}"; filename="{safe_fname}"\r\n'.encode("utf-8")
                + f"Content-Type: {ctype}\r\n\r\n".encode("utf-8")
            )
            file_parts.append((header, resolved, file_size))

        closing = b"--" + boundary_bytes + b"--\r\n"

        total_length = sum(len(c) for c in text_chunks) + len(closing)
        for header, _, fsize in file_parts:
            total_length += len(header) + fsize + 2  # trailing \r\n

        conn, base_path = _open_connection(base_url, timeout=self.upload_timeout)
        full_path = f"{base_path}/api/v1/admin/publish"

        try:
            conn.putrequest("POST", full_path)
            conn.putheader("Authorization", f"Bearer {token}")
            conn.putheader("Accept", "application/json")
            conn.putheader("Content-Type", f"multipart/form-data; boundary={boundary}")
            conn.putheader("Content-Length", str(total_length))
            conn.endheaders()

            for chunk in text_chunks:
                conn.send(chunk)

            for header, fpath, _ in file_parts:
                conn.send(header)
                with fpath.open("rb") as fh:
                    while True:
                        buf = fh.read(STREAM_CHUNK_SIZE)
                        if not buf:
                            break
                        conn.send(buf)
                conn.send(b"\r\n")

            conn.send(closing)
            resp = conn.getresponse()
            raw = resp.read()
        except OSError as exc:
            raise ServerError(f"Streaming upload to {base_url}/api/v1/admin/publish failed: {exc}") from exc
        finally:
            conn.close()

        return _parse_json_response(
            resp.status,
            raw,
            url=f"{base_url}/api/v1/admin/publish",
            secret_values=self._secrets(),
        )
