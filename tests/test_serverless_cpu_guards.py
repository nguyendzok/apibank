import os
import sys
import types
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import mbbank
import web_test.server as server
from mbbank.errors import MBBankAPIError, MBBankError
from mbbank.sync import mbbank as sync_module


class CaptchaModelTests(unittest.TestCase):
    def test_default_ocr_is_shared_and_model_load_is_lazy(self):
        first = mbbank.MBBank(username="user", password="test-password")  # noqa: S106
        second = mbbank.MBBank(username="user2", password="other-test-password")  # noqa: S106

        self.assertIs(first.ocr_class, second.ocr_class)
        self.assertIsNone(first.ocr_class._model)

    def test_model_loads_once_when_first_needed(self):
        from mbbank.capcha_ocr import CapchaOCR

        loads = []

        class FakeModel:
            def __init__(self, model_path):
                loads.append(model_path)

        fake_module = types.ModuleType("mb_capcha_ocr")
        fake_module.OcrModel = FakeModel
        ocr = CapchaOCR("model.onnx")
        with patch.dict(sys.modules, {"mb_capcha_ocr": fake_module}):
            first_model = ocr.model
            second_model = ocr.model

        self.assertIs(first_model, second_model)
        self.assertEqual(loads, ["model.onnx"])


class VercelClientCacheTests(unittest.TestCase):
    def setUp(self):
        server.REAL_CLIENT_CACHE.clear()

    def tearDown(self):
        server.REAL_CLIENT_CACHE.clear()

    def test_warm_requests_reuse_client_and_cap_captcha_retries(self):
        class FakeClient:
            def __init__(self, *, username, password, retry_times, timeout):
                self.username = username
                self.retry_times = retry_times
                self.timeout = timeout

        body = {"username": "user", "password": "pass", "retry_times": 30}
        with patch.dict(os.environ, {"VERCEL": "1"}), patch.object(server.mbbank, "MBBank", FakeClient):
            first = server.make_client(body)
            second = server.make_client(body)

        self.assertIs(first, second)
        self.assertEqual(first.retry_times, 3)
        self.assertEqual(len(server.REAL_CLIENT_CACHE), 1)

    def test_transaction_history_cache_hit_skips_bank_call(self):
        token = "valid-public-token"  # noqa: S105
        handler = object.__new__(server.ApiHandler)
        handler.headers = {}
        handler.send_json = Mock()
        parsed = SimpleNamespace(path="/api/transaction-history", query=f"token={token}")
        body = {"token": token}
        cached = {"transactionInfos": [{"reference": "cached"}]}

        with (
            patch.object(server, "apply_token_session", return_value=({"mode": "real", "limit": 20}, {"bank": "MB"})),
            patch.object(server, "configured_history_cache_seconds", return_value=15),
            patch.object(server, "read_history_cache", return_value=cached),
            patch.object(server, "real_action", side_effect=AssertionError("cache hit should not call MB")),
        ):
            handler.handle_read_action(parsed, body)

        handler.send_json.assert_called_once()
        self.assertEqual(handler.send_json.call_args.kwargs["extra_headers"]["X-MBBank-Cache"], "HIT")


class RequestRetryGuardTests(unittest.TestCase):
    @staticmethod
    def response(payload):
        class Response:
            def __init__(self):
                self.status_code = 200
                self.headers = {"Content-Type": "application/json"}
                self.text = ""

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def json(self):
                return payload

        return Response()

    def test_session_expiry_cannot_loop_auth_forever(self):
        client = mbbank.MBBank(username="user", password="test-password")  # noqa: S106
        client.sessionId = "session"
        auth_calls = []

        def reauthenticate():
            auth_calls.append(True)
            client.sessionId = f"session-{len(auth_calls)}"

        client._authenticate = reauthenticate
        payload = {"result": {"responseCode": "GW200", "message": "expired"}}
        with (
            patch.object(sync_module.requests, "post", side_effect=lambda *args, **kwargs: self.response(payload)) as post,
            self.assertRaises(MBBankAPIError),
        ):
            client._req("https://example.test/api")

        self.assertEqual(post.call_count, 2)
        self.assertEqual(len(auth_calls), 1)

    def test_repeated_empty_balance_response_stops(self):
        client = mbbank.MBBank(username="user", password="test-password")  # noqa: S106
        client.sessionId = "session"
        client._userinfo = {}
        payload = {"result": None}
        with (
            patch.object(sync_module.requests, "post", side_effect=lambda *args, **kwargs: self.response(payload)) as post,
            self.assertRaises(MBBankError),
        ):
            client._req("https://example.test/api")

        self.assertEqual(post.call_count, 2)


if __name__ == "__main__":
    unittest.main()
