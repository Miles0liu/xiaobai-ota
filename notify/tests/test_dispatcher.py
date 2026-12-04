"""Comprehensive unit tests for NotifyDispatcher (Module C)."""

from __future__ import annotations

import io
import json
import logging
import tempfile
import unittest
import urllib.error
from pathlib import Path
from typing import Any, Dict, List, Tuple
from unittest.mock import patch

from notify import NotifyConfig, NotifyDispatcher


class FakeTransport:
    """Controllable HTTP transport stub for deterministic testing."""

    def __init__(self, responses: List[Any]) -> None:
        self.responses = list(responses)
        self.calls: List[Dict[str, Any]] = []

    def __call__(
        self,
        url: str,
        method: str,
        headers: Dict[str, str],
        body: bytes,
        timeout: float,
    ) -> Tuple[int, str]:
        self.calls.append(
            {
                "url": url,
                "method": method,
                "headers": dict(headers),
                "body": json.loads(body.decode("utf-8")),
                "timeout": timeout,
            }
        )
        if not self.responses:
            return 200, '{"ok": true}'
        nxt = self.responses.pop(0)
        if isinstance(nxt, BaseException):
            raise nxt
        if callable(nxt):
            return nxt(url, method, headers, body, timeout)
        return nxt


class TestNotifyDispatcher(unittest.TestCase):
    def test_unconfigured_is_graceful_noop(self) -> None:
        transport = FakeTransport([])
        env = {
            "OTA_TG_TOKEN_FILE": "",
            "OTA_TG_CHAT_ID_FILE": "",
        }
        dispatcher = NotifyDispatcher.from_env(env=env, transport=transport)
        res = dispatcher.notify_release({"slug": "canary", "version": "1.0.0", "build_number": 1})

        self.assertEqual(len(transport.calls), 0)
        for ch in ("telegram", "bark", "webhook"):
            self.assertFalse(res[ch]["configured"])
            self.assertFalse(res[ch]["sent"])
            self.assertTrue(res[ch]["skipped"])
            self.assertIsNone(res[ch]["error"])

        alert_res = dispatcher.notify_expiry_alert({"name": "Dev Cert", "days_remaining": 10})
        self.assertEqual(len(transport.calls), 0)
        self.assertTrue(alert_res["telegram"]["skipped"])

    def test_telegram_loads_secrets_from_files_and_formats_release(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            token_file = Path(tmp) / "telegram-token"
            chat_file = Path(tmp) / "telegram-chat-id"
            fake_token = "123456789:AAFakeTestBotToken_ABC123xyz"
            token_file.write_text(f"  {fake_token}\n", encoding="utf-8")
            chat_file.write_text("987654321\n", encoding="utf-8")

            transport = FakeTransport([(200, '{"ok": true, "result": {"message_id": 42}}')])
            env = {
                "OTA_TG_TOKEN_FILE": str(token_file),
                "OTA_TG_CHAT_ID_FILE": str(chat_file),
            }
            dispatcher = NotifyDispatcher.from_env(env=env, transport=transport)

            # repr must never leak secrets
            self.assertNotIn(fake_token, repr(dispatcher))
            self.assertNotIn(fake_token, repr(dispatcher.config))

            result = dispatcher.notify_release(
                {
                    "slug": "canary",
                    "display_name": "OTA <金丝雀> & 测试",
                    "version": "1.2.0",
                    "build_number": 7,
                    "channel": "stable",
                    "signing_method": "debugging",
                    "bundle_id": "com.example.ota.canary",
                    "release_id": "rel_20261202_b0007_a1b2c3d4",
                    "ipa_size_bytes": 2 * 1024 * 1024 + 512 * 1024,
                    "release_notes": "修复 <闪退> & 提速 30%",
                    "portal_url": "https://openota.example.com",
                }
            )

            self.assertTrue(result["telegram"]["sent"])
            self.assertEqual(result["telegram"]["attempts"], 1)
            self.assertIsNone(result["telegram"]["error"])
            self.assertTrue(result["bark"]["skipped"])
            self.assertTrue(result["webhook"]["skipped"])

            self.assertEqual(len(transport.calls), 1)
            call = transport.calls[0]
            self.assertEqual(
                call["url"],
                f"https://api.telegram.org/bot{fake_token}/sendMessage",
            )
            self.assertEqual(call["body"]["chat_id"], "987654321")
            self.assertEqual(call["body"]["parse_mode"], "HTML")
            self.assertTrue(call["body"]["disable_web_page_preview"])
            text = call["body"]["text"]
            self.assertIn("OTA &lt;金丝雀&gt; &amp; 测试", text)
            self.assertIn("v1.2.0", text)
            self.assertIn("Build 7", text)
            self.assertIn("2.50 MB", text)
            self.assertIn("修复 &lt;闪退&gt; &amp; 提速 30%", text)
            self.assertIn("https://openota.example.com", text)

    def test_telegram_falls_back_to_env_vars_when_file_missing(self) -> None:
        transport = FakeTransport([(200, '{"ok": true}')])
        env = {
            "OTA_TG_TOKEN_FILE": "/nonexistent/path/tg-token",
            "OTA_TG_CHAT_ID_FILE": "/nonexistent/path/tg-chat",
            "OTA_TG_TOKEN": "555555:AAFallbackToken_999",
            "OTA_TG_CHAT_ID": "111222333",
        }
        dispatcher = NotifyDispatcher.from_env(env=env, transport=transport)
        res = dispatcher.notify_release({"slug": "mygame", "version": "2.0.0", "build_number": 10})
        self.assertTrue(res["telegram"]["sent"])
        self.assertEqual(transport.calls[0]["body"]["chat_id"], "111222333")

    def test_secret_redaction_in_errors_and_logs(self) -> None:
        secret_tg_token = "777888999:AAUltraSecretBotToken_DO_NOT_LEAK"
        secret_bark_key = "BarkPrivateDeviceKeyXYZ123"
        secret_webhook_token = "WebhookSecretValue987654"
        bark_url = f"https://api.day.app/{secret_bark_key}"
        webhook_url = f"https://hooks.internal.test/ota?token={secret_webhook_token}"

        def failing_transport(
            url: str,
            method: str,
            headers: Dict[str, str],
            body: bytes,
            timeout: float,
        ) -> Tuple[int, str]:
            if "api.telegram.org" in url:
                raise urllib.error.HTTPError(
                    url=url,
                    code=401,
                    msg=f"Unauthorized for {url}",
                    hdrs={},
                    fp=io.BytesIO(f"bad token {secret_tg_token}".encode("utf-8")),
                )
            if "api.day.app" in url:
                raise urllib.error.URLError(f"connection refused to {bark_url}")
            raise RuntimeError(f"boom calling {webhook_url}")

        config = NotifyConfig(
            tg_token=secret_tg_token,
            tg_chat_id="12345",
            bark_url=bark_url,
            webhook_url=webhook_url,
            max_retries=1,
            retry_backoff_seconds=0.0,
        )
        dispatcher = NotifyDispatcher(
            config,
            transport=failing_transport,
            sleep_fn=lambda _: None,
        )

        with self.assertLogs("xiaobai_ota.notify", level=logging.WARNING) as log_cm:
            res = dispatcher.notify_release(
                {"slug": "canary", "version": "1.0.0", "build_number": 1}
            )

        self.assertFalse(res["telegram"]["sent"])
        self.assertEqual(res["telegram"]["attempts"], 1)  # 401 is not retried
        self.assertFalse(res["bark"]["sent"])
        self.assertEqual(res["bark"]["attempts"], 2)  # URLError retried
        self.assertFalse(res["webhook"]["sent"])

        combined_errors = " | ".join(str(res[k]["error"]) for k in ("telegram", "bark", "webhook"))
        combined_logs = "\n".join(log_cm.output)

        for secret in (secret_tg_token, secret_bark_key, secret_webhook_token):
            self.assertNotIn(secret, combined_errors)
            self.assertNotIn(secret, combined_logs)
            self.assertNotIn(secret, repr(dispatcher))

        self.assertIn("<REDACTED>", combined_errors)

    def test_retry_then_succeed_for_telegram_and_backoff_calls(self) -> None:
        sleeps: List[float] = []
        transport = FakeTransport(
            [
                urllib.error.URLError("temporary dns error"),
                (502, "Bad Gateway"),
                (200, '{"ok": true}'),
            ]
        )
        config = NotifyConfig(
            tg_token="111:AAValidToken",
            tg_chat_id="222",
            max_retries=2,
            retry_backoff_seconds=0.25,
        )
        dispatcher = NotifyDispatcher(config, transport=transport, sleep_fn=sleeps.append)
        res = dispatcher.notify_release({"slug": "canary", "version": "1.0.0", "build_number": 2})

        self.assertTrue(res["telegram"]["sent"])
        self.assertEqual(res["telegram"]["attempts"], 3)
        self.assertIsNone(res["telegram"]["error"])
        self.assertEqual(sleeps, [0.25, 0.5])

    def test_telegram_ok_false_429_retries_and_succeeds(self) -> None:
        transport = FakeTransport(
            [
                (200, '{"ok": false, "error_code": 429, "description": "Too Many Requests"}'),
                (200, '{"ok": true}'),
            ]
        )
        config = NotifyConfig(
            tg_token="111:AAValidToken",
            tg_chat_id="222",
            max_retries=2,
            retry_backoff_seconds=0.0,
        )
        dispatcher = NotifyDispatcher(config, transport=transport, sleep_fn=lambda _: None)
        res = dispatcher.notify_release({"slug": "canary", "version": "1.0.0", "build_number": 3})

        self.assertTrue(res["telegram"]["sent"])
        self.assertEqual(res["telegram"]["attempts"], 2)

    def test_bark_and_webhook_release_and_expiry_formatting(self) -> None:
        transport = FakeTransport(
            [
                (200, '{"code": 200, "message": "success"}'),
                (200, '{"received": true}'),
                (200, '{"code": 200}'),
                (200, '{"received": true}'),
            ]
        )
        env = {
            "OTA_TG_TOKEN_FILE": "",
            "OTA_TG_CHAT_ID_FILE": "",
            "OTA_BARK_URL": "https://api.day.app/TestDeviceKey",
            "OTA_WEBHOOK_URL": "https://webhook.local.test/ota",
        }
        dispatcher = NotifyDispatcher.from_env(env=env, transport=transport, sleep_fn=lambda _: None)

        rel_res = dispatcher.notify_release(
            {
                "slug": "mygame",
                "display_name": "示例游戏",
                "version": "1.5.0",
                "build_number": 12,
                "release_notes": "新增鱼塘小游戏",
                "portal_url": "https://openota.example.com",
                "client_token": "should-not-forward-to-webhook",
            }
        )
        self.assertTrue(rel_res["bark"]["sent"])
        self.assertTrue(rel_res["webhook"]["sent"])

        bark_call = transport.calls[0]
        self.assertEqual(bark_call["body"]["group"], "XiaobaiOTA")
        self.assertEqual(bark_call["body"]["url"], "https://openota.example.com")
        self.assertIn("示例游戏", bark_call["body"]["title"])
        self.assertIn("新增鱼塘小游戏", bark_call["body"]["body"])

        webhook_call = transport.calls[1]
        self.assertEqual(webhook_call["body"]["event"], "release")
        self.assertEqual(webhook_call["body"]["payload"]["slug"], "mygame")
        self.assertNotIn("client_token", webhook_call["body"]["payload"])

        exp_res = dispatcher.notify_expiry_alert(
            {
                "source": "mac-mini",
                "checked_at": "2026-12-02T08:00:00Z",
                "portal_url": "https://ota.example.com",
                "items": [
                    {
                        "kind": "certificate",
                        "name": "Apple Development: Your Name",
                        "days_remaining": 5,
                        "expires_at": "2026-12-07T00:00:00Z",
                    },
                    {
                        "kind": "profile",
                        "name": "MyGame Dev Profile",
                        "days_remaining": 0,
                        "expires_at": "2026-12-02T00:00:00Z",
                    },
                ],
            }
        )
        self.assertTrue(exp_res["bark"]["sent"])
        self.assertTrue(exp_res["webhook"]["sent"])

        bark_alert = transport.calls[2]["body"]
        self.assertEqual(bark_alert["group"], "XiaobaiOTA-Alert")
        self.assertEqual(bark_alert["level"], "timeSensitive")
        self.assertIn("Apple Development", bark_alert["body"])
        self.assertIn("已过期 0 天", bark_alert["body"])

        webhook_alert = transport.calls[3]["body"]
        self.assertEqual(webhook_alert["event"], "expiry_alert")
        self.assertEqual(webhook_alert["severity"], "critical")

    def test_single_item_expiry_alert_to_telegram(self) -> None:
        transport = FakeTransport([(200, '{"ok": true}')])
        config = NotifyConfig(tg_token="999:AAToken", tg_chat_id="888")
        dispatcher = NotifyDispatcher(config, transport=transport)
        res = dispatcher.notify_expiry_alert(
            {
                "kind": "tls",
                "name": "*.example.com",
                "days_remaining": 14,
                "expires_at": "2026-12-16T00:00:00Z",
            }
        )
        self.assertTrue(res["telegram"]["sent"])
        msg = transport.calls[0]["body"]["text"]
        self.assertIn("⚠️", msg)
        self.assertIn("*.example.com", msg)
        self.assertIn("剩余 14 天", msg)

    def test_one_channel_failure_does_not_block_other_channels(self) -> None:
        def selective_transport(
            url: str,
            method: str,
            headers: Dict[str, str],
            body: bytes,
            timeout: float,
        ) -> Tuple[int, str]:
            if "api.telegram.org" in url:
                raise TimeoutError("timed out")
            return 200, '{"ok": true}'

        config = NotifyConfig(
            tg_token="123:AAToken",
            tg_chat_id="456",
            bark_url="https://api.day.app/TestKey",
            webhook_url="https://webhook.test/hook",
            max_retries=1,
            retry_backoff_seconds=0.0,
        )
        dispatcher = NotifyDispatcher(config, transport=selective_transport, sleep_fn=lambda _: None)

        with self.assertLogs("xiaobai_ota.notify", level=logging.WARNING):
            res = dispatcher.notify_release({"slug": "canary", "version": "1.0.0", "build_number": 1})

        self.assertFalse(res["telegram"]["sent"])
        self.assertTrue(res["bark"]["sent"])
        self.assertTrue(res["webhook"]["sent"])

    def test_default_urllib_transport_integration(self) -> None:
        class DummyResponse:
            status = 200

            def read(self, _n: int = -1) -> bytes:
                return b'{"ok": true}'

            def __enter__(self) -> "DummyResponse":
                return self

            def __exit__(self, *_args: Any) -> None:
                return None

        captured: List[Any] = []

        def fake_urlopen(req: Any, timeout: float = 0.0) -> DummyResponse:
            captured.append((req, timeout))
            return DummyResponse()

        config = NotifyConfig(tg_token="123:AATest", tg_chat_id="777", timeout_seconds=5.0)
        dispatcher = NotifyDispatcher(config)

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            res = dispatcher.notify_release({"slug": "canary", "version": "1.0.0", "build_number": 1})

        self.assertTrue(res["telegram"]["sent"])
        self.assertEqual(len(captured), 1)
        req, timeout = captured[0]
        self.assertEqual(timeout, 5.0)
        self.assertEqual(req.get_method(), "POST")
        self.assertEqual(req.get_header("Content-type"), "application/json; charset=utf-8")

    def test_invalid_payload_never_raises(self) -> None:
        dispatcher = NotifyDispatcher(NotifyConfig())
        res = dispatcher.notify_release(None)  # type: ignore[arg-type]
        self.assertIn("telegram", res)
        self.assertFalse(res["telegram"]["sent"])
        res2 = dispatcher.notify_expiry_alert("not-a-dict")  # type: ignore[arg-type]
        self.assertIn("telegram", res2)
        self.assertFalse(res2["telegram"]["sent"])

    def test_webhook_handles_datetime_values_gracefully(self) -> None:
        import datetime

        transport = FakeTransport([(200, '{"ok": true}')])
        config = NotifyConfig(webhook_url="https://webhook.test/events")
        dispatcher = NotifyDispatcher(config, transport=transport)
        res = dispatcher.notify_release(
            {
                "slug": "canary",
                "version": "1.0.0",
                "build_number": 4,
                "published_at": datetime.datetime(2026, 12, 2, 7, 0, 0),
            }
        )
        self.assertTrue(res["webhook"]["sent"])
        self.assertIn("2026-12-02", transport.calls[0]["body"]["payload"]["published_at"])

    def test_module_a_health_report_expiry_alert_shape(self) -> None:
        transport = FakeTransport([(200, '{"ok": true}')])
        config = NotifyConfig(tg_token="333:AAToken", tg_chat_id="444")
        dispatcher = NotifyDispatcher(config, transport=transport)
        res = dispatcher.notify_expiry_alert(
            {
                "reporter": "mac-watchdog",
                "status": "critical",
                "message": "描述文件将在 5 天内过期",
                "details": {
                    "certificate": {
                        "name": "Apple Development: Your Name",
                        "days_remaining": 120,
                        "expires_at": "2027-06-30T00:00:00Z",
                    },
                    "profile": {
                        "name": "Canary Profile",
                        "days_remaining": 5,
                        "expires_at": "2026-12-07T00:00:00Z",
                    },
                },
                "reported_at": "2026-12-02T07:00:00Z",
            }
        )
        self.assertTrue(res["telegram"]["sent"])
        msg = transport.calls[0]["body"]["text"]
        self.assertIn("🔴", msg)
        self.assertIn("描述文件将在 5 天内过期", msg)
        self.assertIn("Canary Profile", msg)
        self.assertIn("剩余 5 天", msg)
        self.assertIn("mac-watchdog", msg)

    def test_notify_001_trailing_slash_bark_and_webhook_path_segment_redaction(self) -> None:
        """Regression test for NOTIFY-001: trailing-slash Bark URL and echoed path/query secrets."""
        bark_key = "BarkTrailingSlashSecretKey_998877"
        webhook_seg = "SuperSecretWebhookSegment_XYZ789"
        webhook_query_val = "CustomAuthQueryVal_554433"
        bark_url = f"https://api.day.app/{bark_key}/"
        webhook_url = (
            f"https://hooks.internal.test/services/T111111/B222222/{webhook_seg}/"
            f"?custom_auth={webhook_query_val}"
        )

        def echoing_transport(
            url: str,
            method: str,
            headers: Dict[str, str],
            body: bytes,
            timeout: float,
        ) -> Tuple[int, str]:
            if "api.day.app" in url:
                # Echo BOTH trailing-slash-stripped URL AND raw device key
                raise urllib.error.HTTPError(
                    url=f"https://api.day.app/{bark_key}",
                    code=400,
                    msg=f"Bad Request at https://api.day.app/{bark_key}",
                    hdrs={},
                    fp=io.BytesIO(
                        f'{{"code":400,"message":"device key {bark_key} not found"}}'.encode("utf-8")
                    ),
                )
            # Echo secret path segment, full path, and custom query param value
            return (
                403,
                f"rejected path services/T111111/B222222/{webhook_seg} "
                f"segment={webhook_seg} auth={webhook_query_val}",
            )

        config = NotifyConfig(
            bark_url=bark_url,
            webhook_url=webhook_url,
            max_retries=0,
            retry_backoff_seconds=0.0,
        )
        dispatcher = NotifyDispatcher(config, transport=echoing_transport, sleep_fn=lambda _: None)

        with self.assertLogs("xiaobai_ota.notify", level=logging.WARNING) as log_cm:
            res = dispatcher.notify_release(
                {"slug": "canary", "version": "1.0.0", "build_number": 9}
            )

        self.assertFalse(res["bark"]["sent"])
        self.assertFalse(res["webhook"]["sent"])

        serialized_result = json.dumps(res, ensure_ascii=False)
        combined_logs = "\n".join(log_cm.output)
        reprs = f"{repr(dispatcher)} | {repr(dispatcher.config)}"

        for secret in (bark_key, webhook_seg, webhook_query_val):
            self.assertNotIn(secret, serialized_result)
            self.assertNotIn(secret, combined_logs)
            self.assertNotIn(secret, reprs)

        self.assertIn("<REDACTED>", str(res["bark"]["error"]))
        self.assertIn("<REDACTED>", str(res["webhook"]["error"]))

    def test_notify_002_non_finite_floats_and_broken_str_never_raise(self) -> None:
        """Regression test for NOTIFY-002: inf/-inf/nan and crashing __str__ must never raise."""
        from collections.abc import Mapping as AbcMapping

        class BrokenStr:
            def __str__(self) -> str:
                raise RuntimeError("boom in __str__")

            def __repr__(self) -> str:
                raise RuntimeError("boom in __repr__")

        class BrokenMapping(AbcMapping):
            def __getitem__(self, key: str) -> Any:
                raise RuntimeError("boom in mapping __getitem__")

            def __iter__(self):
                raise RuntimeError("boom in mapping __iter__")

            def __len__(self) -> int:
                return 1

        raw_bodies: List[bytes] = []

        def capturing_transport(
            url: str,
            method: str,
            headers: Dict[str, str],
            body: bytes,
            timeout: float,
        ) -> Tuple[int, str]:
            raw_bodies.append(body)
            return 200, '{"ok": true}'

        secret_tg = "888777:AASecretForFuzzTest"
        config = NotifyConfig(
            tg_token=secret_tg,
            tg_chat_id="12345",
            bark_url="https://api.day.app/BarkFuzzKey999/",
            webhook_url="https://hooks.test/services/WebhookFuzzSeg999",
            max_retries=0,
        )
        dispatcher = NotifyDispatcher(config, transport=capturing_transport, sleep_fn=lambda _: None)

        # 1. Release with inf, -inf, nan, and broken __str__ object
        rel_res = dispatcher.notify_release(
            {
                "slug": "canary",
                "display_name": BrokenStr(),
                "version": "1.0.0",
                "build_number": float("inf"),
                "ipa_size_bytes": float("inf"),
                "release_notes": BrokenStr(),
                "extra_nan": float("nan"),
                "extra_neg_inf": float("-inf"),
                "broken_nested": {"x": BrokenStr()},
            }
        )
        self.assertTrue(rel_res["telegram"]["sent"])
        self.assertTrue(rel_res["bark"]["sent"])
        self.assertTrue(rel_res["webhook"]["sent"])

        # Ensure strict RFC 8259 JSON was emitted (no NaN/Infinity literals)
        for body_bytes in raw_bodies:
            text = body_bytes.decode("utf-8")
            self.assertNotIn("Infinity", text)
            self.assertNotIn("NaN", text)
            json.loads(text)

        # 2. Expiry alert with inf, -inf, nan, and broken __str__ object
        exp_res = dispatcher.notify_expiry_alert(
            {
                "title": BrokenStr(),
                "summary": BrokenStr(),
                "items": [
                    {
                        "kind": "certificate",
                        "name": BrokenStr(),
                        "days_remaining": float("inf"),
                        "expires_at": BrokenStr(),
                    },
                    {
                        "kind": "profile",
                        "name": "NegInfProfile",
                        "days_remaining": float("-inf"),
                    },
                    {
                        "kind": "tls",
                        "name": "NaNTls",
                        "days_remaining": float("nan"),
                    },
                ],
            }
        )
        self.assertTrue(exp_res["telegram"]["sent"])
        self.assertTrue(exp_res["bark"]["sent"])
        self.assertTrue(exp_res["webhook"]["sent"])

        # 3. Hostile Mapping raising inside dict(payload) triggers top-level fail-safe
        with self.assertLogs("xiaobai_ota.notify", level=logging.WARNING) as log_cm:
            bad_rel = dispatcher.notify_release(BrokenMapping())  # type: ignore[arg-type]
            bad_exp = dispatcher.notify_expiry_alert(BrokenMapping())  # type: ignore[arg-type]

        for res_dict in (bad_rel, bad_exp):
            for ch in ("telegram", "bark", "webhook"):
                self.assertFalse(res_dict[ch]["sent"])
                self.assertIn("RuntimeError", str(res_dict[ch]["error"]))
                self.assertNotIn(secret_tg, str(res_dict[ch]["error"]))
        self.assertNotIn(secret_tg, "\n".join(log_cm.output))

        # 4. Non-finite timeout env var falls back cleanly
        env_dispatcher = NotifyDispatcher.from_env(
            env={"OTA_TG_TOKEN_FILE": "", "OTA_TG_CHAT_ID_FILE": "", "OTA_NOTIFY_TIMEOUT": "inf"}
        )
        self.assertEqual(env_dispatcher.config.timeout_seconds, 8.0)


if __name__ == "__main__":
    unittest.main()
