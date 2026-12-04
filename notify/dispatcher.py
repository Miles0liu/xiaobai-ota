"""Pluggable, fail-safe notification dispatcher for Xiaobai Family iOS OTA.

Implements ARCHITECTURE_SPEC.md Section 7 using Python 3 standard library only:
- Telegram Bot API (@your_ota_bot via read-only secret files or env vars)
- Bark (optional)
- Generic Webhook (optional)

Security guarantees:
- Secrets (bot tokens, Bark device keys, Webhook secret path segments, query
  secrets, and URL credentials) are never logged, never included in repr(), and
  always scrubbed from returned error strings and log records.
- All formatting, coercion, serialization, and network errors are caught and
  returned as structured dicts so notification failures never disrupt release
  or health-reporting flows.
"""

from __future__ import annotations

import datetime
import html
import json
import logging
import math
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

logger = logging.getLogger("xiaobai_ota.notify")

DEFAULT_TG_TOKEN_FILE = "/run/xb-tg/telegram-token"
DEFAULT_TG_CHAT_ID_FILE = "/run/xb-tg/telegram-chat-id"
DEFAULT_TG_API_BASE = "https://api.telegram.org"
DEFAULT_TIMEOUT_SECONDS = 8.0
DEFAULT_MAX_RETRIES = 2
DEFAULT_RETRY_BACKOFF_SECONDS = 0.5

REDACTED = "<REDACTED>"

_TG_BOT_TOKEN_RE = re.compile(r"bot\d+:[A-Za-z0-9_-]+")
_URL_USERINFO_RE = re.compile(r"(https?://)([^/\s:@]+:[^/\s@]+)@")
_QUERY_SECRET_RE = re.compile(
    r"([?&](?:token|key|secret|sig|password|apikey|api_key|access_token)=)[^&\s\"']+",
    re.IGNORECASE,
)

TransportFn = Callable[
    [str, str, Dict[str, str], bytes, float],
    Tuple[int, str],
]


def _read_secret_file(path_str: str) -> str:
    """Safely read a single secret from a file, returning empty string on error."""
    if not path_str:
        return ""
    try:
        content = Path(path_str).read_text(encoding="utf-8").strip()
        return content
    except OSError:
        return ""


def _resolve_secret(
    env: Mapping[str, str],
    file_env_key: str,
    default_file_path: str,
    direct_env_key: str,
) -> str:
    """Resolve a secret from file env var (or default path) with env fallback."""
    if file_env_key in env:
        configured_path = env.get(file_env_key, "").strip()
        if configured_path:
            from_file = _read_secret_file(configured_path)
            if from_file:
                return from_file
        return env.get(direct_env_key, "").strip()

    from_default_file = _read_secret_file(default_file_path)
    if from_default_file:
        return from_default_file
    return env.get(direct_env_key, "").strip()


def _safe_str(value: Any, default: str = "") -> str:
    """Safely coerce any value to string without ever raising."""
    if value is None:
        return default
    try:
        return str(value)
    except Exception:
        return default if default else f"<{type(value).__name__}>"


def _safe_int(value: Any) -> Optional[int]:
    """Safely coerce finite numeric values to int; returns None for inf/nan/invalid."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    except Exception:
        return None


def _parse_float(raw: Optional[str], default: float, low: float, high: float) -> float:
    if not raw:
        return default
    try:
        val = float(raw)
        if not math.isfinite(val):
            return default
        return max(low, min(high, val))
    except (TypeError, ValueError, OverflowError):
        return default


def _parse_int(raw: Optional[str], default: int, low: int, high: int) -> int:
    if not raw:
        return default
    val = _safe_int(raw)
    if val is None:
        return default
    return max(low, min(high, val))


def _mask_url(url: str) -> str:
    """Return scheme://host/<REDACTED> so path keys and query secrets never leak."""
    try:
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme and parsed.hostname:
            port_part = f":{parsed.port}" if parsed.port else ""
            return f"{parsed.scheme}://{parsed.hostname}{port_part}/{REDACTED}"
    except ValueError:
        pass
    return REDACTED


def _extract_url_secrets(url: str, *, is_bark: bool = False) -> Tuple[List[Tuple[str, str]], List[str]]:
    """Extract URL variants (mapped to masked URL) and secret path/query fragments."""
    url_replacements: List[Tuple[str, str]] = []
    secret_tokens: List[str] = []

    if not url:
        return url_replacements, secret_tokens

    masked = _mask_url(url)
    variants = {url}
    stripped = url.rstrip("/")
    if stripped:
        variants.add(stripped)
        variants.add(stripped + "/")
    for variant in variants:
        url_replacements.append((variant, masked))

    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        return url_replacements, secret_tokens

    if parsed.scheme and parsed.netloc and parsed.path:
        base_no_query = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
        for variant in (base_no_query, base_no_query.rstrip("/"), base_no_query.rstrip("/") + "/"):
            if variant and variant not in variants:
                variants.add(variant)
                url_replacements.append((variant, masked))

    if parsed.password:
        secret_tokens.append(parsed.password)
        unq_pw = urllib.parse.unquote(parsed.password)
        if unq_pw:
            secret_tokens.append(unq_pw)

    stripped_path = parsed.path.strip("/")
    if stripped_path:
        # Full stripped path (when multi-segment, Bark key, or >= 6 chars)
        if is_bark or "/" in stripped_path or len(stripped_path) >= 6:
            secret_tokens.append(stripped_path)
            unq_path = urllib.parse.unquote(stripped_path)
            if unq_path and (is_bark or "/" in unq_path or len(unq_path) >= 6):
                secret_tokens.append(unq_path)

        # Individual non-trivial path segments
        for seg in stripped_path.split("/"):
            if not seg:
                continue
            unq_seg = urllib.parse.unquote(seg)
            if len(seg) >= 6 or (is_bark and seg.lower() not in {"push", "ping"}):
                secret_tokens.append(seg)
            if len(unq_seg) >= 6 or (is_bark and unq_seg and unq_seg.lower() not in {"push", "ping"}):
                secret_tokens.append(unq_seg)

    if parsed.query:
        if len(parsed.query) >= 4:
            secret_tokens.append(parsed.query)
        for _key, val in urllib.parse.parse_qsl(parsed.query, keep_blank_values=False):
            if val and len(val) >= 4:
                secret_tokens.append(val)
                q_val = urllib.parse.quote(val, safe="")
                if q_val and len(q_val) >= 4:
                    secret_tokens.append(q_val)

    return url_replacements, secret_tokens


def _format_bytes(num_bytes: Any) -> str:
    size = _safe_int(num_bytes)
    if size is None or size < 0:
        return ""
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    if size < 1024 * 1024 * 1024:
        return f"{size / (1024 * 1024):.2f} MB"
    return f"{size / (1024 * 1024 * 1024):.2f} GB"


def _truncate(text: str, limit: int = 1200) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _utc_now_iso() -> str:
    return (
        datetime.datetime.now(datetime.timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def _safe_json_default(obj: Any) -> str:
    return _safe_str(obj, default=f"<{type(obj).__name__}>")


def _sanitize_json_value(value: Any, *, _depth: int = 0) -> Any:
    """Recursively ensure values are JSON-safe (no inf/nan floats, no crashing __str__)."""
    if _depth > 8:
        return _safe_str(value)
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Mapping):
        out: Dict[str, Any] = {}
        try:
            items = list(value.items())
        except Exception:
            return _safe_str(value)
        for k, v in items:
            out[_safe_str(k)] = _sanitize_json_value(v, _depth=_depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [_sanitize_json_value(v, _depth=_depth + 1) for v in value]
    return _safe_str(value)


def _default_transport(
    url: str,
    method: str,
    headers: Dict[str, str],
    body: bytes,
    timeout: float,
) -> Tuple[int, str]:
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        status = getattr(resp, "status", None)
        if status is None:
            status = resp.getcode()
        raw = resp.read(4096)
        return int(status), raw.decode("utf-8", errors="replace")


@dataclass(frozen=True)
class NotifyConfig:
    """Configuration for NotifyDispatcher; secrets are excluded from repr()."""

    tg_token: str = ""
    tg_chat_id: str = ""
    tg_api_base: str = DEFAULT_TG_API_BASE
    bark_url: str = ""
    webhook_url: str = ""
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    max_retries: int = DEFAULT_MAX_RETRIES
    retry_backoff_seconds: float = DEFAULT_RETRY_BACKOFF_SECONDS

    def __repr__(self) -> str:
        return (
            "NotifyConfig("
            f"telegram_configured={self.telegram_configured}, "
            f"bark_configured={self.bark_configured}, "
            f"webhook_configured={self.webhook_configured}, "
            f"timeout_seconds={self.timeout_seconds}, "
            f"max_retries={self.max_retries})"
        )

    @property
    def telegram_configured(self) -> bool:
        return bool(self.tg_token and self.tg_chat_id)

    @property
    def bark_configured(self) -> bool:
        return bool(self.bark_url)

    @property
    def webhook_configured(self) -> bool:
        return bool(self.webhook_url)


class NotifyDispatcher:
    """Non-blocking, fail-safe notification dispatcher for OTA events."""

    def __init__(
        self,
        config: NotifyConfig,
        *,
        transport: Optional[TransportFn] = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self._config = config
        self._transport: TransportFn = transport or _default_transport
        self._sleep = sleep_fn
        self._url_redactions, self._secret_literals = self._build_redaction_rules()

    def _build_redaction_rules(self) -> Tuple[List[Tuple[str, str]], List[str]]:
        url_pairs: List[Tuple[str, str]] = []
        literals: List[str] = []

        if self._config.tg_token:
            literals.append(self._config.tg_token)
            q_tok = urllib.parse.quote(self._config.tg_token, safe="")
            if q_tok:
                literals.append(q_tok)

        if self._config.bark_url:
            pairs, toks = _extract_url_secrets(self._config.bark_url, is_bark=True)
            url_pairs.extend(pairs)
            literals.extend(toks)

        if self._config.webhook_url:
            pairs, toks = _extract_url_secrets(self._config.webhook_url, is_bark=False)
            url_pairs.extend(pairs)
            literals.extend(toks)

        # Deduplicate and sort longest-first so full URLs/paths scrub before sub-segments
        seen_urls: Dict[str, str] = {}
        for needle, repl in url_pairs:
            if needle:
                seen_urls[needle] = repl
        sorted_url_pairs = sorted(seen_urls.items(), key=lambda kv: len(kv[0]), reverse=True)
        sorted_literals = sorted({s for s in literals if s}, key=len, reverse=True)
        return sorted_url_pairs, sorted_literals

    def __repr__(self) -> str:
        return (
            "NotifyDispatcher("
            f"telegram={'configured' if self._config.telegram_configured else 'unconfigured'}, "
            f"bark={'configured' if self._config.bark_configured else 'unconfigured'}, "
            f"webhook={'configured' if self._config.webhook_configured else 'unconfigured'})"
        )

    @property
    def config(self) -> NotifyConfig:
        return self._config

    @classmethod
    def from_env(
        cls,
        env: Optional[Mapping[str, str]] = None,
        *,
        transport: Optional[TransportFn] = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> "NotifyDispatcher":
        """Build a NotifyDispatcher from environment variables and secret files."""
        source = os.environ if env is None else env

        tg_token = _resolve_secret(
            source,
            "OTA_TG_TOKEN_FILE",
            DEFAULT_TG_TOKEN_FILE,
            "OTA_TG_TOKEN",
        )
        tg_chat_id = _resolve_secret(
            source,
            "OTA_TG_CHAT_ID_FILE",
            DEFAULT_TG_CHAT_ID_FILE,
            "OTA_TG_CHAT_ID",
        )
        tg_api_base = (
            source.get("OTA_TG_API_BASE", DEFAULT_TG_API_BASE).strip().rstrip("/")
            or DEFAULT_TG_API_BASE
        )
        bark_url = source.get("OTA_BARK_URL", "").strip()
        webhook_url = source.get("OTA_WEBHOOK_URL", "").strip()
        timeout_seconds = _parse_float(
            source.get("OTA_NOTIFY_TIMEOUT"),
            DEFAULT_TIMEOUT_SECONDS,
            low=0.5,
            high=60.0,
        )
        max_retries = _parse_int(
            source.get("OTA_NOTIFY_RETRIES"),
            DEFAULT_MAX_RETRIES,
            low=0,
            high=5,
        )

        config = NotifyConfig(
            tg_token=tg_token,
            tg_chat_id=tg_chat_id,
            tg_api_base=tg_api_base,
            bark_url=bark_url,
            webhook_url=webhook_url,
            timeout_seconds=timeout_seconds,
            max_retries=max_retries,
        )
        return cls(config, transport=transport, sleep_fn=sleep_fn)

    def redact(self, text: Any) -> str:
        """Scrub all configured tokens, secret URL paths, and query secrets from text."""
        if text is None or text == "":
            return ""
        cleaned = _safe_str(text)
        for needle, replacement in self._url_redactions:
            cleaned = cleaned.replace(needle, replacement)
        for secret in self._secret_literals:
            cleaned = cleaned.replace(secret, REDACTED)
        cleaned = _TG_BOT_TOKEN_RE.sub(f"bot{REDACTED}", cleaned)
        cleaned = _URL_USERINFO_RE.sub(rf"\1{REDACTED}@", cleaned)
        cleaned = _QUERY_SECRET_RE.sub(rf"\1{REDACTED}", cleaned)
        return cleaned

    def _error_all_channels(self, err: str) -> Dict[str, Dict[str, Any]]:
        def _entry(configured: bool) -> Dict[str, Any]:
            if configured:
                return {
                    "configured": True,
                    "sent": False,
                    "status_code": None,
                    "attempts": 0,
                    "error": err,
                }
            return {
                "configured": False,
                "sent": False,
                "skipped": True,
                "error": err,
            }

        return {
            "telegram": _entry(self._config.telegram_configured),
            "bark": _entry(self._config.bark_configured),
            "webhook": _entry(self._config.webhook_configured),
        }

    def notify_release(self, payload: dict) -> dict:
        """Send a release notification across all configured channels.

        Never raises; returns structured per-channel status dict.
        """
        try:
            data = dict(payload) if isinstance(payload, Mapping) else {}
            tg_html, title, plain_body, portal_url = self._format_release(data)
            webhook_body: Dict[str, Any] = {
                "event": "release",
                "timestamp": _utc_now_iso(),
                "title": title,
                "summary": plain_body,
                "payload": self._sanitize_webhook_payload(data),
            }

            return {
                "telegram": self._send_telegram(tg_html),
                "bark": self._send_bark(
                    title=title,
                    body=plain_body,
                    group="XiaobaiOTA",
                    url=portal_url,
                ),
                "webhook": self._send_webhook(webhook_body),
            }
        except Exception as exc:
            err = self.redact(f"notify_release error ({type(exc).__name__}): {_safe_str(exc)}")
            logger.warning("Notify release aborted safely: %s", err)
            return self._error_all_channels(err)

    def notify_expiry_alert(self, payload: dict) -> dict:
        """Send a certificate/profile/TLS expiry alert across all configured channels.

        Never raises; returns structured per-channel status dict.
        """
        try:
            data = dict(payload) if isinstance(payload, Mapping) else {}
            tg_html, title, plain_body, severity, portal_url = self._format_expiry_alert(data)
            webhook_body: Dict[str, Any] = {
                "event": "expiry_alert",
                "severity": severity,
                "timestamp": _utc_now_iso(),
                "title": title,
                "summary": plain_body,
                "payload": self._sanitize_webhook_payload(data),
            }

            bark_extra: Dict[str, Any] = {}
            if severity == "critical":
                bark_extra["level"] = "timeSensitive"

            return {
                "telegram": self._send_telegram(tg_html),
                "bark": self._send_bark(
                    title=title,
                    body=plain_body,
                    group="XiaobaiOTA-Alert",
                    url=portal_url,
                    extra=bark_extra,
                ),
                "webhook": self._send_webhook(webhook_body),
            }
        except Exception as exc:
            err = self.redact(
                f"notify_expiry_alert error ({type(exc).__name__}): {_safe_str(exc)}"
            )
            logger.warning("Notify expiry alert aborted safely: %s", err)
            return self._error_all_channels(err)

    # ------------------------------------------------------------------
    # Message formatters
    # ------------------------------------------------------------------

    def _format_release(self, data: Dict[str, Any]) -> Tuple[str, str, str, str]:
        slug = _safe_str(data.get("slug") or "unknown").strip() or "unknown"
        display_name = _safe_str(data.get("display_name") or slug).strip() or slug
        version = _safe_str(data.get("version") or "0.0.0").strip() or "0.0.0"
        build_number = data.get("build_number", data.get("build"))
        build_int = _safe_int(build_number)
        if build_int is not None:
            build_str = str(build_int)
        elif build_number is not None:
            build_str = _safe_str(build_number, default="?").strip() or "?"
        else:
            build_str = "?"
        channel = _safe_str(data.get("channel") or "stable").strip() or "stable"
        signing_method = _safe_str(data.get("signing_method") or "").strip()
        bundle_id = _safe_str(data.get("bundle_id") or "").strip()
        release_id = _safe_str(data.get("release_id") or "").strip()
        release_notes = _truncate(_safe_str(data.get("release_notes") or "").strip(), 1200)
        size_text = _format_bytes(data.get("ipa_size_bytes"))
        git_commit = _safe_str(data.get("git_commit") or "").strip()
        portal_url = _safe_str(data.get("portal_url") or "").strip()

        title = f"新版本已发布：{display_name} v{version} (Build {build_str})"

        html_lines: List[str] = [
            f"<b>📦 新版本已发布：{html.escape(display_name, quote=False)}</b>",
            (
                f"• 应用：<code>{html.escape(slug, quote=False)}</code> · "
                f"版本：<b>v{html.escape(version, quote=False)}</b> "
                f"(Build {html.escape(build_str, quote=False)})"
            ),
        ]

        meta_parts = [f"通道：{html.escape(channel, quote=False)}"]
        if size_text:
            meta_parts.append(f"大小：{html.escape(size_text, quote=False)}")
        if signing_method:
            meta_parts.append(f"签名：{html.escape(signing_method, quote=False)}")
        html_lines.append("• " + " · ".join(meta_parts))

        if bundle_id:
            html_lines.append(f"• Bundle ID：<code>{html.escape(bundle_id, quote=False)}</code>")
        if release_id:
            html_lines.append(f"• Release：<code>{html.escape(release_id, quote=False)}</code>")
        if git_commit:
            html_lines.append(f"• Commit：<code>{html.escape(git_commit[:12], quote=False)}</code>")
        if release_notes:
            html_lines.append(f"• 更新说明：{html.escape(release_notes, quote=False)}")
        if portal_url:
            safe_href = html.escape(portal_url, quote=True)
            safe_text = html.escape(portal_url, quote=False)
            html_lines.append(f'• 门户入口：<a href="{safe_href}">{safe_text}</a>')

        plain_parts: List[str] = [
            f"应用：{display_name} ({slug})",
            f"版本：v{version} (Build {build_str}) · 通道：{channel}",
        ]
        if size_text:
            plain_parts.append(f"体积：{size_text}")
        if release_notes:
            plain_parts.append(f"更新说明：{release_notes}")
        if portal_url:
            plain_parts.append(f"门户：{portal_url}")

        return "\n".join(html_lines), title, "\n".join(plain_parts), portal_url

    def _format_expiry_alert(
        self, data: Dict[str, Any]
    ) -> Tuple[str, str, str, str, str]:
        details_obj = data.get("details") if isinstance(data.get("details"), Mapping) else None
        raw_items = (
            data.get("items")
            or data.get("alerts")
            or (details_obj.get("items") if details_obj else None)
            or (details_obj.get("alerts") if details_obj else None)
            or (details_obj.get("checks") if details_obj else None)
        )
        items: List[Dict[str, Any]] = []
        if isinstance(raw_items, list):
            for entry in raw_items:
                if isinstance(entry, Mapping):
                    items.append(dict(entry))
        elif details_obj:
            for bucket_key, kind_name in (
                ("certificate", "certificate"),
                ("profile", "profile"),
                ("tls", "tls"),
            ):
                bucket = details_obj.get(bucket_key)
                if isinstance(bucket, Mapping):
                    entry = dict(bucket)
                    entry.setdefault("kind", kind_name)
                    items.append(entry)
            for list_key, kind_name in (
                ("certificates", "certificate"),
                ("profiles", "profile"),
                ("tls_certs", "tls"),
            ):
                seq = details_obj.get(list_key)
                if isinstance(seq, list):
                    for bucket in seq:
                        if isinstance(bucket, Mapping):
                            entry = dict(bucket)
                            entry.setdefault("kind", kind_name)
                            items.append(entry)

        if not items and any(
            k in data
            for k in ("name", "subject", "kind", "days_remaining", "days_left", "expires_at")
        ):
            items.append(data)

        severity = _safe_str(
            data.get("severity") or data.get("level") or data.get("status") or ""
        ).strip().lower()
        if not severity:
            severity = "warning"
            for item in items:
                item_sev = _safe_str(item.get("severity") or item.get("status") or "").lower()
                days_val = _safe_int(item.get("days_remaining", item.get("days_left")))
                if item_sev in ("critical", "expired", "error"):
                    severity = "critical"
                    break
                if days_val is not None and days_val <= 7:
                    severity = "critical"
                    break

        icon = "🔴" if severity == "critical" else "⚠️"
        sev_label = "严重" if severity == "critical" else ("预警" if severity == "warning" else severity)
        custom_title = _safe_str(data.get("title") or "").strip()
        title = custom_title or f"证书/描述文件到期{sev_label}"

        html_lines: List[str] = [
            f"<b>{icon} {html.escape(title, quote=False)}</b>",
        ]
        plain_lines: List[str] = []

        summary = _safe_str(data.get("summary") or data.get("message") or "").strip()
        if summary:
            html_lines.append(html.escape(_truncate(summary, 600), quote=False))
            plain_lines.append(_truncate(summary, 600))

        for item in items[:15]:
            name = (
                _safe_str(
                    item.get("name") or item.get("subject") or item.get("target") or "未命名项"
                ).strip()
                or "未命名项"
            )
            kind = _safe_str(item.get("kind") or item.get("type") or "").strip()
            days = item.get("days_remaining", item.get("days_left"))
            expires_at = _safe_str(item.get("expires_at") or "").strip()
            message = _safe_str(item.get("message") or "").strip()

            kind_suffix = f"（{kind}）" if kind else ""
            detail_parts: List[str] = []
            if days is not None:
                d_int = _safe_int(days)
                if d_int is not None:
                    if d_int <= 0:
                        detail_parts.append(f"已过期 {abs(d_int)} 天")
                    else:
                        detail_parts.append(f"剩余 {d_int} 天")
                elif not (isinstance(days, float) and not math.isfinite(days)):
                    detail_parts.append(f"剩余 {_safe_str(days)}")
            if expires_at:
                detail_parts.append(f"到期 {expires_at}")
            if message:
                detail_parts.append(_truncate(message, 200))

            detail_text = "，".join(detail_parts) if detail_parts else "请尽快检查续期"
            html_lines.append(
                f"• <b>{html.escape(name, quote=False)}</b>"
                f"{html.escape(kind_suffix, quote=False)}："
                f"{html.escape(detail_text, quote=False)}"
            )
            plain_lines.append(f"- {name}{kind_suffix}: {detail_text}")

        if not items and not summary:
            fallback = "检测到证书、描述文件或 TLS 临近到期，请尽快通过 xb-ota doctor 检查。"
            html_lines.append(f"• {fallback}")
            plain_lines.append(fallback)

        source = _safe_str(
            data.get("source") or data.get("host") or data.get("reporter") or ""
        ).strip()
        checked_at = _safe_str(data.get("checked_at") or data.get("reported_at") or "").strip()
        footer_parts: List[str] = []
        if source:
            footer_parts.append(f"来源：{source}")
        if checked_at:
            footer_parts.append(f"时间：{checked_at}")
        if footer_parts:
            footer = " · ".join(footer_parts)
            html_lines.append(f"<i>{html.escape(footer, quote=False)}</i>")
            plain_lines.append(footer)

        portal_url = _safe_str(data.get("portal_url") or "").strip()
        if portal_url:
            safe_href = html.escape(portal_url, quote=True)
            safe_text = html.escape(portal_url, quote=False)
            html_lines.append(f'• 查看健康状态：<a href="{safe_href}">{safe_text}</a>')

        return "\n".join(html_lines), title, "\n".join(plain_lines), severity, portal_url

    def _sanitize_webhook_payload(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """Strip credential-like keys and make values strictly JSON-safe."""
        blocked = {"token", "secret", "password", "admin_token", "client_token", "hmac_secret"}
        clean: Dict[str, Any] = {}
        for k, v in data.items():
            key_str = _safe_str(k)
            key_lower = key_str.lower()
            if any(b in key_lower for b in blocked):
                continue
            clean[key_str] = _sanitize_json_value(v)
        return clean

    # ------------------------------------------------------------------
    # Channel senders
    # ------------------------------------------------------------------

    def _send_telegram(self, html_text: str) -> Dict[str, Any]:
        if not self._config.telegram_configured:
            return {
                "configured": False,
                "sent": False,
                "skipped": True,
                "error": None,
            }

        url = f"{self._config.tg_api_base}/bot{self._config.tg_token}/sendMessage"
        body = {
            "chat_id": self._config.tg_chat_id,
            "text": _truncate(html_text, 4000),
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        return self._post_json(url, body, channel="telegram", check_telegram_ok=True)

    def _send_bark(
        self,
        *,
        title: str,
        body: str,
        group: str,
        url: str = "",
        extra: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        if not self._config.bark_configured:
            return {
                "configured": False,
                "sent": False,
                "skipped": True,
                "error": None,
            }

        payload: Dict[str, Any] = {
            "title": _truncate(title, 200),
            "body": _truncate(body, 2000),
            "group": group,
        }
        if url:
            payload["url"] = url
        if extra:
            payload.update(extra)

        return self._post_json(self._config.bark_url, payload, channel="bark")

    def _send_webhook(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        if not self._config.webhook_configured:
            return {
                "configured": False,
                "sent": False,
                "skipped": True,
                "error": None,
            }
        return self._post_json(self._config.webhook_url, payload, channel="webhook")

    # ------------------------------------------------------------------
    # HTTP transport with timeout, retry & strict secret redaction
    # ------------------------------------------------------------------

    def _post_json(
        self,
        url: str,
        payload: Dict[str, Any],
        *,
        channel: str,
        check_telegram_ok: bool = False,
    ) -> Dict[str, Any]:
        try:
            body_bytes = json.dumps(
                payload,
                ensure_ascii=False,
                allow_nan=False,
                default=_safe_json_default,
            ).encode("utf-8")
        except Exception as exc:
            err = self.redact(f"json encode error ({type(exc).__name__}): {_safe_str(exc)}")
            logger.warning("Notify channel=%s failed to encode payload: %s", channel, err)
            return {
                "configured": True,
                "sent": False,
                "status_code": None,
                "attempts": 0,
                "error": err,
            }

        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
            "User-Agent": "XiaobaiOTA-Notify/1.0",
        }

        total_attempts = 1 + max(0, self._config.max_retries)
        last_error: Optional[str] = None
        last_status: Optional[int] = None

        for attempt in range(1, total_attempts + 1):
            retryable = False
            try:
                status_code, resp_text = self._transport(
                    url,
                    "POST",
                    headers,
                    body_bytes,
                    self._config.timeout_seconds,
                )
                last_status = status_code

                if 200 <= status_code < 300:
                    if check_telegram_ok and resp_text:
                        tg_err, tg_retryable = self._inspect_telegram_response(resp_text)
                        if tg_err is not None:
                            last_error = self.redact(tg_err)
                            retryable = tg_retryable
                        else:
                            return {
                                "configured": True,
                                "sent": True,
                                "status_code": status_code,
                                "attempts": attempt,
                                "error": None,
                            }
                    else:
                        return {
                            "configured": True,
                            "sent": True,
                            "status_code": status_code,
                            "attempts": attempt,
                            "error": None,
                        }
                else:
                    snippet = _truncate(self.redact(resp_text.strip()), 200)
                    last_error = self.redact(
                        f"HTTP {status_code}" + (f": {snippet}" if snippet else "")
                    )
                    retryable = status_code == 429 or 500 <= status_code < 600

            except urllib.error.HTTPError as exc:
                last_status = getattr(exc, "code", None)
                err_body = ""
                try:
                    if exc.fp is not None:
                        err_body = exc.read(512).decode("utf-8", errors="replace").strip()
                except Exception:
                    err_body = ""
                detail = f"HTTP {last_status}: {self.redact(_safe_str(exc.reason))}"
                if err_body:
                    detail += f" ({_truncate(self.redact(err_body), 200)})"
                last_error = self.redact(detail)
                retryable = last_status == 429 or (
                    isinstance(last_status, int) and 500 <= last_status < 600
                )

            except urllib.error.URLError as exc:
                last_status = None
                last_error = self.redact(f"network error: {_safe_str(exc.reason)}")
                retryable = True

            except (TimeoutError, OSError) as exc:
                last_status = None
                last_error = self.redact(f"transport error: {_safe_str(exc)}")
                retryable = True

            except Exception as exc:
                last_status = None
                last_error = self.redact(f"{type(exc).__name__}: {_safe_str(exc)}")
                retryable = False

            if retryable and attempt < total_attempts:
                delay = self._config.retry_backoff_seconds * (2 ** (attempt - 1))
                if delay > 0:
                    try:
                        self._sleep(delay)
                    except Exception:
                        pass
                continue
            break

        logger.warning(
            "Notify channel=%s failed after %d attempt(s): %s",
            channel,
            attempt,
            last_error,
        )
        return {
            "configured": True,
            "sent": False,
            "status_code": last_status,
            "attempts": attempt,
            "error": last_error,
        }

    def _inspect_telegram_response(self, resp_text: str) -> Tuple[Optional[str], bool]:
        try:
            parsed = json.loads(resp_text)
        except ValueError:
            return None, False
        if isinstance(parsed, dict) and parsed.get("ok") is False:
            code = parsed.get("error_code")
            desc = _safe_str(parsed.get("description") or "Telegram API returned ok=false")
            retryable = code == 429 or (isinstance(code, int) and 500 <= code < 600)
            return f"Telegram error {code}: {desc}", retryable
        return None, False
