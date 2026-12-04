"""Optional dynamic integration with Module C's notify.dispatcher.NotifyDispatcher."""

from __future__ import annotations

import importlib
import logging
import sys
from pathlib import Path
from typing import Any

logger = logging.getLogger("xiaobai_ota.notifier")


class OptionalNotifier:
    """Safely invokes notify.dispatcher.NotifyDispatcher if installed/mounted on PYTHONPATH."""

    def __init__(self, notify_dir: Path | None = None) -> None:
        self._notify_dir = notify_dir
        self._dispatcher: Any | None = None
        self._loaded = False

    def _get_dispatcher(self) -> Any | None:
        if self._loaded:
            return self._dispatcher
        self._loaded = True

        if self._notify_dir and self._notify_dir.exists():
            candidate = str(self._notify_dir)
            if candidate not in sys.path:
                sys.path.insert(0, candidate)

        try:
            mod = importlib.import_module("notify.dispatcher")
            cls = getattr(mod, "NotifyDispatcher", None)
            if cls is None:
                return None
            self._dispatcher = cls.from_env()
        except Exception as exc:
            logger.info("NotifyDispatcher not active (%s); continuing without notifications", type(exc).__name__)
            self._dispatcher = None
        return self._dispatcher

    def notify_release(self, payload: dict[str, Any]) -> dict[str, Any]:
        dispatcher = self._get_dispatcher()
        if dispatcher is None:
            return {"enabled": False, "sent": False}
        try:
            result = dispatcher.notify_release(payload)
            return {"enabled": True, "result": result}
        except Exception as exc:
            logger.warning("Release notification failed safely: %s", type(exc).__name__)
            return {"enabled": True, "sent": False, "error": type(exc).__name__}

    def notify_expiry_alert(self, payload: dict[str, Any]) -> dict[str, Any]:
        dispatcher = self._get_dispatcher()
        if dispatcher is None:
            return {"enabled": False, "sent": False}
        try:
            result = dispatcher.notify_expiry_alert(payload)
            return {"enabled": True, "result": result}
        except Exception as exc:
            logger.warning("Expiry alert notification failed safely: %s", type(exc).__name__)
            return {"enabled": True, "sent": False, "error": type(exc).__name__}
