"""Xiaobai Family iOS OTA — Pluggable Notification Dispatcher (Module C).

Stdlib-only, fail-safe notification dispatcher supporting Telegram Bot API,
Bark, and generic JSON Webhooks with strict secret redaction.
"""

from .dispatcher import NotifyConfig, NotifyDispatcher

__all__ = ["NotifyConfig", "NotifyDispatcher"]
