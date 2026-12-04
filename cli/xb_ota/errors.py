"""Typed exception hierarchy and secret redaction helpers for xb-ota."""

from __future__ import annotations

from typing import Any, Dict, Iterable, Optional


class XBOTAError(Exception):
    """Base error with machine-readable code and optional structured details."""

    code: str = "XB_OTA_ERROR"

    def __init__(
        self,
        message: str,
        *,
        code: Optional[str] = None,
        details: Optional[Dict[str, Any]] = None,
        hint: Optional[str] = None,
    ) -> None:
        super().__init__(message)
        if code:
            self.code = code
        self.details = details or {}
        self.hint = hint

    def to_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "ok": False,
            "error": {
                "code": self.code,
                "message": str(self),
            },
        }
        if self.hint:
            payload["error"]["hint"] = self.hint
        if self.details:
            payload["error"]["details"] = self.details
        return payload


class ConfigError(XBOTAError):
    code = "CONFIG_ERROR"


class PreflightError(XBOTAError):
    code = "PREFLIGHT_ERROR"


class BuildVersionError(XBOTAError):
    code = "BUILD_VERSION_ERROR"


class XcodeBuildError(XBOTAError):
    code = "XCODE_BUILD_ERROR"


class AuditError(XBOTAError):
    code = "IPA_AUDIT_ERROR"


class ServerError(XBOTAError):
    code = "SERVER_ERROR"


def redact_text(text: str, secrets: Iterable[Optional[str]]) -> str:
    """Replace any non-empty secret values in text with a placeholder."""
    redacted = text
    for secret in secrets:
        if secret and len(secret) >= 4:
            redacted = redacted.replace(secret, "***REDACTED***")
    return redacted
