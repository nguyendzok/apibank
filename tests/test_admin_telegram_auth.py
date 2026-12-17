import hashlib
import hmac
import json
import os
import time
import unittest
from http import HTTPStatus
from types import SimpleNamespace
from unittest.mock import Mock, patch

import web_test.server as server


def sign_telegram_payload(payload: dict, bot_token: str) -> dict:
    signed = dict(payload)
    check_keys = ("auth_date", "first_name", "id", "last_name", "photo_url", "username")
    data_check_string = "\n".join(
        f"{k}={signed[k]}" for k in sorted(check_keys) if signed.get(k) not in {"", None}
    )
    secret_key = hashlib.sha256(bot_token.encode("utf-8")).digest()
    signed["hash"] = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    return signed


class AdminTelegramAuthTests(unittest.TestCase):
    BOT_TOKEN = "999999999:TEST_BOT_TOKEN_FOR_UNIT_TESTS"  # noqa: S105
    TOKEN_SECRET = "unit-test-super-long-secret-key-0123456789"  # noqa: S105

    def _base_env(self):
        return {
            "TELEGRAM_BOT_TOKEN": self.BOT_TOKEN,
            "MBBANK_TOKEN_SECRET": self.TOKEN_SECRET,
            "MONGO_URI": "",
        }

    def test_admin_telegram_api_login_succeeds_and_verifies_session(self):
        payload = sign_telegram_payload(
            {
                "id": 6367528163,
                "first_name": "Admin",
                "username": "admin_mb",
                "auth_date": int(time.time()),
            },
            self.BOT_TOKEN,
        )
        with (
            patch.dict(os.environ, self._base_env(), clear=False),
            patch.object(server.requests, "post") as mock_post,
        ):
            session = server.create_verified_telegram_session(payload)
            self.assertTrue(session["token"].startswith(server.STATELESS_ADMIN_SESSION_PREFIX))
            self.assertEqual(session["user"]["telegramId"], "6367528163")
            self.assertTrue(session["user"]["verified"])
            self.assertTrue(session["user"]["isAdmin"])
            mock_post.assert_called_once()

            parsed = SimpleNamespace(path="/api/auth/me", query="")
            user = server.require_admin_telegram_user(
                parsed, {}, {"Authorization": f"Bearer {session['token']}"}
            )
            self.assertEqual(user["telegramId"], "6367528163")
            self.assertTrue(user["verified"])

    def test_non_admin_telegram_user_is_forbidden_even_with_valid_signature(self):
        payload = sign_telegram_payload(
            {
                "id": 123456789,
                "first_name": "Stranger",
                "username": "stranger",
                "auth_date": int(time.time()),
            },
            self.BOT_TOKEN,
        )
        with patch.dict(os.environ, self._base_env(), clear=False):
            with self.assertRaises(server.ForbiddenError) as ctx:
                server.create_verified_telegram_session(payload)
            status, err = server.classify_error(ctx.exception)
            self.assertEqual(status, HTTPStatus.FORBIDDEN)
            self.assertEqual(err["type"], "Forbidden")

    def test_manual_local_or_forged_login_is_rejected(self):
        now_ts = int(time.time())
        bad_payloads = [
            {"id": "6367528163", "local_login": True, "auth_date": now_ts},
            {"id": "6367528163", "login_method": "manual", "auth_date": now_ts},
            {"id": "6367528163", "auth_date": now_ts, "hash": "0" * 64},
            {"id": "6367528163", "auth_date": now_ts},
            sign_telegram_payload({"id": "6367528163", "auth_date": now_ts - 90000}, self.BOT_TOKEN),
        ]
        with patch.dict(os.environ, self._base_env(), clear=False):
            for payload in bad_payloads:
                with self.assertRaises(PermissionError):
                    server.create_verified_telegram_session(payload)

    def test_missing_bot_token_rejects_login(self):
        payload = {"id": "6367528163", "auth_date": int(time.time()), "hash": "abc"}
        with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "", "BOT_TOKEN": "", "WEBCHECK_BOT_TOKEN": ""}, clear=False):
            with self.assertRaises(PermissionError):
                server.create_verified_telegram_session(payload)

    def test_unauthenticated_and_mock_requests_are_blocked(self):
        handler = object.__new__(server.ApiHandler)
        handler.headers = {}
        handler.send_json = Mock()

        parsed_accounts = SimpleNamespace(path="/api/accounts", query="")
        with patch.dict(os.environ, self._base_env(), clear=False):
            with self.assertRaises(PermissionError):
                handler.handle_read_action(parsed_accounts, {"mode": "real", "username": "u", "password": "p"})

            # Even with Admin Telegram session, free/mock mode is forbidden
            admin_token = server.encode_admin_telegram_session_token({"telegramId": "6367528163"})
            handler.headers = {"Authorization": f"Bearer {admin_token}"}
            with self.assertRaises(server.ForbiddenError):
                handler.handle_read_action(parsed_accounts, {"mode": "mock"})

    def test_create_session_rejects_non_admin_and_mock_mode(self):
        with patch.dict(os.environ, self._base_env(), clear=False):
            with self.assertRaises(server.ForbiddenError):
                server.create_session_token({"mode": "real", "username": "u", "password": "p"}, telegram_user=None)
            with self.assertRaises(server.ForbiddenError):
                server.create_session_token(
                    {"mode": "real", "username": "u", "password": "p"},
                    telegram_user={"telegramId": "111111", "verified": True},
                )
            with self.assertRaises(server.ForbiddenError):
                server.create_session_token(
                    {"mode": "mock", "username": "u", "password": "p"},
                    telegram_user={"telegramId": "6367528163", "verified": True},
                )

    def test_decode_session_token_requires_admin_ownership(self):
        with patch.dict(os.environ, self._base_env(), clear=False):
            raw_legacy = json.dumps(
                {
                    "v": server.TOKEN_VERSION,
                    "mode": "real",
                    "bank": "MB",
                    "username": "user",
                    "password": "pw",
                    "expires_at": time.time() + 3600,
                }
            ).encode("utf-8")
            legacy_token = server.token_cipher().encrypt(raw_legacy).decode("ascii")
            with self.assertRaises(server.ForbiddenError):
                server.decode_session_token(legacy_token)

            raw_admin = json.dumps(
                {
                    "v": server.TOKEN_VERSION,
                    "owner_telegram_id": "6367528163",
                    "mode": "real",
                    "bank": "MB",
                    "username": "user",
                    "password": "pw",
                    "expires_at": time.time() + 3600,
                }
            ).encode("utf-8")
            admin_mb_token = server.token_cipher().encrypt(raw_admin).decode("ascii")
            decoded = server.decode_session_token(admin_mb_token)
            self.assertEqual(decoded["owner_telegram_id"], "6367528163")


if __name__ == "__main__":
    unittest.main()
