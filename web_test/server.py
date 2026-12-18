#!/usr/bin/env python3
from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import hmac
import io
import json
import mimetypes
import os
import queue
import re
import secrets
import sys
import threading
import time
import traceback
import uuid
from collections import OrderedDict
from decimal import Decimal, InvalidOperation
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import requests
from cryptography.fernet import Fernet, InvalidToken
from pymongo import ASCENDING, DESCENDING, MongoClient
from pymongo.errors import PyMongoError

try:
    from curl_cffi import requests as cffi_requests
    _CFFI_TIMEOUT_EXC: tuple[type[BaseException], ...] = (
        cffi_requests.exceptions.Timeout,
        cffi_requests.exceptions.ReadTimeout,
        cffi_requests.exceptions.ConnectTimeout,
    )
    _CFFI_REQUEST_EXC: tuple[type[BaseException], ...] = (cffi_requests.exceptions.RequestException,)
except Exception:
    cffi_requests = None
    _CFFI_TIMEOUT_EXC = ()
    _CFFI_REQUEST_EXC = ()

try:
    from vercel.blob import sync as vercel_blob_sync
    from vercel.blob.errors import BlobNotFoundError
except Exception:
    vercel_blob_sync = None
    BlobNotFoundError = Exception

ROOT_DIR = Path(__file__).resolve().parents[1]
WEB_DIR = Path(__file__).resolve().parent

if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


def load_env_file() -> None:
    env_path = ROOT_DIR / ".env"
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


load_env_file()

import qrcode

import mbbank
from mbbank.errors import (
    BankNotFoundError,
    CapchaError,
    CryptoVerifyError,
    MBBankAPIError,
    MBBankError,
)
from mbbank.modals import AuthListItem

TRANSFER_SESSIONS: dict[str, dict[str, Any]] = {}
TRANSFER_SESSION_TTL_SECONDS = 15 * 60
WEBHOOK_POLLERS: dict[str, "TransactionPoller"] = {}
WEBHOOK_POLLERS_LOCK = threading.Lock()
MONGO_CLIENT: MongoClient | None = None
MONGO_INDEXES_READY = False
MONGO_LOCK = threading.RLock()
TELEGRAM_BOT_IDENTITY_CACHE: dict[str, Any] = {"token": "", "username": "", "error": "", "checked_at": 0.0}
REAL_CLIENT_CACHE: OrderedDict[str, dict[str, Any]] = OrderedDict()
REAL_CLIENT_CACHE_LOCK = threading.RLock()
REAL_CLIENT_CACHE_TTL_SECONDS = 15 * 60
REAL_CLIENT_CACHE_MAX_ENTRIES = 16

API_ROUTE_ACTIONS = {
    "/api/accounts": "accounts",
    "/api/balance": "balance",
    "/api/userinfo": "userinfo",
    "/api/transaction-history": "transaction_history",
    "/api/cards": "card_list",
    "/api/savings": "saving_list",
    "/api/loans": "loan_list",
    "/api/banks": "bank_list",
    "/api/beneficiaries": "saved_beneficiary",
    "/api/account-name": "account_name",
}

READ_ONLY_ENDPOINTS = {
    "accounts": "/api/accounts",
    "balance": "/api/balance",
    "userinfo": "/api/userinfo",
    "transaction_history": "/api/transaction-history",
    "transaction_history_direct": "/historyapimbb/<token>",
    "card_list": "/api/cards",
    "saving_list": "/api/savings",
    "loan_list": "/api/loans",
    "bank_list": "/api/banks",
    "saved_beneficiary": "/api/beneficiaries",
    "account_name": "/api/account-name",
}

MBBANK_TRANSACTION_HISTORY_URL = (
    "https://online.mbbank.com.vn/api/retail-transactionms/transactionms/get-account-transaction-history"
)

SUPPORTED_BANKS = {
    "MB": {
        "code": "MB",
        "name": "MBBank",
        "display_name": "Ngân hàng Quân đội (MB)",
        "note": "Repo này chỉ hỗ trợ API MBBank.",
    }
}

TOKEN_VERSION = 1
DEFAULT_TOKEN_TTL_DAYS = 30
DEFAULT_HISTORY_CACHE_SECONDS = 15
TOKEN_LOG_RE = re.compile(r"([?&]token=)[^&\s]+")
TELEGRAM_AUTH_MAX_AGE_SECONDS = 24 * 60 * 60
TELEGRAM_SESSION_TTL_SECONDS = 7 * 24 * 60 * 60
TELEGRAM_LOGIN_CODE_TTL_SECONDS = 5 * 60
PUBLIC_TOKEN_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
PUBLIC_TOKEN_LENGTH = 28
ADMIN_TELEGRAM_ID = "6367528163"
STATELESS_ADMIN_SESSION_PREFIX = "tgadm."


class ForbiddenError(PermissionError):
    """Raised when a caller is authenticated or identified but lacks admin permission."""


def is_admin_telegram_id(telegram_id: Any) -> bool:
    return str(telegram_id or "").strip() == ADMIN_TELEGRAM_ID


def now_iso() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def mock_ref(prefix: str = "MOCK") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12].upper()}"


def qr_data_url(content: str) -> str:
    image = qrcode.make(content)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    return f"data:image/png;base64,{encoded}"


def to_jsonable(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if value.__class__.__name__ == "ObjectId":
        return str(value)
    if isinstance(value, dict):
        return {key: to_jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_jsonable(item) for item in value]
    if isinstance(value, (dt.date, dt.datetime)):
        return value.isoformat()
    return value


def response_payload(
    *,
    ok: bool,
    action: str,
    mode: str,
    data: Any = None,
    error: dict[str, Any] | None = None,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "ok": ok,
        "mode": mode,
        "action": action,
        "timestamp": now_iso(),
    }
    if data is not None:
        payload["data"] = to_jsonable(data)
    if error is not None:
        payload["error"] = error
    if meta is not None:
        payload["meta"] = meta
    return payload


def configured_api_key() -> str:
    return os.environ.get("MBBANK_WEB_API_KEY", "").strip()


def configured_token_secret() -> str:
    secret = os.environ.get("MBBANK_TOKEN_SECRET", "").strip()
    if secret:
        return secret
    if os.environ.get("VERCEL"):
        raise ValueError("Thieu env MBBANK_TOKEN_SECRET tren Vercel. Hay tao secret dai va dat trong Project Settings.")
    return "local-dev-token-secret-change-me"


def token_cipher() -> Fernet:
    digest = hashlib.sha256(configured_token_secret().encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def secret_is_configured() -> bool:
    return bool(os.environ.get("MBBANK_TOKEN_SECRET", "").strip())


def configured_mongo_uri() -> str:
    return os.environ.get("MONGO_URI", "").strip()


def configured_mongo_db_name() -> str:
    env_name = os.environ.get("MONGO_DB_NAME", "").strip()
    if env_name:
        return env_name
    uri = configured_mongo_uri()
    try:
        path = urlparse(uri).path.strip("/")
        if path:
            return path.split("?")[0]
    except Exception:
        pass
    return "mbbank_gateway"


def configured_history_cache_seconds() -> int:
    raw = os.environ.get("MBBANK_HISTORY_CACHE_SECONDS", "").strip()
    if not raw:
        return DEFAULT_HISTORY_CACHE_SECONDS
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_HISTORY_CACHE_SECONDS
    return max(0, min(300, value))


def configured_mbbank_proxy(body: dict[str, Any] | None = None) -> str:
    if isinstance(body, dict):
        from_body = str(body.get("proxy") or "").strip()
        if from_body:
            return from_body
    return (
        os.environ.get("MBBANK_PROXY", "")
        or os.environ.get("MBBANK_HTTPS_PROXY", "")
    ).strip()


def probe_mbbank_connectivity(proxy: str = "", timeout: float = 10.0) -> dict[str, Any]:
    target_proxy = proxy or configured_mbbank_proxy()
    proxies = {"http": target_proxy, "https": target_proxy} if target_proxy else None
    rid = f"probe-{int(time.time())}"
    headers = {
        k: v
        for k, v in mbbank.MBBank.HEADERS_DEFAULT.items()
        if str(k).lower() not in {"user-agent", "sec-ch-ua", "sec-ch-ua-mobile", "sec-ch-ua-platform"}
    }
    headers["X-Request-Id"] = rid
    headers["Deviceid"] = f"abi2jojr-mbib-0000-0000-{int(time.time())}"
    headers["Refno"] = rid
    payload = {"sessionId": "", "refNo": rid, "deviceIdCommon": headers["Deviceid"]}
    http_client = "curl_cffi:chrome" if cffi_requests is not None else "requests"
    started = time.monotonic()
    try:
        if cffi_requests is not None:
            resp = cffi_requests.post(
                "https://online.mbbank.com.vn/api/retail-internetbankingms/getCaptchaImage",
                impersonate="chrome",
                headers=headers,
                json=payload,
                proxies=proxies,
                timeout=timeout,
            )
        else:
            resp = requests.post(
                "https://online.mbbank.com.vn/api/retail-internetbankingms/getCaptchaImage",
                headers=mbbank.MBBank.HEADERS_DEFAULT,
                json=payload,
                proxies=proxies,
                timeout=(min(5.0, timeout), timeout),
            )
        elapsed_ms = round((time.monotonic() - started) * 1000)
        has_captcha = False
        try:
            body_json = resp.json()
            has_captcha = bool(body_json.get("imageString"))
        except Exception:
            pass
        return {
            "reachable": resp.status_code == 200 and has_captcha,
            "http_status": resp.status_code,
            "has_captcha": has_captcha,
            "http_client": http_client,
            "http_version": getattr(resp, "http_version", None),
            "elapsed_ms": elapsed_ms,
            "vercel_region": os.environ.get("VERCEL_REGION") or "local",
            "proxy_configured": bool(target_proxy),
        }
    except Exception as exc:
        elapsed_ms = round((time.monotonic() - started) * 1000)
        return {
            "reachable": False,
            "http_status": None,
            "has_captcha": False,
            "http_client": http_client,
            "elapsed_ms": elapsed_ms,
            "vercel_region": os.environ.get("VERCEL_REGION") or "local",
            "proxy_configured": bool(target_proxy),
            "error_type": type(exc).__name__,
            "error_message": str(exc),
        }


def mongo_enabled() -> bool:
    return bool(configured_mongo_uri())


def configured_blob_token() -> str:
    return os.environ.get("BLOB_READ_WRITE_TOKEN", "").strip()


def blob_storage_enabled() -> bool:
    return bool(not mongo_enabled() and vercel_blob_sync is not None and configured_blob_token())


def session_storage_enabled() -> bool:
    return mongo_enabled() or blob_storage_enabled()


def session_storage_backend() -> str:
    if mongo_enabled():
        return "mongodb"
    if blob_storage_enabled():
        return "vercel_blob"
    return "stateless"


def _blob_token_path(token_hash: str) -> str:
    return f"mbbank/tokens/{token_hash}.json"


def _blob_sessions_catalog_path() -> str:
    return f"mbbank/sessions/admin_{ADMIN_TELEGRAM_ID}.json"


def _blob_cache_path(cache_key: str) -> str:
    return f"mbbank/cache/{cache_key}.json"


def _blob_read_json(pathname: str) -> Any | None:
    if not blob_storage_enabled():
        return None
    try:
        res = vercel_blob_sync.get_blob(pathname, access="private")
        return json.loads(res.body.decode("utf-8"))
    except BlobNotFoundError:
        return None
    except Exception:
        return None


def _blob_write_json(pathname: str, payload: Any) -> None:
    raw = json.dumps(to_jsonable(payload), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    vercel_blob_sync.put_blob(
        pathname,
        raw,
        access="private",
        content_type="application/json",
        add_random_suffix=False,
        allow_overwrite=True,
    )


def _blob_delete(pathname: str) -> None:
    if not blob_storage_enabled():
        return
    try:
        vercel_blob_sync.delete_blob(pathname)
    except Exception:
        pass


def _blob_doc_is_active(doc: dict[str, Any], now_ts: float | None = None) -> bool:
    if not isinstance(doc, dict):
        return False
    if str(doc.get("telegramId") or "") != ADMIN_TELEGRAM_ID:
        return False
    if doc.get("revokedAt"):
        return False
    now_val = time.time() if now_ts is None else now_ts
    exp = float(doc.get("expiresAtEpoch") or 0)
    return exp > now_val


def get_mongo_client() -> MongoClient:
    global MONGO_CLIENT
    uri = configured_mongo_uri()
    if not uri:
        raise ValueError("Thieu MONGO_URI. Hay dat MONGO_URI trong .env hoac Vercel Environment Variables.")
    with MONGO_LOCK:
        if MONGO_CLIENT is None:
            MONGO_CLIENT = MongoClient(uri, serverSelectionTimeoutMS=8000, connectTimeoutMS=8000)
        return MONGO_CLIENT


def get_mongo_db() -> Any:
    return get_mongo_client()[configured_mongo_db_name()]


def ensure_mongo_indexes() -> None:
    global MONGO_INDEXES_READY
    if MONGO_INDEXES_READY:
        return
    with MONGO_LOCK:
        if MONGO_INDEXES_READY:
            return
        db = get_mongo_db()
        db.telegram_users.create_index([("telegramId", ASCENDING)], unique=True)
        db.telegram_users.create_index([("sessionTokenHash", ASCENDING)])
        db.mbbank_sessions.create_index([("telegramId", ASCENDING), ("createdAt", DESCENDING)])
        db.mbbank_sessions.create_index([("tokenHash", ASCENDING)], unique=True)
        db.mbbank_sessions.create_index([("publicTokenHash", ASCENDING)], unique=True, sparse=True)
        db.mbbank_sessions.create_index([("expiresAt", ASCENDING)])
        db.telegram_login_codes.create_index([("code", ASCENDING)], unique=True)
        db.telegram_login_codes.create_index([("status", ASCENDING)])
        db.telegram_login_codes.create_index([("expiresAt", ASCENDING)])
        db.bot_state.create_index([("key", ASCENDING)], unique=True)
        db.mbbank_history_cache.create_index([("cacheKey", ASCENDING)], unique=True)
        db.mbbank_history_cache.create_index([("expiresAt", ASCENDING)], expireAfterSeconds=0)
        MONGO_INDEXES_READY = True


def hash_text(value: str) -> str:
    return hashlib.sha256(str(value or "").encode("utf-8")).hexdigest()


def new_session_token() -> str:
    return secrets.token_urlsafe(32)


def new_public_token() -> str:
    return "".join(secrets.choice(PUBLIC_TOKEN_ALPHABET) for _ in range(PUBLIC_TOKEN_LENGTH))


def create_unique_public_token(db: Any) -> str:
    for _ in range(20):
        token = new_public_token()
        if db.mbbank_sessions.find_one({"publicTokenHash": hash_text(token)}) is None:
            return token
    raise ValueError("Khong tao duoc token ngan duy nhat. Hay thu lai.")


def telegram_bot_token() -> str:
    return (
        os.environ.get("TELEGRAM_BOT_TOKEN", "")
        or os.environ.get("BOT_TOKEN", "")
        or os.environ.get("WEBCHECK_BOT_TOKEN", "")
    ).strip()


def normalize_telegram_bot_username(value: str) -> str:
    raw = str(value or "").strip()
    match = re.search(r"(?:https?://)?(?:t\.me|telegram\.me)/([A-Za-z0-9_]{5,32})", raw)
    if match:
        raw = match.group(1)
    return raw.lstrip("@").split("/")[0].split("?")[0].strip()


def configured_telegram_bot_username() -> str:
    return normalize_telegram_bot_username(
        os.environ.get("TELEGRAM_BOT_USERNAME", "")
        or os.environ.get("BOT_USERNAME", "")
        or os.environ.get("TELEGRAM_USERNAME", "")
        or ""
    )


def is_valid_telegram_bot_username(username: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z0-9_]{5,32}", str(username or "")))


def get_telegram_bot_config(force_refresh: bool = False) -> dict[str, Any]:
    token = telegram_bot_token()
    env_username = configured_telegram_bot_username()
    if not token:
        return {
            "botUsername": env_username,
            "botConfigError": "Chua cau hinh TELEGRAM_BOT_TOKEN hoac BOT_TOKEN.",
            "tokenConfigured": False,
            "officialLoginReady": False,
            "qrLoginReady": False,
        }
    if env_username and not is_valid_telegram_bot_username(env_username):
        return {
            "botUsername": env_username,
            "botConfigError": "TELEGRAM_BOT_USERNAME khong hop le. Chi nhap username bot, bo @.",
            "tokenConfigured": True,
            "officialLoginReady": False,
            "qrLoginReady": False,
        }
    if env_username and not force_refresh:
        return {
            "botUsername": env_username,
            "botConfigError": "",
            "tokenConfigured": True,
            "officialLoginReady": True,
            "qrLoginReady": False,
        }

    now = time.time()
    if (
        not force_refresh
        and TELEGRAM_BOT_IDENTITY_CACHE["token"] == token
        and now - float(TELEGRAM_BOT_IDENTITY_CACHE.get("checked_at") or 0) < 10 * 60
    ):
        username = str(TELEGRAM_BOT_IDENTITY_CACHE.get("username") or "")
        error = str(TELEGRAM_BOT_IDENTITY_CACHE.get("error") or "")
        return {
            "botUsername": username,
            "botConfigError": error,
            "tokenConfigured": True,
            "officialLoginReady": bool(username and not error),
            "qrLoginReady": False,
        }

    try:
        response = requests.get(f"https://api.telegram.org/bot{token}/getMe", timeout=8)
        data = response.json()
        username = normalize_telegram_bot_username((data.get("result") or {}).get("username") or "")
        error = "" if data.get("ok") and username else str(data.get("description") or "Khong lay duoc username bot tu Telegram.")
    except Exception as exc:
        username = ""
        error = str(exc)

    TELEGRAM_BOT_IDENTITY_CACHE.update({"token": token, "username": username, "error": error, "checked_at": now})
    return {
        "botUsername": username,
        "botConfigError": error,
        "tokenConfigured": True,
        "officialLoginReady": bool(username and not error),
        "qrLoginReady": False,
    }


def create_telegram_login_code() -> str:
    return secrets.token_hex(5).upper()


def safe_compare_text(left: str, right: str) -> bool:
    left_bytes = str(left or "").encode("utf-8")
    right_bytes = str(right or "").encode("utf-8")
    if not left_bytes or len(left_bytes) != len(right_bytes):
        return False
    return hmac.compare_digest(left_bytes, right_bytes)


def normalize_telegram_payload(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(payload.get("id") or "").strip(),
        "username": str(payload.get("username") or "").strip().lstrip("@"),
        "first_name": str(payload.get("first_name") or ""),
        "last_name": str(payload.get("last_name") or ""),
        "photo_url": str(payload.get("photo_url") or "").strip(),
        "auth_date": str(payload.get("auth_date") or "").strip(),
        "hash": str(payload.get("hash") or "").strip(),
    }


def verify_telegram_payload(payload: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    if not isinstance(payload, dict):
        raise PermissionError("Payload dang nhap Telegram API khong hop le.")
    if (
        payload.get("local_login") is True
        or str(payload.get("login_method") or "").strip().lower() in {"manual", "local", "free", "mock", "qr", "api_key"}
    ):
        raise PermissionError("Chi chap nhan dang nhap bang Telegram API chinh thuc. Khong chap nhan phuong thuc khac.")

    normalized = normalize_telegram_payload(payload)
    if not normalized["id"]:
        raise PermissionError("Thieu Telegram ID trong payload Telegram API.")

    bot_token = telegram_bot_token()
    if not bot_token:
        raise PermissionError("Chua cau hinh TELEGRAM_BOT_TOKEN de xac thuc Telegram API.")
    if not normalized["hash"]:
        raise PermissionError("Thieu chu ky Telegram API.")
    if not normalized["auth_date"]:
        raise PermissionError("Thieu auth_date trong payload Telegram API.")

    try:
        auth_date = int(normalized["auth_date"])
    except ValueError as exc:
        raise PermissionError("auth_date Telegram API khong hop le.") from exc
    now_ts = int(time.time())
    if auth_date <= 0 or now_ts - auth_date > TELEGRAM_AUTH_MAX_AGE_SECONDS or auth_date - now_ts > 300:
        raise PermissionError("Phien dang nhap Telegram API da het han. Hay dang nhap lai.")

    allowed_sign_keys = ("auth_date", "first_name", "id", "last_name", "photo_url", "username")
    check_pairs = []
    for key in sorted(allowed_sign_keys):
        raw_val = payload.get(key)
        if raw_val not in {"", None}:
            check_pairs.append(f"{key}={raw_val}")
    data_check_string = "\n".join(check_pairs)
    secret_key = hashlib.sha256(bot_token.encode("utf-8")).digest()
    expected_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected_hash, normalized["hash"]):
        raise PermissionError("Chu ky Telegram API khong hop le.")

    if not is_admin_telegram_id(normalized["id"]):
        raise ForbiddenError(
            "Truy cap bi tu choi. He thong chi danh rieng cho Admin Telegram duoc uy quyen, khong ho tro free."
        )
    return normalized, True


def sanitize_telegram_user(user: dict[str, Any] | None) -> dict[str, Any] | None:
    if not user:
        return None
    telegram_id = str(user.get("telegramId") or "")
    return {
        "telegramId": telegram_id,
        "username": str(user.get("username") or ""),
        "firstName": str(user.get("firstName") or ""),
        "lastName": str(user.get("lastName") or ""),
        "photoUrl": str(user.get("photoUrl") or user.get("photo_url") or ""),
        "verified": bool(user.get("verified")),
        "isAdmin": is_admin_telegram_id(telegram_id),
        "authMethod": "telegram_api",
    }


def encode_admin_telegram_session_token(user: dict[str, Any]) -> str:
    now_ts = time.time()
    payload = {
        "v": TOKEN_VERSION,
        "kind": "telegram_admin_session",
        "telegramId": str(user.get("telegramId") or ""),
        "username": str(user.get("username") or ""),
        "firstName": str(user.get("firstName") or ""),
        "lastName": str(user.get("lastName") or ""),
        "photoUrl": str(user.get("photoUrl") or ""),
        "verified": True,
        "authMethod": "telegram_api",
        "iat": now_ts,
        "exp": now_ts + TELEGRAM_SESSION_TTL_SECONDS,
    }
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return STATELESS_ADMIN_SESSION_PREFIX + token_cipher().encrypt(raw).decode("ascii")


def decode_admin_telegram_session_token(token: str) -> dict[str, Any] | None:
    if not token or not token.startswith(STATELESS_ADMIN_SESSION_PREFIX):
        return None
    encrypted = token[len(STATELESS_ADMIN_SESSION_PREFIX) :]
    try:
        raw = token_cipher().decrypt(encrypted.encode("ascii"))
        payload = json.loads(raw.decode("utf-8"))
    except (InvalidToken, UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get("kind") != "telegram_admin_session" or payload.get("verified") is not True:
        return None
    if float(payload.get("exp") or 0) <= time.time():
        return None
    if not is_admin_telegram_id(payload.get("telegramId")):
        return None
    return payload


def notify_admin_telegram_login(user: dict[str, Any]) -> None:
    token = telegram_bot_token()
    if not token:
        return
    display_name = " ".join(part for part in [user.get("firstName"), user.get("lastName")] if part).strip()
    username = f"@{user.get('username')}" if user.get("username") else ""
    identity = " · ".join(part for part in [display_name, username, f"ID {user.get('telegramId')}"] if part)
    message = f"[MBBank Admin Gateway]\nXac thuc Telegram API thanh cong: {identity}\nThoi gian: {now_iso()}"
    try:
        requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": ADMIN_TELEGRAM_ID, "text": message},
            timeout=3,
        )
    except Exception:
        pass


def save_telegram_session(normalized: dict[str, Any], verified: bool) -> dict[str, Any]:
    if not verified:
        raise PermissionError("Chi chap nhan phien da xac thuc qua Telegram API.")
    if not is_admin_telegram_id(normalized.get("id")):
        raise ForbiddenError("Truy cap bi tu choi. Chi tai khoan Admin Telegram moi duoc phep dang nhap.")

    user_doc = {
        "telegramId": normalized["id"],
        "username": normalized["username"],
        "firstName": normalized["first_name"],
        "lastName": normalized["last_name"],
        "photoUrl": normalized["photo_url"],
        "verified": True,
    }

    if not mongo_enabled():
        session_token = encode_admin_telegram_session_token(user_doc)
        notify_admin_telegram_login(user_doc)
        return {"token": session_token, "user": sanitize_telegram_user(user_doc)}

    ensure_mongo_indexes()
    session_token = new_session_token()
    now = mongo_now()
    db = get_mongo_db()
    existing = db.telegram_users.find_one({"telegramId": normalized["id"]}) or {}
    photo_url = normalized["photo_url"] or str(existing.get("photoUrl") or "")
    doc = {
        "telegramId": normalized["id"],
        "username": normalized["username"],
        "firstName": normalized["first_name"],
        "lastName": normalized["last_name"],
        "photoUrl": photo_url,
        "verified": True,
        "sessionTokenHash": hash_text(session_token),
        "sessionCreatedAt": now,
        "lastSeen": now,
    }
    db.telegram_users.update_one(
        {"telegramId": normalized["id"]},
        {"$set": doc, "$setOnInsert": {"createdAt": now}},
        upsert=True,
    )
    saved = db.telegram_users.find_one({"telegramId": normalized["id"]}) or doc
    notify_admin_telegram_login(saved)
    return {"token": session_token, "user": sanitize_telegram_user(saved)}


def create_telegram_session(payload: dict[str, Any]) -> dict[str, Any]:
    return create_verified_telegram_session(payload)


def create_verified_telegram_session(payload: dict[str, Any]) -> dict[str, Any]:
    normalized, verified = verify_telegram_payload(payload)
    if not verified:
        raise PermissionError("Chi chap nhan dang nhap Telegram API co chu ky hop le.")
    return save_telegram_session(normalized, True)


def create_telegram_session_from_bot_user(user: dict[str, Any]) -> dict[str, Any]:
    raise PermissionError("Phuong thuc nay da bi tat. Chi chap nhan dang nhap bang Telegram API chinh thuc.")


def telegram_session_token_from_request(parsed: Any, body: dict[str, Any], headers: Any) -> str:
    params = query_params(parsed)
    auth_header = str(headers.get("Authorization", "") or "").strip()
    if auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()
    return str(
        headers.get("X-Telegram-Session", "")
        or headers.get("X-Telegram-Token", "")
        or body.get("telegram_session")
        or body.get("telegramToken")
        or params.get("telegram_session")
        or params.get("telegramToken")
        or ""
    ).strip()


def get_telegram_user_from_request(parsed: Any, body: dict[str, Any], headers: Any) -> dict[str, Any] | None:
    token = telegram_session_token_from_request(parsed, body, headers)
    if not token:
        return None
    if token.startswith(STATELESS_ADMIN_SESSION_PREFIX):
        return decode_admin_telegram_session_token(token)
    if not mongo_enabled():
        return None
    ensure_mongo_indexes()
    db = get_mongo_db()
    user = db.telegram_users.find_one({"sessionTokenHash": hash_text(token)})
    if not user:
        return None
    db.telegram_users.update_one({"_id": user["_id"]}, {"$set": {"lastSeen": mongo_now()}})
    return user


def require_admin_telegram_user(parsed: Any, body: dict[str, Any], headers: Any) -> dict[str, Any]:
    user = get_telegram_user_from_request(parsed, body, headers)
    if not user:
        raise PermissionError("He thong chi danh cho Admin. Vui long dang nhap bang Telegram API.")
    if not user.get("verified"):
        raise PermissionError("Phien Telegram chua xac thuc bang Telegram API. Khong chap nhan phuong thuc khac.")
    if not is_admin_telegram_id(user.get("telegramId")):
        raise ForbiddenError("Truy cap bi tu choi. Chi tai khoan Admin Telegram duoc uy quyen moi duoc vao.")
    return user


def require_telegram_user(parsed: Any, body: dict[str, Any], headers: Any) -> dict[str, Any]:
    return require_admin_telegram_user(parsed, body, headers)


def require_verified_telegram_user(parsed: Any, body: dict[str, Any], headers: Any) -> dict[str, Any]:
    return require_admin_telegram_user(parsed, body, headers)


def create_telegram_qr_login() -> dict[str, Any]:
    ensure_mongo_indexes()
    bot_config = get_telegram_bot_config()
    if not bot_config.get("qrLoginReady"):
        raise ValueError(bot_config.get("botConfigError") or "Chua cau hinh Telegram Bot API.")

    code = create_telegram_login_code()
    deep_link = f"https://t.me/{bot_config['botUsername']}?start=login_{code}"
    now = mongo_now()
    expires_at = now + dt.timedelta(seconds=TELEGRAM_LOGIN_CODE_TTL_SECONDS)
    get_mongo_db().telegram_login_codes.insert_one(
        {
            "code": code,
            "status": "pending",
            "createdAt": now,
            "expiresAt": expires_at,
            "usedAt": None,
            "telegramId": "",
            "username": "",
            "firstName": "",
            "lastName": "",
            "sessionToken": "",
            "updateId": None,
        }
    )
    return {
        "code": code,
        "deepLink": deep_link,
        "qrDataUrl": qr_data_url(deep_link),
        "expiresIn": TELEGRAM_LOGIN_CODE_TTL_SECONDS,
        "botUsername": bot_config["botUsername"],
    }


def extract_telegram_login_code(text: str) -> str:
    match = re.search(r"(?:^|\s|_)login_([A-Fa-f0-9]{10})\b", str(text or ""))
    if not match:
        return ""
    return match.group(1).upper()


def send_telegram_bot_message(chat_id: Any, text: str) -> None:
    token = telegram_bot_token()
    if not token or not chat_id:
        return
    try:
        requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": text},
            timeout=8,
        )
    except Exception:
        pass


def sync_telegram_bot_updates() -> dict[str, Any]:
    ensure_mongo_indexes()
    token = telegram_bot_token()
    if not token:
        raise ValueError("Chua cau hinh TELEGRAM_BOT_TOKEN hoac BOT_TOKEN.")
    db = get_mongo_db()
    state = db.bot_state.find_one({"key": "telegram_update_offset"}) or {}
    offset = int(((state.get("value") or {}) if isinstance(state.get("value"), dict) else {}).get("offset") or 0)
    params = {"timeout": 0, "limit": 100}
    if offset:
        params["offset"] = offset
    response = requests.get(f"https://api.telegram.org/bot{token}/getUpdates", params=params, timeout=10)
    data = response.json()
    if not data.get("ok") and "webhook" in str(data.get("description") or "").lower():
        requests.get(
            f"https://api.telegram.org/bot{token}/deleteWebhook",
            params={"drop_pending_updates": "false"},
            timeout=8,
        )
        response = requests.get(f"https://api.telegram.org/bot{token}/getUpdates", params=params, timeout=10)
        data = response.json()
    if not data.get("ok"):
        raise ValueError(str(data.get("description") or "Telegram getUpdates failed."))

    processed = 0
    confirmed = 0
    max_update_id = offset - 1 if offset else -1
    for update in data.get("result") or []:
        update_id = int(update.get("update_id") or 0)
        max_update_id = max(max_update_id, update_id)
        message = update.get("message") or update.get("edited_message") or {}
        text = str(message.get("text") or "")
        login_code = extract_telegram_login_code(text)
        sender = message.get("from") or {}
        if not login_code or not sender:
            continue
        processed += 1
        login_doc = db.telegram_login_codes.find_one({"code": login_code})
        if not login_doc:
            continue
        if login_doc.get("status") == "confirmed":
            continue
        if login_doc.get("expiresAt") and login_doc["expiresAt"] <= mongo_now():
            db.telegram_login_codes.update_one({"code": login_code}, {"$set": {"status": "expired"}})
            continue
        session = create_telegram_session_from_bot_user(sender)
        user = session["user"] or {}
        db.telegram_login_codes.update_one(
            {"code": login_code},
            {
                "$set": {
                    "status": "confirmed",
                    "telegramId": user.get("telegramId") or str(sender.get("id") or ""),
                    "username": user.get("username") or str(sender.get("username") or ""),
                    "firstName": user.get("firstName") or str(sender.get("first_name") or ""),
                    "lastName": user.get("lastName") or str(sender.get("last_name") or ""),
                    "sessionToken": session["token"],
                    "updateId": update_id,
                    "usedAt": mongo_now(),
                }
            },
        )
        send_telegram_bot_message(
            (message.get("chat") or {}).get("id") or sender.get("id"),
            "Dang nhap MBBank API Gateway thanh cong. Ban co the quay lai web.",
        )
        confirmed += 1

    if max_update_id >= 0:
        db.bot_state.update_one(
            {"key": "telegram_update_offset"},
            {"$set": {"value": {"offset": max_update_id + 1}, "updatedAt": mongo_now()}},
            upsert=True,
        )
    return {"processed": processed, "confirmed": confirmed, "next_offset": max_update_id + 1 if max_update_id >= 0 else offset}


def telegram_qr_status(code: str) -> dict[str, Any]:
    ensure_mongo_indexes()
    code = str(code or "").strip().upper()
    if not code:
        raise ValueError("Thieu ma QR Telegram.")
    sync_meta = sync_telegram_bot_updates()
    db = get_mongo_db()
    doc = db.telegram_login_codes.find_one({"code": code})
    if not doc:
        raise ValueError("Ma QR Telegram khong ton tai.")
    if doc.get("status") == "pending" and doc.get("expiresAt") and doc["expiresAt"] <= mongo_now():
        db.telegram_login_codes.update_one({"code": code}, {"$set": {"status": "expired"}})
        doc["status"] = "expired"
    if doc.get("status") == "confirmed" and doc.get("sessionToken"):
        return {
            "status": "confirmed",
            "token": doc.get("sessionToken"),
            "user": sanitize_telegram_user(
                {
                    "telegramId": doc.get("telegramId"),
                    "username": doc.get("username"),
                    "firstName": doc.get("firstName"),
                    "lastName": doc.get("lastName"),
                    "photoUrl": "",
                    "verified": True,
                }
            ),
            "sync": sync_meta,
        }
    return {"status": doc.get("status") or "pending", "sync": sync_meta}


def mask_value(value: str) -> str:
    value = str(value or "")
    if len(value) <= 4:
        return "*" * len(value)
    return f"{value[:2]}{'*' * max(4, len(value) - 4)}{value[-2:]}"


def epoch_to_iso(timestamp: float) -> str:
    return dt.datetime.fromtimestamp(timestamp, tz=dt.timezone.utc).astimezone().isoformat(timespec="seconds")


def mongo_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)


def normalize_bank(body: dict[str, Any]) -> str:
    bank = str(body.get("bank") or body.get("bank_code") or "MB").strip().upper()
    if bank not in SUPPORTED_BANKS:
        supported = ", ".join(SUPPORTED_BANKS)
        raise ValueError(f"Chua ho tro ngan hang {bank}. Hien tai chi ho tro: {supported}.")
    return bank


def account_number_from_body(body: dict[str, Any]) -> str:
    return str(
        body.get("account_no")
        or body.get("accountNo")
        or body.get("selected_account")
        or body.get("selectedAccount")
        or body.get("acctNo")
        or ""
    ).strip()


def account_public_info(account: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(account, dict):
        return None
    account_no = str(account.get("acctNo") or account.get("accountNo") or account.get("account_no") or "").strip()
    return {
        "account_no": account_no,
        "account_name": str(account.get("acctNm") or account.get("accountName") or account.get("name") or "").strip(),
        "alias": str(account.get("acctAlias") or account.get("alias") or "").strip(),
        "currency": str(account.get("ccyCd") or account.get("currency") or "VND").strip(),
        "balance": account.get("currentBalance") or account.get("availableBalance") or account.get("balance"),
        "raw": to_jsonable(account),
    }


def accounts_from_balance(balance: Any) -> list[dict[str, Any]]:
    balance_json = to_jsonable(balance)
    accounts = balance_json.get("acct_list") if isinstance(balance_json, dict) else []
    if not isinstance(accounts, list):
        return []
    return [account for account in accounts if isinstance(account, dict)]


def find_account(accounts: list[dict[str, Any]], account_no: str) -> dict[str, Any] | None:
    wanted = str(account_no or "").strip()
    if not wanted:
        return None
    for account in accounts:
        if str(account.get("acctNo") or account.get("accountNo") or "").strip() == wanted:
            return account
    return None


def filter_balance_for_account(balance: Any, account_no: str) -> dict[str, Any]:
    balance_json = to_jsonable(balance)
    if not account_no:
        return balance_json
    accounts = accounts_from_balance(balance_json)
    account = find_account(accounts, account_no)
    if not account:
        raise ValueError("Tai khoan da chon khong nam trong danh sach tai khoan MB cua user nay.")
    selected = account_public_info(account)
    balance_json["acct_list"] = [account]
    balance_json["selectedAccount"] = selected
    balance_json["selected_account"] = selected
    if selected and selected.get("balance") is not None:
        balance_json["totalBalanceEquivalent"] = selected["balance"]
    return balance_json


def transaction_timestamp(transaction: dict[str, Any]) -> float:
    raw = str(
        transaction.get("transactionDate")
        or transaction.get("postingDate")
        or transaction.get("bookingDate")
        or transaction.get("valueDate")
        or transaction.get("txnDate")
        or ""
    ).strip()
    txn_time = str(transaction.get("txnTime") or "").strip()
    if txn_time and re.fullmatch(r"\d{2}:\d{2}:\d{2}", txn_time) and re.fullmatch(r"\d{2}/\d{2}/\d{4}", raw):
        raw = f"{raw} {txn_time}"
    for fmt in ("%d/%m/%Y %H:%M:%S", "%d/%m/%Y", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d", "%Y%m%d"):
        try:
            sample = raw[:19] if "%H" in fmt else raw[:10]
            if fmt == "%Y%m%d":
                sample = raw[:8]
            return dt.datetime.strptime(sample, fmt).timestamp()
        except ValueError:
            continue
    return 0.0


def clean_money(value: Any) -> str:
    raw = str(value if value is not None else "").strip()
    if not raw:
        return "0"
    normalized = re.sub(r"[^\d.\-]", "", raw)
    if normalized in {"", "-", ".", "-."}:
        return "0"
    try:
        amount = Decimal(normalized)
    except InvalidOperation:
        return raw
    if amount == amount.to_integral_value():
        return str(int(amount))
    return format(amount.normalize(), "f")


def amount_decimal(value: Any) -> Decimal:
    try:
        return Decimal(clean_money(value))
    except InvalidOperation:
        return Decimal("0")


def history_date(value: Any) -> str:
    raw = str(value or "").strip()
    for fmt in ("%d/%m/%Y %H:%M:%S", "%d/%m/%Y", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d", "%Y%m%d"):
        try:
            sample = raw[:19] if "%H" in fmt else raw[:10]
            if fmt == "%Y%m%d":
                sample = raw[:8]
            return dt.datetime.strptime(sample, fmt).date().isoformat()
        except ValueError:
            continue
    return raw[:10]


def first_text(transaction: dict[str, Any], *keys: str, default: str = "") -> str:
    for key in keys:
        value = transaction.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    return default


def numeric_transaction_id(transaction: dict[str, Any]) -> str:
    for key in ("id", "transactionId", "xref", "docId", "refNo", "reference"):
        raw = str(transaction.get(key) or "").strip()
        if not raw:
            continue
        digits = re.sub(r"\D", "", raw)
        if digits:
            return digits[:18]
    seed = json.dumps(to_jsonable(transaction), sort_keys=True, ensure_ascii=False)
    return str(int(hashlib.sha1(seed.encode("utf-8")).hexdigest()[:15], 16))


def credit_debit_indicator(transaction: dict[str, Any]) -> str:
    raw = first_text(transaction, "creditDebitIndicator", "transactionType", "type").upper()
    credit = amount_decimal(transaction.get("creditAmount") or transaction.get("credit") or transaction.get("crAmount"))
    debit = amount_decimal(transaction.get("debitAmount") or transaction.get("debit") or transaction.get("drAmount"))
    txn_type = first_text(transaction, "txnType", "type")
    if raw in {"CRDT", "CREDIT", "IN", "MONEYIN"} or txn_type == "+" or credit > 0:
        return "CRDT"
    if raw in {"DBIT", "DEBIT", "OUT", "MONEYOUT"} or txn_type == "-" or debit > 0:
        return "DBIT"
    amount = amount_decimal(transaction.get("amount"))
    return "DBIT" if amount < 0 else "CRDT"


def transaction_category(transaction: dict[str, Any], indicator: str) -> str:
    raw = first_text(transaction, "category", "transactionType", "type")
    description = first_text(transaction, "description", "addDescription").lower()
    if raw.startswith("transaction_Category"):
        return raw
    if "card" in raw.lower() or "giao dich the" in description or "visa" in description:
        return "transaction_CategoryCardSpend"
    return "transaction_CategoryMoneyIn" if indicator == "CRDT" else "transaction_CategoryMoneyOut"


def transaction_amount(transaction: dict[str, Any], indicator: str) -> str:
    if indicator == "CRDT":
        amount = clean_money(transaction.get("creditAmount") or transaction.get("amount"))
    else:
        amount = clean_money(transaction.get("debitAmount") or transaction.get("amount"))
    return amount[1:] if amount.startswith("-") else amount


def normalize_transaction_info(transaction: dict[str, Any], account_no: str = "") -> dict[str, Any]:
    indicator = credit_debit_indicator(transaction)
    txn_id = numeric_transaction_id(transaction)
    currency = first_text(transaction, "currency", "ccy", "ccyCd", default="VND")
    ref = first_text(transaction, "reference", "refNo", "traceCode", default=txn_id)
    xref = first_text(transaction, "xref", "docId", "transactionId", "tracingType", default=ref)
    booking_raw = first_text(transaction, "bookingDate", "transactionDate", "postingDate", "txnDate", "dueDate")
    value_raw = first_text(transaction, "valueDate", "postingDate", "transactionDate", "txnDate", "dueDate", default=booking_raw)
    other_account = first_text(
        transaction,
        "ofsAcctNo",
        "beneficiaryAccount",
        "benAccountNo",
        "senderAccount",
        "accountNo",
    )
    if other_account == account_no:
        other_account = first_text(transaction, "beneficiaryAccount", "benAccountNo", "ofsAcctNo")
    return {
        "id": txn_id,
        "arrangementId": first_text(
            transaction,
            "arrangementId",
            default=f"{account_no or first_text(transaction, 'accountNo')},{currency}-{ref}",
        ),
        "reference": ref,
        "xref": xref,
        "description": first_text(transaction, "description", "addDescription", "content", "txnRemark", "remark"),
        "category": transaction_category(transaction, indicator),
        "bookingDate": history_date(booking_raw),
        "valueDate": history_date(value_raw),
        "amount": transaction_amount(transaction, indicator),
        "currency": currency,
        "creditDebitIndicator": indicator,
        "runningBalance": clean_money(
            transaction.get("runningBalance")
            or transaction.get("availableBalance")
            or transaction.get("balance")
            or transaction.get("runbal")
            or transaction.get("currentBalance")
        ),
        "ofsAcctNo": other_account,
        "ofsAcctName": first_text(transaction, "ofsAcctName", "benAccountName", "senderName"),
        "creditorBankNameVn": first_text(transaction, "creditorBankNameVn", "bankName", "benBankName"),
        "creditorBankNameEn": first_text(transaction, "creditorBankNameEn", "bankNameEn", "benBankNameEn"),
    }


def extract_transaction_list(history_json: dict[str, Any]) -> list[dict[str, Any]]:
    candidates: list[Any] = [history_json]
    for wrapper_key in ("data", "payload", "body", "result"):
        wrapped = history_json.get(wrapper_key)
        if isinstance(wrapped, dict):
            candidates.append(wrapped)
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        for list_key in (
            "transactionHistoryList",
            "transactionInfos",
            "txnList",
            "transactions",
            "transactionList",
            "items",
            "list",
        ):
            transactions = candidate.get(list_key)
            if isinstance(transactions, list):
                return [item for item in transactions if isinstance(item, dict)]
    return []


def format_transaction_history(history: Any, limit: int, account_no: str = "") -> dict[str, Any]:
    history_json = to_jsonable(history)
    if not isinstance(history_json, dict):
        return {"totalRows": "0", "maxAcentrysmo": "", "transactionInfos": []}
    transactions = extract_transaction_list(history_json)
    sorted_transactions = sorted(
        [item for item in transactions if isinstance(item, dict)],
        key=transaction_timestamp,
        reverse=True,
    )
    total_rows = str(history_json.get("totalRows") or history_json.get("total") or len(sorted_transactions))
    transaction_infos = [normalize_transaction_info(item, account_no) for item in sorted_transactions[:limit]]
    numeric_ids = [int(item["id"]) for item in transaction_infos if str(item.get("id") or "").isdigit()]
    return {
        "totalRows": total_rows,
        "maxAcentrysmo": str(history_json.get("maxAcentrysmo") or (max(numeric_ids) if numeric_ids else "")),
        "transactionInfos": transaction_infos,
    }


def get_transaction_account_history_raw(
    mb: mbbank.MBBank,
    *,
    account_no: str,
    from_date: dt.datetime,
    to_date: dt.datetime,
) -> dict[str, Any]:
    json_data = {
        "accountNo": account_no or getattr(mb, "_userid", ""),
        "fromDate": from_date.strftime("%d/%m/%Y"),
        "toDate": to_date.strftime("%d/%m/%Y"),
    }
    try:
        req = getattr(mb, "_req")
        return to_jsonable(req(MBBANK_TRANSACTION_HISTORY_URL, json=json_data))
    except (MBBankAPIError, MBBankError):
        raise
    except Exception:
        # Fallback to the public method for future library changes, but keep raw _req first to avoid strict modal issues.
        return to_jsonable(
            mb.getTransactionAccountHistory(
                accountNo=account_no or None,
                from_date=from_date,
                to_date=to_date,
            )
        )


def history_cache_key(token: str, *, account_no: str, limit: int, days: int) -> str:
    return hash_text(f"history:{token}:{account_no}:{limit}:{days}")


def cache_bypass_requested(body: dict[str, Any]) -> bool:
    raw = str(
        body.get("refresh")
        or body.get("fresh")
        or body.get("no_cache")
        or body.get("nocache")
        or ""
    ).strip().lower()
    return raw in {"1", "true", "yes", "y", "on"}


def compact_response_requested(body: dict[str, Any]) -> bool:
    raw = str(body.get("compact") or body.get("minify") or "").strip().lower()
    return raw in {"1", "true", "yes", "y", "on"}


def read_history_cache(token: str, *, account_no: str, limit: int, days: int) -> dict[str, Any] | None:
    if not token or not session_storage_enabled():
        return None
    cache_key = history_cache_key(token, account_no=account_no, limit=limit, days=days)
    if blob_storage_enabled():
        doc = _blob_read_json(_blob_cache_path(cache_key))
        if isinstance(doc, dict) and float(doc.get("expiresAtEpoch") or 0) > time.time():
            data = doc.get("data")
            return data if isinstance(data, dict) else None
        return None
    try:
        ensure_mongo_indexes()
        now = mongo_now()
        doc = get_mongo_db().mbbank_history_cache.find_one(
            {
                "cacheKey": cache_key,
                "expiresAt": {"$gt": now},
            },
            {"_id": 0, "data": 1},
        )
        data = doc.get("data") if isinstance(doc, dict) else None
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def write_history_cache(
    token: str,
    *,
    account_no: str,
    limit: int,
    days: int,
    data: dict[str, Any],
    cache_seconds: int,
) -> None:
    if not token or cache_seconds <= 0 or not session_storage_enabled():
        return
    cache_key = history_cache_key(token, account_no=account_no, limit=limit, days=days)
    if blob_storage_enabled():
        try:
            _blob_write_json(
                _blob_cache_path(cache_key),
                {
                    "cacheKey": cache_key,
                    "tokenHash": hash_text(token),
                    "accountNo": account_no,
                    "limit": limit,
                    "days": days,
                    "data": to_jsonable(data),
                    "expiresAtEpoch": time.time() + cache_seconds,
                },
            )
        except Exception:
            pass
        return
    try:
        ensure_mongo_indexes()
        now = mongo_now()
        expires_at = now + dt.timedelta(seconds=cache_seconds)
        get_mongo_db().mbbank_history_cache.update_one(
            {"cacheKey": cache_key},
            {
                "$set": {
                    "tokenHash": hash_text(token),
                    "accountNo": account_no,
                    "limit": limit,
                    "days": days,
                    "data": to_jsonable(data),
                    "updatedAt": now,
                    "expiresAt": expires_at,
                },
                "$setOnInsert": {"createdAt": now},
            },
            upsert=True,
        )
    except Exception:
        pass


def session_public_info(session: dict[str, Any]) -> dict[str, Any]:
    return {
        "version": session.get("v"),
        "mode": session.get("mode"),
        "bank": session.get("bank"),
        "bank_info": SUPPORTED_BANKS.get(str(session.get("bank") or "MB"), SUPPORTED_BANKS["MB"]),
        "account_no": session.get("account_no"),
        "account_name": session.get("account_name"),
        "account": session.get("account"),
        "username_masked": mask_value(str(session.get("username") or "")),
        "timeout": session.get("timeout"),
        "retry_times": session.get("retry_times"),
        "created_at": epoch_to_iso(float(session.get("created_at", time.time()))),
        "expires_at": epoch_to_iso(float(session.get("expires_at", time.time()))),
    }


def doc_public_session(doc: dict[str, Any], include_token: bool = False) -> dict[str, Any]:
    session = doc.get("session") if isinstance(doc.get("session"), dict) else {}
    public_token = str(doc.get("publicToken") or doc.get("shortToken") or "")
    if not public_token:
        legacy_token = str(doc.get("encryptedToken") or doc.get("token") or "")
        public_token = legacy_token if len(legacy_token) == PUBLIC_TOKEN_LENGTH else ""
    payload = {
        "session_id": str(doc.get("_id") or doc.get("sessionId") or ""),
        "bank": doc.get("bank") or session.get("bank"),
        "mode": doc.get("mode") or session.get("mode"),
        "account_no": doc.get("accountNo") or session.get("account_no"),
        "account_name": doc.get("accountName") or session.get("account_name"),
        "account": doc.get("account") or session.get("account"),
        "username_masked": doc.get("usernameMasked") or session.get("username_masked"),
        "created_at": to_jsonable(doc.get("createdAt")),
        "expires_at": to_jsonable(doc.get("expiresAt")),
        "last_used_at": to_jsonable(doc.get("lastUsedAt")),
        "revoked_at": to_jsonable(doc.get("revokedAt")),
        "session": session,
    }
    if include_token:
        payload["token"] = public_token
    return payload


def ensure_public_token_for_doc(db: Any, doc: dict[str, Any]) -> dict[str, Any]:
    public_token = str(doc.get("publicToken") or "")
    if public_token and len(public_token) == PUBLIC_TOKEN_LENGTH:
        return doc
    encrypted_token = str(doc.get("encryptedToken") or doc.get("token") or "")
    if not encrypted_token:
        return doc
    public_token = create_unique_public_token(db)
    update = {
        "publicToken": public_token,
        "publicTokenHash": hash_text(public_token),
        "encryptedToken": encrypted_token,
        "token": public_token,
    }
    db.mbbank_sessions.update_one({"_id": doc.get("_id")}, {"$set": update})
    updated = doc.copy()
    updated.update(update)
    return updated


def save_mbbank_session(token: str, session: dict[str, Any], telegram_user: dict[str, Any]) -> dict[str, Any]:
    if blob_storage_enabled():
        now_ts = time.time()
        expires_epoch = float(session.get("expires_at", now_ts + DEFAULT_TOKEN_TTL_DAYS * 86400))
        public_token = new_public_token()
        public_hash = hash_text(public_token)
        session_id = f"MB-{uuid.uuid4().hex[:16].upper()}"
        doc = {
            "_id": session_id,
            "telegramId": ADMIN_TELEGRAM_ID,
            "telegramUser": sanitize_telegram_user(telegram_user),
            "tokenHash": hash_text(token),
            "encryptedToken": token,
            "publicToken": public_token,
            "publicTokenHash": public_hash,
            "token": public_token,
            "bank": session.get("bank"),
            "mode": session.get("mode"),
            "accountNo": session.get("account_no"),
            "accountName": session.get("account_name"),
            "account": session.get("account"),
            "usernameMasked": mask_value(str(session.get("username") or "")),
            "session": session_public_info(session),
            "createdAt": epoch_to_iso(now_ts),
            "expiresAt": epoch_to_iso(expires_epoch),
            "expiresAtEpoch": expires_epoch,
            "lastUsedAt": None,
            "revokedAt": None,
        }
        _blob_write_json(_blob_token_path(public_hash), doc)
        existing_catalog = _blob_read_json(_blob_sessions_catalog_path())
        items = [item for item in (existing_catalog if isinstance(existing_catalog, list) else []) if _blob_doc_is_active(item, now_ts)]
        items = [item for item in items if item.get("tokenHash") != doc["tokenHash"]]
        items.insert(0, doc)
        _blob_write_json(_blob_sessions_catalog_path(), items[:50])
        return doc_public_session(doc, include_token=True)

    ensure_mongo_indexes()
    now = mongo_now()
    db = get_mongo_db()
    public_token = create_unique_public_token(db)
    expires_at = dt.datetime.fromtimestamp(
        float(session.get("expires_at", time.time())), tz=dt.timezone.utc
    ).replace(tzinfo=None)
    session_id = f"MB-{uuid.uuid4().hex[:16].upper()}"
    doc = {
        "_id": session_id,
        "telegramId": str(telegram_user.get("telegramId")),
        "telegramUser": sanitize_telegram_user(telegram_user),
        "tokenHash": hash_text(token),
        "encryptedToken": token,
        "publicToken": public_token,
        "publicTokenHash": hash_text(public_token),
        "token": public_token,
        "bank": session.get("bank"),
        "mode": session.get("mode"),
        "accountNo": session.get("account_no"),
        "accountName": session.get("account_name"),
        "account": session.get("account"),
        "usernameMasked": mask_value(str(session.get("username") or "")),
        "session": session_public_info(session),
        "createdAt": now,
        "expiresAt": expires_at,
        "lastUsedAt": None,
        "revokedAt": None,
    }
    db.mbbank_sessions.update_one(
        {"tokenHash": doc["tokenHash"]},
        {"$set": {key: value for key, value in doc.items() if key != "_id"}, "$setOnInsert": {"_id": session_id}},
        upsert=True,
    )
    saved = db.mbbank_sessions.find_one({"tokenHash": doc["tokenHash"]}) or doc
    return doc_public_session(saved, include_token=True)


def list_mbbank_sessions(telegram_user: dict[str, Any], include_token: bool = True) -> list[dict[str, Any]]:
    if blob_storage_enabled():
        raw_catalog = _blob_read_json(_blob_sessions_catalog_path())
        now_ts = time.time()
        active = [item for item in (raw_catalog if isinstance(raw_catalog, list) else []) if _blob_doc_is_active(item, now_ts)]
        return [doc_public_session(item, include_token=include_token) for item in active]
    ensure_mongo_indexes()
    now = mongo_now()
    db = get_mongo_db()
    docs = db.mbbank_sessions.find(
        {
            "telegramId": str(telegram_user.get("telegramId")),
            "$or": [{"revokedAt": None}, {"revokedAt": {"$exists": False}}],
            "expiresAt": {"$gt": now},
        }
    ).sort("createdAt", DESCENDING)
    return [doc_public_session(ensure_public_token_for_doc(db, doc), include_token=include_token) for doc in docs]


def get_saved_mbbank_token(telegram_user: dict[str, Any], session_id: str) -> str:
    if blob_storage_enabled():
        raw_catalog = _blob_read_json(_blob_sessions_catalog_path())
        now_ts = time.time()
        for item in raw_catalog if isinstance(raw_catalog, list) else []:
            if str(item.get("_id") or "") == session_id and _blob_doc_is_active(item, now_ts):
                return str(item.get("publicToken") or item.get("token") or "")
        raise ValueError("Khong tim thay session_id hoac session da het han.")
    ensure_mongo_indexes()
    db = get_mongo_db()
    doc = db.mbbank_sessions.find_one(
        {
            "_id": session_id,
            "telegramId": str(telegram_user.get("telegramId")),
            "$or": [{"revokedAt": None}, {"revokedAt": {"$exists": False}}],
        }
    )
    if not doc:
        raise ValueError("Khong tim thay session_id hoac session khong thuoc Telegram nay.")
    if doc.get("expiresAt") and doc["expiresAt"] <= mongo_now():
        raise ValueError("Session da het han. Hay tao token moi.")
    doc = ensure_public_token_for_doc(db, doc)
    return str(doc.get("publicToken") or doc.get("token") or "")


def lookup_mbbank_session_by_token(token: str) -> dict[str, Any] | None:
    if not token or not session_storage_enabled():
        return None
    if blob_storage_enabled():
        doc = _blob_read_json(_blob_token_path(hash_text(token)))
        if doc and _blob_doc_is_active(doc):
            return doc
        return None
    try:
        ensure_mongo_indexes()
        db = get_mongo_db()
        token_hash = hash_text(token)
        now = mongo_now()
        doc = db.mbbank_sessions.find_one(
            {
                "telegramId": ADMIN_TELEGRAM_ID,
                "$or": [{"publicTokenHash": token_hash}, {"tokenHash": token_hash}],
                "$and": [
                    {"$or": [{"revokedAt": None}, {"revokedAt": {"$exists": False}}]},
                    {"$or": [{"expiresAt": {"$gt": now}}, {"expiresAt": {"$exists": False}}]},
                ],
            }
        )
        if not doc:
            return None
        return ensure_public_token_for_doc(db, doc)
    except Exception:
        return None


def encrypted_token_from_public(token: str) -> tuple[str, dict[str, Any] | None]:
    doc = lookup_mbbank_session_by_token(token)
    if doc:
        encrypted = str(doc.get("encryptedToken") or "")
        if encrypted:
            return encrypted, doc_public_session(doc, include_token=True)
        legacy_token = str(doc.get("token") or "")
        if legacy_token and len(legacy_token) != PUBLIC_TOKEN_LENGTH:
            return legacy_token, doc_public_session(doc, include_token=True)
    return token, None


def mark_mbbank_session_used(token: str) -> None:
    if not mongo_enabled() or not token:
        return
    try:
        ensure_mongo_indexes()
        token_hash = hash_text(token)
        get_mongo_db().mbbank_sessions.update_one(
            {"$or": [{"publicTokenHash": token_hash}, {"tokenHash": token_hash}]},
            {"$set": {"lastUsedAt": mongo_now()}},
        )
    except Exception:
        pass


def revoke_mbbank_session(telegram_user: dict[str, Any], session_id: str) -> dict[str, Any]:
    if blob_storage_enabled():
        raw_catalog = _blob_read_json(_blob_sessions_catalog_path())
        items = raw_catalog if isinstance(raw_catalog, list) else []
        target = None
        remaining = []
        for item in items:
            if str(item.get("_id") or "") == session_id and str(item.get("telegramId") or "") == ADMIN_TELEGRAM_ID:
                target = item
            else:
                remaining.append(item)
        if target is None:
            raise ValueError("Khong tim thay session_id de thu hoi.")
        _blob_write_json(_blob_sessions_catalog_path(), remaining)
        pub_hash = str(target.get("publicTokenHash") or "")
        if not pub_hash and target.get("publicToken"):
            pub_hash = hash_text(str(target.get("publicToken")))
        if pub_hash:
            _blob_delete(_blob_token_path(pub_hash))
        return {"session_id": session_id, "revoked": True}
    ensure_mongo_indexes()
    db = get_mongo_db()
    result = db.mbbank_sessions.update_one(
        {"_id": session_id, "telegramId": str(telegram_user.get("telegramId"))},
        {"$set": {"revokedAt": mongo_now()}},
    )
    if result.matched_count == 0:
        raise ValueError("Khong tim thay session_id de thu hoi.")
    return {"session_id": session_id, "revoked": True}


def create_session_token(body: dict[str, Any], telegram_user: dict[str, Any] | None = None) -> dict[str, Any]:
    if not telegram_user or not telegram_user.get("verified") or not is_admin_telegram_id(telegram_user.get("telegramId")):
        raise ForbiddenError("Chi Admin Telegram da xac thuc qua Telegram API moi duoc tao phien.")
    mode = str(body.get("mode") or "real").lower()
    if mode != "real":
        raise ForbiddenError("Che do free/mock da bi tat. Chi ho tro tao phien that cho Admin.")
    bank = normalize_bank(body)
    username = require_text(body, "username", "ten dang nhap")
    password = str(body.get("password") or "")
    if not password:
        raise ValueError("Thieu mat khau de tao token API that.")
    account_no = account_number_from_body(body)
    if not account_no:
        raise ValueError("Hay bam Kiem tra tai khoan, chon mot tai khoan MB, roi moi tao phien.")
    ttl_days = read_int(body, "ttl_days", default=DEFAULT_TOKEN_TTL_DAYS, minimum=1, maximum=36500)
    created_at = time.time()
    session = {
        "v": TOKEN_VERSION,
        "owner_telegram_id": ADMIN_TELEGRAM_ID,
        "mode": mode,
        "bank": bank,
        "username": username,
        "password": password,
        "account_no": account_no,
        "account_name": "",
        "account": None,
        "timeout": read_float(body, "timeout", default=25.0, minimum=5.0, maximum=120.0),
        "retry_times": read_int(body, "retry_times", default=6, minimum=1, maximum=30),
        "proxy": str(body.get("proxy") or "").strip(),
        "created_at": created_at,
        "expires_at": created_at + ttl_days * 24 * 60 * 60,
    }

    validation: dict[str, Any] | None = None
    if mode == "real":
        mb = make_client(session)
        with mb._gateway_request_lock:
            balance = mb.getBalance()
        balance_json = to_jsonable(balance)
        accounts = accounts_from_balance(balance_json)
        selected_account = find_account(accounts, account_no)
        if not selected_account:
            raise ValueError("Tai khoan da chon khong thuoc user MB nay. Hay bam Kiem tra tai khoan lai.")
        account_info = account_public_info(selected_account) or {}
        session["account_no"] = account_info.get("account_no") or account_no
        session["account_name"] = account_info.get("account_name") or account_info.get("alias") or ""
        session["account"] = account_info
        validation = {
            "ok": True,
            "action": "accounts",
            "account_count": len(accounts),
            "selected_account": account_info,
        }
    elif not session["account_no"]:
        mock_list = mock_accounts(session)["accounts"]
        account_info = mock_list[0]
        session["account_no"] = str(account_info.get("account_no") or "")
        session["account_name"] = str(account_info.get("account_name") or account_info.get("alias") or "")
        session["account"] = account_info

    raw = json.dumps(session, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    token = token_cipher().encrypt(raw).decode("ascii")
    saved_session = None
    if telegram_user and session_storage_enabled():
        saved_session = save_mbbank_session(token, session, telegram_user)
    public_token = str((saved_session or {}).get("token") or token)
    return {
        "token": public_token,
        "token_type": "MBBANK_PUBLIC_TOKEN",
        "token_length": len(public_token),
        "storage_backend": session_storage_backend(),
        "session": session_public_info(session),
        "saved_to_mongo": saved_session is not None and mongo_enabled(),
        "saved_to_storage": saved_session is not None,
        "saved_session": saved_session,
        "validation": validation,
        "usage": {
            "header": "X-MBBank-Token: <token>",
            "query": "/api/balance?token=<token>",
            "history_20": "/historyapimbb/<token>",
            "history_20_api": "/api/transaction-history?limit=20&token=<token>",
            "body": {"token": "<token>"},
        },
        "endpoints": READ_ONLY_ENDPOINTS,
        "warning": (
            f"Token cong khai {PUBLIC_TOKEN_LENGTH} ky tu nay tro toi phien MB da luu trong MongoDB. Ai co token co the goi API "
            "doc du lieu MB cua tai khoan da chon cho den khi token het han hoac bi thu hoi."
        ),
        "secret_configured": secret_is_configured(),
    }


def decode_session_token(token: str) -> dict[str, Any]:
    if not token:
        raise ValueError("Thieu token.")
    encrypted_token, token_doc = encrypted_token_from_public(token)
    try:
        raw = token_cipher().decrypt(encrypted_token.encode("ascii"))
        session = json.loads(raw.decode("utf-8"))
    except (InvalidToken, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("Token khong hop le hoac khong dung MBBANK_TOKEN_SECRET.") from exc
    if not isinstance(session, dict) or session.get("v") != TOKEN_VERSION:
        raise ValueError("Token khong dung phien ban ho tro.")
    if str(session.get("mode") or "").lower() != "real":
        raise ForbiddenError("Che do free/mock da bi tat.")
    owner_id = str(session.get("owner_telegram_id") or "").strip()
    if owner_id:
        if not is_admin_telegram_id(owner_id):
            raise ForbiddenError("Token khong thuoc quyen Admin.")
    elif token_doc is None:
        raise ForbiddenError("Token cu khong co xac thuc Admin. Hay dang nhap Admin Telegram de tao token moi.")
    effective_expires_at = float(session.get("expires_at", 0))
    if isinstance(token_doc, dict) and token_doc.get("expires_at"):
        try:
            doc_exp_raw = str(token_doc["expires_at"]).replace("Z", "+00:00")
            doc_exp_dt = dt.datetime.fromisoformat(doc_exp_raw)
            if doc_exp_dt.tzinfo is None:
                doc_exp_dt = doc_exp_dt.replace(tzinfo=dt.timezone.utc)
            doc_exp_ts = doc_exp_dt.timestamp()
            if doc_exp_ts > effective_expires_at:
                effective_expires_at = doc_exp_ts
                session["expires_at"] = effective_expires_at
        except Exception:
            pass
    if effective_expires_at < time.time():
        raise ValueError("Token da het han. Hay tao token moi.")
    normalize_bank(session)
    return session


def query_params(parsed: Any) -> dict[str, Any]:
    params = parse_qs(parsed.query, keep_blank_values=True)
    return {key: values[-1] if values else "" for key, values in params.items()}


def token_from_request(parsed: Any, body: dict[str, Any], headers: Any) -> str:
    params = query_params(parsed)
    return str(
        body.get("token")
        or params.get("token")
        or headers.get("X-MBBank-Token", "")
        or headers.get("X-Session-Token", "")
        or ""
    ).strip()


def session_id_from_request(parsed: Any, body: dict[str, Any]) -> str:
    params = query_params(parsed)
    return str(body.get("session_id") or body.get("sessionId") or params.get("session_id") or params.get("sessionId") or "").strip()


def apply_token_session(parsed: Any, body: dict[str, Any], headers: Any) -> tuple[dict[str, Any], dict[str, Any] | None]:
    token = token_from_request(parsed, body, headers)
    if not token:
        session_id = session_id_from_request(parsed, body)
        if session_id:
            telegram_user = require_verified_telegram_user(parsed, body, headers)
            token = get_saved_mbbank_token(telegram_user, session_id)
    if not token:
        return body, None
    session = decode_session_token(token)
    mark_mbbank_session_used(token)
    merged = session.copy()
    for key, value in body.items():
        if key not in {"username", "password", "token"}:
            merged[key] = value
    if not merged.get("mode"):
        merged["mode"] = "real"
    return merged, session_public_info(session)


def request_body_from_query(parsed: Any) -> dict[str, Any]:
    return query_params(parsed)


def require_text(body: dict[str, Any], key: str, label: str) -> str:
    value = str(body.get(key, "")).strip()
    if not value:
        raise ValueError(f"Thieu {label}.")
    return value


def read_int(body: dict[str, Any], key: str, default: int, minimum: int, maximum: int) -> int:
    try:
        value = int(body.get(key, default))
    except (TypeError, ValueError):
        value = default
    return max(minimum, min(maximum, value))


def read_float(body: dict[str, Any], key: str, default: float, minimum: float, maximum: float) -> float:
    try:
        value = float(body.get(key, default))
    except (TypeError, ValueError):
        value = default
    return max(minimum, min(maximum, value))


def make_client(body: dict[str, Any]) -> mbbank.MBBank:
    username = require_text(body, "username", "ten dang nhap")
    password = require_text(body, "password", "mat khau")
    # Captcha retries are expensive on serverless CPUs. Keep the Vercel cap low
    # even if a request asks for dozens of attempts.
    retry_limit = 3 if os.environ.get("VERCEL") else 30
    retry_default = 3 if os.environ.get("VERCEL") else 6
    retry_times = read_int(body, "retry_times", default=retry_default, minimum=1, maximum=retry_limit)
    timeout = read_float(body, "timeout", default=25.0, minimum=5.0, maximum=120.0)
    proxy = configured_mbbank_proxy(body)
    # Reuse the MB session for warm Vercel invocations instead of solving a
    # captcha (ONNX inference) on every API request. The key is a one-way hash,
    # the cache is process-local, bounded, and short-lived.
    cache_key = hash_text(f"{username}\0{password}\0{retry_times}\0{timeout}\0{proxy}")
    now = time.monotonic()
    with REAL_CLIENT_CACHE_LOCK:
        expired = [
            key
            for key, entry in REAL_CLIENT_CACHE.items()
            if float(entry.get("expires_at", 0)) <= now
        ]
        for key in expired:
            REAL_CLIENT_CACHE.pop(key, None)

        entry = REAL_CLIENT_CACHE.get(cache_key)
        if entry is not None:
            entry["expires_at"] = now + REAL_CLIENT_CACHE_TTL_SECONDS
            REAL_CLIENT_CACHE.move_to_end(cache_key)
            return entry["client"]

        kwargs: dict[str, Any] = {
            "username": username,
            "password": password,
            "retry_times": retry_times,
            "timeout": timeout,
        }
        if proxy:
            kwargs["proxy"] = proxy
        client = mbbank.MBBank(**kwargs)
        client._gateway_request_lock = threading.RLock()
        REAL_CLIENT_CACHE[cache_key] = {
            "client": client,
            "expires_at": now + REAL_CLIENT_CACHE_TTL_SECONDS,
        }
        while len(REAL_CLIENT_CACHE) > REAL_CLIENT_CACHE_MAX_ENTRIES:
            REAL_CLIENT_CACHE.popitem(last=False)
        return client


def make_transfer_context(
    mb: mbbank.MBBank,
    *,
    src_account: str,
    dest_account: str,
    bank_code: str,
    amount: int,
    message: str,
) -> Any:
    make_transfer = getattr(mb, "makeTransfer", None)
    if make_transfer is None:
        make_transfer = getattr(mb, "makeTransferAccountToAccount", None)
    if make_transfer is None:
        raise MBBankError("Thu vien mbbank hien tai khong co ham tao lenh chuyen tien.")
    return make_transfer(
        src_account=src_account,
        dest_account=dest_account,
        bank_code=bank_code,
        amount=amount,
        message=message,
    )


def mock_account(username: str = "0123456789") -> dict[str, Any]:
    return {
        "hostCustId": "MOCK-CUST-001",
        "acctNo": username or "0123456789",
        "acctAlias": "Tai khoan thanh toan",
        "acctNm": "NGUYEN VAN A",
        "acctTypCd": "CA",
        "ccyCd": "VND",
        "currentBalance": "12500000",
        "cardNumber": None,
        "cardProduct": None,
        "isCard": "N",
        "cardType": None,
        "category": "DDA",
        "cardCreditLimit": None,
        "isDefault": "Y",
        "subCategory": "NORMAL",
        "t24AccountType": "1001",
        "authorizationBalance": "12500000",
        "authorizationLmtBalance": "12500000",
        "isPostpaidQr": "N",
    }


def mock_balance(body: dict[str, Any]) -> dict[str, Any]:
    username = str(body.get("username") or "0123456789").strip()
    account_no = account_number_from_body(body) or username
    account = mock_account(account_no)
    return {
        "refNo": mock_ref(),
        "acct_list": [account],
        "selectedAccount": account_public_info(account),
        "internationalAcctList": [],
        "totalBalanceEquivalent": "12500000",
        "currencyEquivalent": "VND",
    }


def mock_accounts(body: dict[str, Any]) -> dict[str, Any]:
    username = str(body.get("username") or "0123456789").strip()
    primary = mock_account(username if username.isdigit() else "0123456789")
    secondary = mock_account("777700001111")
    secondary["acctAlias"] = "Tai khoan phu"
    secondary["currentBalance"] = "4200000"
    return {
        "accounts": [account_public_info(primary), account_public_info(secondary)],
        "raw": {"acct_list": [primary, secondary]},
    }


def mock_userinfo(body: dict[str, Any]) -> dict[str, Any]:
    username = str(body.get("username") or "demo_user").strip()
    return {
        "refNo": mock_ref(),
        "cust": {
            "id": "MOCK-CUST-001",
            "nm": "NGUYEN VAN A",
            "mobilePhone": "0900000000",
            "email": "demo@example.test",
            "userId": username,
        },
        "accounts": [mock_account(username if username.isdigit() else "0123456789")],
        "note": "Du lieu mock dung de test giao dien, khong phai du lieu ngan hang that.",
    }


def mock_transaction_history(body: dict[str, Any]) -> dict[str, Any]:
    account_no = account_number_from_body(body) or str(body.get("username") or "0123456789").strip()
    limit = read_int(body, "limit", default=20, minimum=1, maximum=50)
    today = dt.datetime.now()
    transactions = []
    for index in range(limit):
        transaction_time = today - dt.timedelta(hours=index * 5)
        is_credit = index % 2 == 0
        transactions.append(
            {
                "postingDate": transaction_time.strftime("%d/%m/%Y"),
                "transactionDate": transaction_time.strftime("%d/%m/%Y %H:%M:%S"),
                "accountNo": account_no,
                "creditAmount": str(250000 + index * 10000) if is_credit else "0",
                "debitAmount": "0" if is_credit else str(100000 + index * 5000),
                "currency": "VND",
                "description": "MOCK NAP TIEN TEST API" if is_credit else "MOCK THANH TOAN TEST API",
                "addDescription": "Giao dich mock",
                "availableBalance": str(12750000 - index * 75000),
                "beneficiaryAccount": "" if is_credit else "0987654321",
                "refNo": mock_ref("TXN"),
                "benAccountName": "" if is_credit else "CONG TY TEST",
                "bankName": "MB",
                "benAccountNo": "" if is_credit else "0987654321",
                "dueDate": "",
                "docId": mock_ref("DOC"),
                "transactionType": "CREDIT" if is_credit else "DEBIT",
                "pos": "",
                "tracingType": "",
            }
        )
    return {"refNo": mock_ref(), "accountNo": account_no, "limit": limit, "transactionHistoryList": transactions}


def mock_card_list() -> dict[str, Any]:
    return {
        "refNo": mock_ref(),
        "cardList": [
            {
                "id": 1,
                "acctNm": "NGUYEN VAN A",
                "acctNo": "0123456789",
                "alwOverLmtPerDay": None,
                "alwOverNoTrxPerDay": None,
                "billingDt": None,
                "cardCatCd": "DEBIT",
                "cardFlag": "PRIMARY",
                "cardLvl": "CLASSIC",
                "cardNm": "MB DEBIT MOCK",
                "cardNo": "970422******1234",
                "cardPrdCd": "VISA",
                "cardTyp": "DEBIT",
                "ccyCd": "VND",
                "creditLmt": 0,
                "hostCustId": "MOCK-CUST-001",
                "isAccsEbanking": "Y",
                "orgUnitCd": "000",
                "pmryCardNm": None,
                "pmryCardNo": None,
                "prdTypCd": "D",
                "splmtryFlag": "N",
                "sts": "ACTIVE",
                "stsCard": "ACTIVE",
                "stsInetUsage": "Y",
            }
        ],
        "cardClosed": [],
        "cardOther": [],
    }


def mock_saving_list() -> dict[str, Any]:
    product_property = {
        "originalDeposit": "Y",
        "intervalProfitFund": "N",
        "interestRateType": "FIXED",
        "withdraw": "Y",
        "cusType": "INDIVIDUAL",
        "channel": "ONLINE",
    }
    saving_limits = [{"openMinAmount": 1000000, "withdrawMinAmount": 100000, "depositMinAmount": 100000}]
    item = {
        "customerId": "MOCK-CUST-001",
        "productCode": "MOCK.SAVING",
        "savingAccountNumber": "777700001111",
        "interestRate": 4.8,
        "period": "3M",
        "relationName": None,
        "maturityDate": "02/09/2026",
        "subProduct": "ONLINE",
        "subProduct2": "",
        "subProduct3": "",
        "valueDate": "02/06/2026",
        "openDate": "02/06/2026",
        "interestLiquidAccount": "0123456789",
        "nominatedAccount": "0123456789",
        "accountType": "OSA",
        "currency": "VND",
        "intervalInterest": None,
        "expectInterestFund": 120000,
        "expectInterestEndFund": None,
        "guardianId": None,
        "beGuardedId": None,
        "guardianName": None,
        "guardianNationalId": None,
        "channel": "ONLINE",
        "customerName": "NGUYEN VAN A",
        "isConvert": False,
        "isCancelConvert": False,
        "isCollateral": False,
        "remain": 92,
        "minWithdraw": 100000,
        "productName": "Tiet kiem online mock",
        "maturityInstructions": "AUTO_RENEW",
        "productProperty": product_property,
        "savingLimits": saving_limits,
        "isDeposit": True,
        "isShowDeposit": True,
        "isWithDraw": True,
        "isTerminate": True,
        "isNew": False,
        "depositMinAmount": 100000,
        "dateT24": "20260602",
        "isTerminateOnline": "Y",
        "targetSavingName": None,
        "type": "MOCK",
        "isChangeTerminateMethod": "Y",
        "principalAmount": 10000000,
        "blockAmt": 0,
    }
    empty_section = {"total": 0, "totalExpectInterestFund": 0, "data": []}
    return {
        "refNo": mock_ref(),
        "data": {
            "onlineFixedSaving": {"total": 1, "totalExpectInterestFund": 120000, "data": [item]},
            "branchSaving": empty_section,
        },
        "isError": False,
    }


def mock_loan_list() -> dict[str, Any]:
    return {
        "refNo": mock_ref(),
        "totalLoan": "0",
        "onlineLoansList": [],
        "olaTotalBalance": "0",
        "branchAccountList": [],
        "lbaTotalBalance": "0",
        "currencyEquivalent": "VND",
    }


def mock_bank_list() -> dict[str, Any]:
    return {
        "refNo": mock_ref(),
        "listBank": [
            {
                "bankId": "001",
                "bankName": "Ngan hang TMCP Quan Doi",
                "bankCode": "MB",
                "smlCode": "970422",
                "citadCode": "01311001",
                "indirectCitadCode": "01311001",
                "typeTransfer": "FAST",
                "isFreeFeeTransferFixAmt": "Y",
                "isFreeFeeTransferFixAmt2": "Y",
                "domBankIbps": "Y",
                "isTransferHO": "Y",
                "bankNameEN": "Military Commercial Joint Stock Bank",
                "bankNameKOR": "",
            },
            {
                "bankId": "002",
                "bankName": "Ngan hang TMCP Ngoai thuong Viet Nam",
                "bankCode": "VCB",
                "smlCode": "970436",
                "citadCode": "01203001",
                "indirectCitadCode": "01203001",
                "typeTransfer": "FAST",
                "isFreeFeeTransferFixAmt": "N",
                "isFreeFeeTransferFixAmt2": "N",
                "domBankIbps": "Y",
                "isTransferHO": "Y",
                "bankNameEN": "Vietcombank",
                "bankNameKOR": "",
            },
        ],
    }


def mock_saved_beneficiary() -> dict[str, Any]:
    return {
        "refNo": mock_ref(),
        "baseFtList": [
            {
                "id": "MOCK-BEN-001",
                "accountNo": "0987654321",
                "name": "CONG TY TEST",
                "alias": "Nha cung cap test",
                "currency": "VND",
                "isNotifyBen": "N",
                "notifyBenValue": None,
                "domesticType": "FAST",
                "domesticIbps": "Y",
                "domesticIbpsDetail": None,
                "domesticIbpsCode": "MB",
                "domesticIbpsName": "Ngan hang TMCP Quan Doi",
                "domesticIbpsDirectCode": None,
                "domesticIbpsIndirectCode": None,
                "stateCode": None,
                "stateName": None,
                "branchCode": None,
                "branchName": None,
                "domesticFast": "Y",
                "domesticFastName": "FAST",
                "domesticFastCode": "FAST",
                "isCard": "N",
                "bankCode": "MB",
                "type": "ACCOUNT",
                "clazz": None,
                "institution": None,
                "custId": "MOCK-CUST-001",
                "spiUserCode": None,
                "cardId": None,
            }
        ],
        "billPayeeList": [],
    }


def mock_account_name(body: dict[str, Any]) -> dict[str, Any]:
    return {
        "refNo": mock_ref(),
        "benName": "NGUYEN VAN B",
        "transferType": "FAST",
        "riskCode": None,
        "riskMessage": None,
        "category": "ACCOUNT",
        "accountType": "ACCOUNT",
        "bankCode": str(body.get("bankCode") or "MB").upper(),
        "benT24AcctNumber": str(body.get("accountNo") or body.get("dest_account") or "0987654321"),
        "queryChannel": "WEB_TEST_MOCK",
    }


def mock_action(action: str, body: dict[str, Any]) -> dict[str, Any]:
    actions = {
        "accounts": lambda: mock_accounts(body),
        "balance": lambda: mock_balance(body),
        "userinfo": lambda: mock_userinfo(body),
        "transaction_history": lambda: format_transaction_history(
            mock_transaction_history(body),
            read_int(body, "limit", default=20, minimum=1, maximum=50),
            account_number_from_body(body),
        ),
        "card_list": mock_card_list,
        "saving_list": mock_saving_list,
        "loan_list": mock_loan_list,
        "bank_list": mock_bank_list,
        "saved_beneficiary": mock_saved_beneficiary,
        "account_name": lambda: mock_account_name(body),
    }
    if action not in actions:
        raise ValueError(f"Action mock khong ho tro: {action}")
    return actions[action]()


def transaction_key(transaction: dict[str, Any]) -> str:
    parts = [
        transaction.get("refNo"),
        transaction.get("docId"),
        transaction.get("transactionDate"),
        transaction.get("creditAmount"),
        transaction.get("debitAmount"),
        transaction.get("description"),
    ]
    return "|".join(str(part or "") for part in parts)


class TransactionPoller:
    def __init__(self, poller_id: str, body: dict[str, Any]):
        self.poller_id = poller_id
        self.mode = str(body.get("mode") or "mock").lower()
        self.interval_seconds = read_int(body, "interval_seconds", default=5, minimum=5, maximum=3600)
        self.days = read_int(body, "days", default=1, minimum=1, maximum=90)
        self.account_no = str(body.get("accountNo") or body.get("account_no") or "").strip()
        self.webhook_url = str(body.get("webhook_url") or "").strip()
        self.notify_initial = bool(body.get("notify_initial", False))
        self.created_at = now_iso()
        self.last_check: str | None = None
        self.next_check: str | None = None
        self.running = False
        self.checks = 0
        self.baseline_count = 0
        self.new_count = 0
        self.sent_count = 0
        self.queued_count = 0
        self.failed_delivery_count = 0
        self.error_count = 0
        self.last_error: dict[str, Any] | None = None
        self.events: list[dict[str, Any]] = []
        self.seen_keys: set[str] = set()
        self.delivery_queue: queue.Queue[dict[str, Any]] = queue.Queue()
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self.run, name=f"mbbank-poller-{poller_id}", daemon=True)
        self.delivery_thread = threading.Thread(
            target=self.run_delivery,
            name=f"mbbank-delivery-{poller_id}",
            daemon=True,
        )
        self.client: mbbank.MBBank | None = None
        self.mock_base_transactions: list[dict[str, Any]] | None = None
        self.client_body = body.copy()
        self.client_body.pop("password", None)

        if self.mode not in {"mock", "real"}:
            raise ValueError("mode chi nhan 'mock' hoac 'real'.")
        if self.webhook_url:
            parsed = urlparse(self.webhook_url)
            if parsed.scheme not in {"http", "https"}:
                raise ValueError("webhook_url phai bat dau bang http:// hoac https://.")

    def start(self) -> None:
        self.running = True
        self.delivery_thread.start()
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()

    def snapshot(self) -> dict[str, Any]:
        return {
            "poller_id": self.poller_id,
            "mode": self.mode,
            "running": self.running and not self.stop_event.is_set(),
            "interval_seconds": self.interval_seconds,
            "days": self.days,
            "accountNo": self.account_no,
            "webhook_url": self.webhook_url,
            "created_at": self.created_at,
            "last_check": self.last_check,
            "next_check": self.next_check,
            "checks": self.checks,
            "baseline_count": self.baseline_count,
            "new_count": self.new_count,
            "queued_count": self.queued_count,
            "queue_size": self.delivery_queue.qsize(),
            "sent_count": self.sent_count,
            "failed_delivery_count": self.failed_delivery_count,
            "error_count": self.error_count,
            "last_error": self.last_error,
            "recent_events": self.events[-10:],
        }

    def run(self) -> None:
        try:
            if self.mode == "real":
                self.client = make_client(self.client_body_with_password())
                if not self.account_no:
                    balance = self.client.getBalance()
                    accounts = to_jsonable(balance).get("acct_list", [])
                    if accounts:
                        self.account_no = accounts[0]["acctNo"]
            while not self.stop_event.is_set():
                self.poll_once()
                if self.stop_event.wait(self.interval_seconds):
                    break
        finally:
            self.running = False

    def client_body_with_password(self) -> dict[str, Any]:
        # The original request body is stored only inside this worker object. It is never exposed via status.
        return getattr(self, "_original_body", None) or self._restore_original_body()

    def _restore_original_body(self) -> dict[str, Any]:
        # This attribute is set by start_poller immediately after construction.
        raise ValueError("Poller credentials were not initialized.")

    def poll_once(self) -> None:
        self.checks += 1
        self.last_check = now_iso()
        self.next_check = (dt.datetime.now().astimezone() + dt.timedelta(seconds=self.interval_seconds)).isoformat(
            timespec="seconds"
        )
        try:
            transactions = self.fetch_transactions()
            new_transactions: list[dict[str, Any]] = []
            for transaction in transactions:
                key = transaction_key(transaction)
                if not key:
                    key = json.dumps(transaction, sort_keys=True, ensure_ascii=False)
                if key in self.seen_keys:
                    continue
                self.seen_keys.add(key)
                new_transactions.append(transaction)
            if self.baseline_count == 0 and self.checks == 1 and not self.notify_initial:
                self.baseline_count = len(self.seen_keys)
                self.add_event("baseline", {"count": self.baseline_count})
                return
            for transaction in new_transactions:
                self.new_count += 1
                event = {
                    "type": "mbbank.transaction",
                    "poller_id": self.poller_id,
                    "mode": self.mode,
                    "accountNo": self.account_no,
                    "detected_at": now_iso(),
                    "transaction": transaction,
                }
                self.add_event("transaction", event)
                self.queue_webhook(event)
            self.last_error = None
        except Exception as exc:
            _, error = classify_error(exc)
            self.error_count += 1
            self.last_error = error
            self.add_event("error", error)

    def fetch_transactions(self) -> list[dict[str, Any]]:
        if self.mode == "mock":
            if self.mock_base_transactions is None:
                self.mock_base_transactions = mock_transaction_history(
                    {"accountNo": self.account_no or "0123456789"}
                )["transactionHistoryList"]
            base = self.mock_base_transactions
            if self.checks >= 2:
                txn = base[0].copy()
                txn["refNo"] = mock_ref("POLL")
                txn["docId"] = mock_ref("DOC")
                txn["transactionDate"] = dt.datetime.now().strftime("%d/%m/%Y %H:%M:%S")
                txn["description"] = f"MOCK POLL EVENT {self.checks}"
                return [txn] + base
            return base
        if self.client is None:
            raise ValueError("Poller client chua san sang.")
        to_date = dt.datetime.now()
        from_date = to_date - dt.timedelta(days=self.days)
        history = get_transaction_account_history_raw(
            self.client,
            account_no=self.account_no,
            from_date=from_date,
            to_date=to_date,
        )
        history_json = to_jsonable(history)
        return extract_transaction_list(history_json) if isinstance(history_json, dict) else []

    def queue_webhook(self, event: dict[str, Any]) -> None:
        if not self.webhook_url:
            return
        self.queued_count += 1
        self.delivery_queue.put({"event": event, "attempt": 0})

    def run_delivery(self) -> None:
        while not self.stop_event.is_set() or not self.delivery_queue.empty():
            try:
                item = self.delivery_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            event = item["event"]
            attempt = int(item.get("attempt", 0)) + 1
            try:
                response = requests.post(self.webhook_url, json=event, timeout=3)
                response.raise_for_status()
                self.sent_count += 1
                self.add_event(
                    "webhook_sent",
                    {
                        "attempt": attempt,
                        "status_code": response.status_code,
                        "transaction_key": transaction_key(event.get("transaction", {})),
                    },
                )
            except Exception as exc:
                if attempt < 5 and not self.stop_event.is_set():
                    time.sleep(min(2**attempt, 15))
                    item["attempt"] = attempt
                    self.delivery_queue.put(item)
                else:
                    self.failed_delivery_count += 1
                    self.add_event(
                        "webhook_failed",
                        {
                            "attempt": attempt,
                            "error": str(exc),
                            "transaction_key": transaction_key(event.get("transaction", {})),
                        },
                    )
            finally:
                self.delivery_queue.task_done()

    def add_event(self, kind: str, payload: dict[str, Any]) -> None:
        self.events.append({"kind": kind, "timestamp": now_iso(), "payload": payload})
        if len(self.events) > 100:
            self.events = self.events[-100:]


def start_poller(body: dict[str, Any]) -> dict[str, Any]:
    if os.environ.get("VERCEL"):
        raise ValueError(
            "Vercel serverless khong ho tro poller nen chay nen lien tuc moi 5 giay. "
            "Hay chay poller tren VPS/Render/Railway/Fly.io, hoac dung external scheduler + database."
        )
    poller_id = f"POLL-{uuid.uuid4().hex[:12].upper()}"
    poller = TransactionPoller(poller_id, body)
    poller._original_body = body.copy()
    with WEBHOOK_POLLERS_LOCK:
        WEBHOOK_POLLERS[poller_id] = poller
    poller.start()
    return poller.snapshot()


def stop_poller(body: dict[str, Any]) -> dict[str, Any]:
    poller_id = require_text(body, "poller_id", "poller_id")
    with WEBHOOK_POLLERS_LOCK:
        poller = WEBHOOK_POLLERS.get(poller_id)
    if poller is None:
        raise ValueError("Khong tim thay poller_id.")
    poller.stop()
    return poller.snapshot()


def poller_status(body: dict[str, Any] | None = None) -> dict[str, Any]:
    poller_id = str((body or {}).get("poller_id") or "").strip()
    with WEBHOOK_POLLERS_LOCK:
        if poller_id:
            poller = WEBHOOK_POLLERS.get(poller_id)
            if poller is None:
                raise ValueError("Khong tim thay poller_id.")
            return poller.snapshot()
        return {"pollers": [poller.snapshot() for poller in WEBHOOK_POLLERS.values()]}


def real_action(action: str, body: dict[str, Any]) -> Any:
    mb = make_client(body)
    with mb._gateway_request_lock:
        return _real_action_with_client(mb, action, body)


def _real_action_with_client(mb: mbbank.MBBank, action: str, body: dict[str, Any]) -> Any:
    if action == "accounts":
        balance = mb.getBalance()
        accounts = accounts_from_balance(balance)
        return {"accounts": [account_public_info(account) for account in accounts], "raw": to_jsonable(balance)}
    if action == "balance":
        account_no = account_number_from_body(body)
        return filter_balance_for_account(mb.getBalance(), account_no)
    if action == "userinfo":
        return mb.userinfo()
    if action == "transaction_history":
        days = read_int(body, "days", default=30, minimum=1, maximum=90)
        limit = read_int(body, "limit", default=20, minimum=1, maximum=50)
        to_date = dt.datetime.now()
        from_date = to_date - dt.timedelta(days=days)
        account_no = account_number_from_body(body)
        history = get_transaction_account_history_raw(
            mb,
            account_no=account_no,
            from_date=from_date,
            to_date=to_date,
        )
        return format_transaction_history(history, limit, account_no)
    if action == "card_list":
        return mb.getCardList()
    if action == "saving_list":
        return mb.getSavingList()
    if action == "loan_list":
        return mb.getLoanList()
    if action == "bank_list":
        return mb.getBankList()
    if action == "saved_beneficiary":
        return mb.getSavedBeneficiary()
    if action == "account_name":
        account_no = require_text(body, "accountNo", "so tai khoan nhan")
        bank_code = require_text(body, "bankCode", "ma ngan hang")
        debit_account = require_text(body, "debitAccount", "tai khoan nguon")
        return mb.getAccountName(accountNo=account_no, bankCode=bank_code, debitAccount=debit_account)
    raise ValueError(f"Action real khong ho tro: {action}")


def prune_transfer_sessions() -> None:
    now = time.time()
    expired = [
        transfer_id
        for transfer_id, session in TRANSFER_SESSIONS.items()
        if now - float(session.get("created_at", now)) > TRANSFER_SESSION_TTL_SECONDS
    ]
    for transfer_id in expired:
        TRANSFER_SESSIONS.pop(transfer_id, None)


def get_transfer_session(transfer_id: str) -> dict[str, Any]:
    prune_transfer_sessions()
    session = TRANSFER_SESSIONS.get(transfer_id)
    if session is None:
        raise ValueError("Khong tim thay phien chuyen tien. Hay bam 'Tao/kiem tra lenh' lai.")
    return session


def transfer_snapshot(ctx: Any) -> dict[str, Any]:
    bank = to_jsonable(getattr(ctx, "bank", None))
    to_account_name = to_jsonable(getattr(ctx, "to_account_name", None))
    return {
        "src_account": getattr(ctx, "src_account", None),
        "dest_account": getattr(ctx, "dest_account", None),
        "bank_code": getattr(ctx, "bank_code", None),
        "amount": getattr(ctx, "amount", None),
        "message": getattr(ctx, "message", None),
        "bank": bank,
        "to_account_name": to_account_name,
        "refNo": getattr(ctx, "refNo", None),
        "has_transaction_authen": getattr(ctx, "transaction_authen", None) is not None,
    }


def mock_transfer(action: str, body: dict[str, Any]) -> dict[str, Any]:
    transfer_id = str(body.get("transfer_id") or f"MOCK-TRF-{uuid.uuid4().hex[:10].upper()}")
    base = {
        "transfer_id": transfer_id,
        "dry_run": bool(body.get("dry_run", True)),
        "src_account": str(body.get("src_account") or "0123456789"),
        "dest_account": str(body.get("dest_account") or "0987654321"),
        "bank_code": str(body.get("bank_code") or "MB").upper(),
        "amount": int(body.get("amount") or 10000),
        "message": str(body.get("message") or "TEST API"),
    }
    if action == "prepare":
        return {
            **base,
            "status": "VERIFIED_MOCK",
            "bank": mock_bank_list()["listBank"][0],
            "to_account_name": mock_account_name(body),
            "verify_response": mock_transfer_verify(body),
        }
    if action == "auth_list":
        return {
            **base,
            "authList": [
                {"code": "SMART_OTP", "name": "Smart OTP", "alias": "smart_otp"},
                {"code": "APPROVE_QR", "name": "Quet QR tren app MB", "alias": "qr"},
            ],
        }
    if action == "qr":
        qr_content = f"TRANID|MOCK-{uuid.uuid4().hex[:12].upper()}"
        return {**base, "qrContent": qr_content, "qrDataUrl": qr_data_url(qr_content)}
    if action == "execute":
        return {
            **base,
            "status": "DRY_RUN_OK",
            "executed": False,
            "note": "Mock/dry-run khong goi lenh chuyen tien that.",
            "response": mock_transfer_verify(body),
        }
    raise ValueError(f"Action transfer mock khong ho tro: {action}")


def mock_transfer_verify(body: dict[str, Any]) -> dict[str, Any]:
    amount = str(body.get("amount") or 10000)
    return {
        "refNo": mock_ref("TRF"),
        "srcAccountNumber": str(body.get("src_account") or "0123456789"),
        "srcAccountCurrency": "VND",
        "srcAccountType": "ACCOUNT",
        "srcAccountName": "NGUYEN VAN A",
        "srcAccountAlias": "Tai khoan thanh toan",
        "benAccountNumber": str(body.get("dest_account") or "0987654321"),
        "benAccountName": "NGUYEN VAN B",
        "benBankName": "Ngan hang TMCP Quan Doi",
        "benBankCd": str(body.get("bank_code") or "MB").upper(),
        "amount": amount,
        "message": str(body.get("message") or "TEST API"),
        "chargeCode": "SHA",
        "fee": "0",
        "transferType": "FAST",
        "ftId": None,
        "vat": "0",
        "totalFee": "0",
        "authenType": "SMART_OTP",
        "addInfo": {"authenType": "SMART_OTP", "authenTypeFinal": "SMART_OTP"},
        "riskCode": None,
        "riskMessage": None,
        "beanResponse": None,
        "posMid": None,
    }


def real_transfer(action: str, body: dict[str, Any]) -> dict[str, Any]:
    prune_transfer_sessions()
    if action == "prepare":
        mb = make_client(body)
        src_account = require_text(body, "src_account", "tai khoan nguon")
        dest_account = require_text(body, "dest_account", "tai khoan nhan")
        bank_code = require_text(body, "bank_code", "ma ngan hang").upper()
        amount = read_int(body, "amount", default=10000, minimum=1000, maximum=999_999_999_999)
        message = str(body.get("message") or "TEST API").strip()[:140]
        ctx = make_transfer_context(
            mb,
            src_account=src_account,
            dest_account=dest_account,
            bank_code=bank_code,
            amount=amount,
            message=message,
        )
        transfer_id = f"TRF-{uuid.uuid4().hex[:16].upper()}"
        TRANSFER_SESSIONS[transfer_id] = {
            "created_at": time.time(),
            "context": ctx,
            "auth_list": [],
        }
        return {
            "transfer_id": transfer_id,
            "status": "VERIFIED_REAL_NOT_EXECUTED",
            "snapshot": transfer_snapshot(ctx),
            "ttl_seconds": TRANSFER_SESSION_TTL_SECONDS,
        }

    transfer_id = require_text(body, "transfer_id", "ma phien chuyen tien")
    session = get_transfer_session(transfer_id)
    ctx = session["context"]

    if action == "auth_list":
        auth_response = ctx.get_auth_list()
        auth_list = auth_response.authList
        session["auth_list"] = auth_list
        return {
            "transfer_id": transfer_id,
            "authList": to_jsonable(auth_list),
            "snapshot": transfer_snapshot(ctx),
        }

    if action == "qr":
        qr_content = ctx.get_qr_code()
        return {
            "transfer_id": transfer_id,
            "qrContent": qr_content,
            "qrDataUrl": qr_data_url(qr_content),
            "snapshot": transfer_snapshot(ctx),
            "next_steps": [
                "Mo app MB va quet QR nay neu phuong thuc xac thuc yeu cau QR/D-OTP.",
                "Nhap ma OTP/D-OTP sinh ra cho dung giao dich nay.",
                "Nhap OK roi bam Thuc hien.",
            ],
        }

    if action == "execute":
        confirm_text = str(body.get("confirm_text") or "").strip()
        wants_real_transfer = confirm_text.upper() == "OK"
        if bool(body.get("dry_run", True)) and not wants_real_transfer:
            return {
                "transfer_id": transfer_id,
                "status": "DRY_RUN_OK",
                "executed": False,
                "snapshot": transfer_snapshot(ctx),
                "note": "Dry-run: khong goi endpoint make-transfer. Nhap OK o o xac nhan de chuyen that.",
                "next_steps": [
                    "Bam Lay phuong thuc neu chua co danh sach xac thuc.",
                    "Bam Tao QR/Auth truoc khi chuyen that.",
                    "Nhap OTP va OK, sau do bam Thuc hien.",
                ],
            }
        if not wants_real_transfer:
            raise ValueError("Nhap OK de xac nhan chuyen tien that.")
        otp = require_text(body, "otp", "OTP/ma xac thuc")
        if getattr(ctx, "transaction_authen", None) is None:
            raise ValueError("Hay bam Tao QR/Auth truoc khi gui lenh chuyen tien that.")
        auth_code = str(body.get("auth_code") or "").strip()
        auth_item = find_auth_item(session, auth_code, body.get("auth_type"))
        transfer_response = ctx.transfer(otp=otp, auth_type=auth_item)
        TRANSFER_SESSIONS.pop(transfer_id, None)
        return {
            "transfer_id": transfer_id,
            "executed": True,
            "response": transfer_response,
        }

    raise ValueError(f"Action transfer real khong ho tro: {action}")


def find_auth_item(session: dict[str, Any], auth_code: str, auth_type: Any) -> AuthListItem:
    auth_list = session.get("auth_list") or []
    for item in auth_list:
        item_code = getattr(item, "code", "")
        item_alias = getattr(item, "alias", "")
        if auth_code and auth_code in {item_code, item_alias}:
            return item
    if isinstance(auth_type, dict):
        return AuthListItem.model_validate(auth_type, strict=True)
    raise ValueError("Chua chon phuong thuc xac thuc. Hay bam 'Lay phuong thuc' va chon mot muc.")


def classify_error(exc: Exception) -> tuple[int, dict[str, Any]]:
    if isinstance(exc, MBBankAPIError):
        error = {
            "type": "MBBankAPIError",
            "code": exc.code,
            "message": exc.message,
        }
        if exc.code == "GW18":
            error["message_vi"] = (
                "MB tra ve GW18 o buoc dang nhap. Hay kiem tra lai ten dang nhap Internet Banking/app MB "
                "(khong phai so tai khoan), mat khau, va tinh trang khoa tai khoan."
            )
            error["suggestions"] = [
                "Thu dang nhap truc tiep tren https://online.mbbank.com.vn/pl/login?returnUrl=%2F bang dung thong tin nay.",
                "Neu web/app MB cung bao loi, dung Quen mat khau hoac lien he MB de mo khoa.",
                "Khong thu sai qua nhieu lan vi co the lam khoa tai khoan.",
            ]
        elif exc.code == "GW283":
            error["message_vi"] = "Captcha sai. Tang so lan thu captcha hoac thu lai sau vai giay."
        elif exc.code in {"GW21", "GW20"}:
            error["message_vi"] = "Thong tin dang nhap khong hop le. Kiem tra username/password."
        elif exc.code == "GW300":
            error["message_vi"] = (
                "Tai khoan nguon khong thuoc khach hang dang dang nhap. Hay bam Lay TK nguon cua toi "
                "va chon dung acctNo trong danh sach so du."
            )
            error["suggestions"] = [
                "Khong dung so dien thoai, username dang nhap, hoac tai khoan nhan lam TK nguon.",
                "Bam Lay TK nguon cua toi de web tu dien tai khoan nguon hop le.",
                "O Ma ngan hang nhan nhap bankCode, vi du noi bo MB la MB.",
            ]
        elif exc.code == "410":
            error["message_vi"] = (
                "MB tu choi xac thuc giao dich. Ma OTP/D-OTP khong dung, het han, khong khop phuong thuc, "
                "hoac ban chua quet QR/Auth cho dung giao dich."
            )
            error["suggestions"] = [
                "Bam Tao QR/Auth lai, quet QR moi trong app MB neu phuong thuc yeu cau.",
                "Chon dung phuong thuc trong danh sach Lay phuong thuc.",
                "Nhap dung ma OTP/D-OTP vua sinh ra, khong dung lai ma cu.",
                "Neu da thu sai, tao phien chuyen tien moi de lay QR/Auth moi.",
            ]
        return HTTPStatus.BAD_GATEWAY, error
    if isinstance(exc, CryptoVerifyError):
        return HTTPStatus.BAD_GATEWAY, {
            "type": "CryptoVerifyError",
            "message": str(exc),
            "content_type": exc.content_type,
        }
    if isinstance(exc, (CapchaError, BankNotFoundError, MBBankError)):
        return HTTPStatus.BAD_GATEWAY, {"type": exc.__class__.__name__, "message": str(exc)}
    if isinstance(exc, (requests.exceptions.Timeout,) + _CFFI_TIMEOUT_EXC):
        region = os.environ.get("VERCEL_REGION") or "local"
        proxy_set = bool(configured_mbbank_proxy())
        return HTTPStatus.GATEWAY_TIMEOUT, {
            "type": exc.__class__.__name__,
            "message": str(exc),
            "message_vi": (
                f"Ket noi toi online.mbbank.com.vn bi qua thoi gian (region={region}, proxy={'on' if proxy_set else 'off'}). "
                "Akamai/MBBank dang chan IP cloud datacenter. Hay nhap Proxy IP Viet Nam trong form hoac dat env MBBANK_PROXY tren Vercel."
            ),
            "http_client": "curl_cffi:chrome" if cffi_requests is not None else "requests",
            "vercel_region": region,
            "proxy_configured": proxy_set,
        }
    if isinstance(exc, (requests.exceptions.RequestException,) + _CFFI_REQUEST_EXC):
        return HTTPStatus.BAD_GATEWAY, {
            "type": exc.__class__.__name__,
            "message": str(exc),
            "message_vi": "Loi mang khi ket noi toi MBBank. Kiem tra lai MBBANK_PROXY hoac thu lai sau.",
            "http_client": "curl_cffi:chrome" if cffi_requests is not None else "requests",
            "vercel_region": os.environ.get("VERCEL_REGION") or "local",
            "proxy_configured": bool(configured_mbbank_proxy()),
        }
    if isinstance(exc, ForbiddenError):
        return HTTPStatus.FORBIDDEN, {"type": "Forbidden", "message": str(exc)}
    if isinstance(exc, PermissionError):
        return HTTPStatus.UNAUTHORIZED, {"type": "Unauthorized", "message": str(exc)}
    if isinstance(exc, PyMongoError):
        return HTTPStatus.BAD_GATEWAY, {
            "type": exc.__class__.__name__,
            "message": "Loi ket noi/ghi MongoDB.",
            "detail": str(exc),
        }
    if isinstance(exc, ValueError):
        return HTTPStatus.BAD_REQUEST, {"type": "ValidationError", "message": str(exc)}
    return HTTPStatus.INTERNAL_SERVER_ERROR, {
        "type": exc.__class__.__name__,
        "message": str(exc),
        "traceback": traceback.format_exc(limit=5),
    }


class ApiHandler(BaseHTTPRequestHandler):
    server_version = "MBBankWebTest/1.0"

    def log_message(self, format: str, *args: Any) -> None:
        message = format % args
        message = TOKEN_LOG_RE.sub(r"\1***", message)
        sys.stderr.write("%s - - [%s] %s\n" % (self.address_string(), self.log_date_time_string(), message))

    def send_json(
        self,
        status: int,
        payload: dict[str, Any],
        *,
        compact: bool = False,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        if compact:
            raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        else:
            raw = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(raw)

    def require_api_key(self) -> bool:
        expected = configured_api_key()
        if not expected:
            return True
        provided = self.headers.get("X-API-Key", "").strip()
        if provided == expected:
            return True
        self.send_json(
            HTTPStatus.UNAUTHORIZED,
            response_payload(
                ok=False,
                action="auth",
                mode="local",
                error={
                    "type": "Unauthorized",
                    "message": "Thieu hoac sai X-API-Key.",
                },
            ),
        )
        return False

    def read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or "0")
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError as exc:
            raise ValueError(f"JSON khong hop le: {exc}") from exc
        if not isinstance(parsed, dict):
            raise ValueError("Request body phai la JSON object.")
        return parsed

    def send_disabled_endpoint(self, action: str, mode: str = "disabled") -> None:
        self.send_json(
            HTTPStatus.GONE,
            response_payload(
                ok=False,
                action=action,
                mode=mode,
                error={
                    "type": "EndpointDisabled",
                    "message": "Endpoint nay da bi tat trong ban GitHub/Vercel nay. Chi giu luong Telegram API, luu phien va API doc du lieu.",
                },
            ),
        )

    def handle_read_action(self, parsed: Any, body: dict[str, Any]) -> None:
        cache_token = token_from_request(parsed, body, self.headers)
        body, token_info = apply_token_session(parsed, body, self.headers)
        if token_info is None:
            require_admin_telegram_user(parsed, body, self.headers)
        mode = str(body.get("mode") or "real").lower()
        if mode != "real":
            raise ForbiddenError("Che do free/mock da bi tat. Chi ho tro che do that danh cho Admin.")
        action = API_ROUTE_ACTIONS.get(parsed.path) or require_text(body, "action", "action")
        history_cache: dict[str, Any] | None = None
        history_cache_seconds = configured_history_cache_seconds()
        history_limit = read_int(body, "limit", default=20, minimum=1, maximum=50)
        history_days = read_int(body, "days", default=30, minimum=1, maximum=90)
        history_account = account_number_from_body(body)
        if (
            action == "transaction_history"
            and mode == "real"
            and cache_token
            and history_cache_seconds > 0
            and not cache_bypass_requested(body)
        ):
            history_cache = read_history_cache(
                cache_token,
                account_no=history_account,
                limit=history_limit,
                days=history_days,
            )
            if history_cache is not None:
                meta: dict[str, Any] = {
                    "endpoint": parsed.path,
                    "token_used": token_info is not None,
                    "cache": "hit",
                    "available_endpoints": READ_ONLY_ENDPOINTS,
                }
                if token_info:
                    meta["session"] = token_info
                self.send_json(
                    HTTPStatus.OK,
                    response_payload(ok=True, action=action, mode=mode, data=history_cache, meta=meta),
                    extra_headers={
                        "X-MBBank-Cache": "HIT",
                        "X-MBBank-Cache-Seconds": str(history_cache_seconds),
                    },
                )
                return

        data = real_action(action, body)
        if (
            action == "transaction_history"
            and mode == "real"
            and cache_token
            and history_cache_seconds > 0
        ):
            write_history_cache(
                cache_token,
                account_no=history_account,
                limit=history_limit,
                days=history_days,
                data=data,
                cache_seconds=history_cache_seconds,
            )
        meta: dict[str, Any] = {
            "endpoint": parsed.path,
            "token_used": token_info is not None,
            "available_endpoints": READ_ONLY_ENDPOINTS,
        }
        extra_headers: dict[str, str] = {}
        if action == "transaction_history" and mode == "real" and cache_token:
            cache_state = (
                "bypass"
                if cache_bypass_requested(body)
                else "miss"
                if history_cache_seconds > 0
                else "disabled"
            )
            meta["cache"] = cache_state
            extra_headers = {
                "X-MBBank-Cache": cache_state.upper(),
                "X-MBBank-Cache-Seconds": str(history_cache_seconds),
            }
        if token_info:
            meta["session"] = token_info
        self.send_json(
            HTTPStatus.OK,
            response_payload(
                ok=True,
                action=action,
                mode=mode,
                data=data,
                meta=meta,
            ),
            extra_headers=extra_headers,
        )

    def handle_direct_history(self, parsed: Any) -> None:
        prefix = "/historyapimbb/"
        token = unquote(parsed.path[len(prefix) :]).strip("/")
        if not token:
            raise ValueError("Thieu token trong duong dan /historyapimbb/<token>.")
        body = request_body_from_query(parsed)
        body["token"] = token
        body.setdefault("limit", "20")
        body, token_info = apply_token_session(parsed, body, self.headers)
        if token_info is None:
            raise ValueError("Token khong hop le hoac khong tim thay phien MB da luu.")
        mode = str(body.get("mode") or "real").lower()
        if mode != "real":
            raise ForbiddenError("Che do free/mock da bi tat.")
        limit = read_int(body, "limit", default=20, minimum=1, maximum=50)
        days = read_int(body, "days", default=30, minimum=1, maximum=90)
        account_no = account_number_from_body(body)
        cache_seconds = read_int(
            body,
            "cache_seconds",
            default=configured_history_cache_seconds(),
            minimum=0,
            maximum=300,
        )
        compact_response = compact_response_requested(body)
        if mode == "real" and cache_seconds > 0 and not cache_bypass_requested(body):
            cached = read_history_cache(token, account_no=account_no, limit=limit, days=days)
            if cached is not None:
                self.send_json(
                    HTTPStatus.OK,
                    cached,
                    compact=compact_response,
                    extra_headers={"X-MBBank-Cache": "HIT", "X-MBBank-Cache-Seconds": str(cache_seconds)},
                )
                return
        data = real_action("transaction_history", body)
        if mode == "real":
            write_history_cache(
                token,
                account_no=account_no,
                limit=limit,
                days=days,
                data=data,
                cache_seconds=cache_seconds,
            )
        self.send_json(
            HTTPStatus.OK,
            data,
            compact=compact_response,
            extra_headers={
                "X-MBBank-Cache": "BYPASS" if cache_bypass_requested(body) else "MISS",
                "X-MBBank-Cache-Seconds": str(cache_seconds),
            },
        )

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path.startswith("/api/") and not self.require_api_key():
            return
        if parsed.path.startswith("/historyapimbb/"):
            try:
                self.handle_direct_history(parsed)
            except Exception as exc:
                status, error = classify_error(exc)
                self.send_json(status, response_payload(ok=False, action="historyapimbb", mode="unknown", error=error))
            return
        if parsed.path == "/api/health":
            self.send_json(
                HTTPStatus.OK,
                response_payload(
                    ok=True,
                    action="health",
                    mode="admin_only",
                    data={
                        "service": "MBBank Private Admin Gateway",
                        "version": "3.0",
                        "python": sys.version.split()[0],
                        "mbbank_lib": getattr(mbbank, "__version__", "unknown"),
                        "access_policy": "admin_only",
                        "free_access": False,
                        "auth_method": "telegram_api_only",
                        "token_mode": "short_28_char" if session_storage_enabled() else "stateless",
                        "storage_backend": session_storage_backend(),
                        "secret_configured": secret_is_configured(),
                        "mongo_enabled": mongo_enabled(),
                        "blob_enabled": blob_storage_enabled(),
                        "mongo_db": configured_mongo_db_name() if mongo_enabled() else None,
                        "vercel_region": os.environ.get("VERCEL_REGION") or "local",
                        "mbbank_http_client": "curl_cffi:chrome" if cffi_requests is not None else "requests",
                        "mbbank_proxy_configured": bool(configured_mbbank_proxy()),
                        "history_cache_seconds": configured_history_cache_seconds(),
                        "telegram_auth": {
                            **get_telegram_bot_config(),
                            "adminOnly": True,
                            "manual_login": False,
                        },
                        "supported_banks": SUPPORTED_BANKS,
                        "endpoints": READ_ONLY_ENDPOINTS,
                        "disabled_endpoints": ["/api/test", "/api/auth/telegram/qr/*", "/api/transfer", "/api/webhook-poller/*"],
                    },
                ),
            )
            return
        if parsed.path == "/api/auth/config":
            bot_config = get_telegram_bot_config()
            self.send_json(
                HTTPStatus.OK,
                response_payload(
                    ok=True,
                    action="auth.config",
                    mode="admin_only",
                    data={
                        "adminOnly": True,
                        "freeAccess": False,
                        "authMethod": "telegram_api_only",
                        "mongo_enabled": mongo_enabled(),
                        "manual_login": False,
                        **bot_config,
                    },
                ),
            )
            return
        if parsed.path.startswith("/api/auth/telegram/qr/status/"):
            self.send_disabled_endpoint("auth.telegram_qr.disabled")
            return
        if parsed.path == "/api/mbbank/ping":
            try:
                body = request_body_from_query(parsed)
                require_admin_telegram_user(parsed, body, self.headers)
                result = probe_mbbank_connectivity(
                    proxy=str(body.get("proxy") or "").strip(),
                    timeout=read_float(body, "timeout", default=8.0, minimum=2.0, maximum=25.0),
                )
                self.send_json(
                    HTTPStatus.OK if result.get("reachable") else HTTPStatus.GATEWAY_TIMEOUT,
                    response_payload(ok=bool(result.get("reachable")), action="mbbank.ping", mode="real", data=result),
                )
            except Exception as exc:
                status, error = classify_error(exc)
                self.send_json(status, response_payload(ok=False, action="mbbank.ping", mode="real", error=error))
            return
        if parsed.path == "/api/auth/me":
            try:
                body = request_body_from_query(parsed)
                user = require_telegram_user(parsed, body, self.headers)
                self.send_json(
                    HTTPStatus.OK,
                    response_payload(ok=True, action="auth.me", mode="telegram", data={"user": sanitize_telegram_user(user)}),
                )
            except Exception as exc:
                status, error = classify_error(exc)
                self.send_json(status, response_payload(ok=False, action="auth.me", mode="telegram", error=error))
            return
        if parsed.path == "/api/sessions":
            try:
                body = request_body_from_query(parsed)
                user = require_admin_telegram_user(parsed, body, self.headers)
                sessions = list_mbbank_sessions(user, include_token=True) if session_storage_enabled() else []
                self.send_json(
                    HTTPStatus.OK,
                    response_payload(
                        ok=True,
                        action="sessions.list",
                        mode="telegram",
                        data={"user": sanitize_telegram_user(user), "sessions": sessions},
                    ),
                )
            except Exception as exc:
                status, error = classify_error(exc)
                self.send_json(status, response_payload(ok=False, action="sessions.list", mode="telegram", error=error))
            return
        if parsed.path == "/api/session/info":
            try:
                body = request_body_from_query(parsed)
                _, token_info = apply_token_session(parsed, body, self.headers)
                if token_info is None:
                    raise ValueError("Thieu token de xem thong tin phien.")
                self.send_json(
                    HTTPStatus.OK,
                    response_payload(ok=True, action="session.info", mode="real", data=token_info),
                )
            except Exception as exc:
                status, error = classify_error(exc)
                self.send_json(status, response_payload(ok=False, action="session.info", mode="unknown", error=error))
            return
        if parsed.path == "/api/transfer" or parsed.path.startswith("/api/webhook-poller/"):
            self.send_disabled_endpoint("disabled")
            return
        if parsed.path == "/api/test":
            self.send_disabled_endpoint("test.disabled")
            return
        if parsed.path in API_ROUTE_ACTIONS:
            try:
                self.handle_read_action(parsed, request_body_from_query(parsed))
            except Exception as exc:
                status, error = classify_error(exc)
                self.send_json(status, response_payload(ok=False, action="read", mode="unknown", error=error))
            return
        self.serve_static(parsed.path)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path.startswith("/api/") and not self.require_api_key():
            return
        try:
            body = self.read_json_body()
            for key, value in query_params(parsed).items():
                body.setdefault(key, value)
            mode = str(body.get("mode") or "real").lower()
            if parsed.path == "/api/auth/telegram":
                data = create_verified_telegram_session(body)
                self.send_json(HTTPStatus.OK, response_payload(ok=True, action="auth.telegram", mode="telegram", data=data))
                return
            if parsed.path == "/api/auth/telegram/qr/create":
                self.send_disabled_endpoint("auth.telegram_qr.disabled")
                return
            if parsed.path == "/api/auth/me":
                user = require_telegram_user(parsed, body, self.headers)
                self.send_json(
                    HTTPStatus.OK,
                    response_payload(ok=True, action="auth.me", mode="telegram", data={"user": sanitize_telegram_user(user)}),
                )
                return
            if parsed.path == "/api/auth/logout":
                user = require_admin_telegram_user(parsed, body, self.headers)
                if mongo_enabled():
                    ensure_mongo_indexes()
                    get_mongo_db().telegram_users.update_one(
                        {"telegramId": str(user.get("telegramId"))},
                        {"$set": {"sessionTokenHash": "", "lastSeen": mongo_now()}},
                    )
                self.send_json(HTTPStatus.OK, response_payload(ok=True, action="auth.logout", mode="telegram", data={"logged_out": True}))
                return
            if parsed.path == "/api/sessions":
                user = require_admin_telegram_user(parsed, body, self.headers)
                sessions = list_mbbank_sessions(user, include_token=True) if session_storage_enabled() else []
                self.send_json(
                    HTTPStatus.OK,
                    response_payload(
                        ok=True,
                        action="sessions.list",
                        mode="telegram",
                        data={"user": sanitize_telegram_user(user), "sessions": sessions},
                    ),
                )
                return
            if parsed.path == "/api/session/revoke":
                user = require_admin_telegram_user(parsed, body, self.headers)
                session_id = require_text(body, "session_id", "session_id")
                data = revoke_mbbank_session(user, session_id)
                self.send_json(HTTPStatus.OK, response_payload(ok=True, action="session.revoke", mode="telegram", data=data))
                return
            if parsed.path == "/api/session":
                telegram_user = require_admin_telegram_user(parsed, body, self.headers)
                data = create_session_token(body, telegram_user=telegram_user)
                self.send_json(HTTPStatus.OK, response_payload(ok=True, action="session.create", mode=mode, data=data))
                return
            if parsed.path == "/api/session/info":
                _, token_info = apply_token_session(parsed, body, self.headers)
                if token_info is None:
                    raise ValueError("Thieu token de xem thong tin phien.")
                self.send_json(
                    HTTPStatus.OK,
                    response_payload(ok=True, action="session.info", mode="real", data=token_info),
                )
                return
            if parsed.path == "/api/transfer" or parsed.path.startswith("/api/webhook-poller/"):
                self.send_disabled_endpoint("disabled", mode=mode)
                return
            if parsed.path == "/api/test":
                self.send_disabled_endpoint("test.disabled")
                return
            if parsed.path in API_ROUTE_ACTIONS:
                self.handle_read_action(parsed, body)
                return
            self.send_json(
                HTTPStatus.NOT_FOUND,
                response_payload(
                    ok=False,
                    action="unknown",
                    mode=mode,
                    error={"type": "NotFound", "message": f"Khong co endpoint {parsed.path}"},
                ),
            )
        except Exception as exc:
            mode = "unknown"
            action = "unknown"
            try:
                mode = str(locals().get("body", {}).get("mode") or "unknown")
                action = str(locals().get("body", {}).get("action") or "unknown")
            except Exception:
                pass
            status, error = classify_error(exc)
            self.send_json(status, response_payload(ok=False, action=action, mode=mode, error=error))

    def serve_static(self, request_path: str) -> None:
        if request_path in {"", "/"}:
            relative = "index.html"
        else:
            relative = unquote(request_path.lstrip("/"))
        target = (WEB_DIR / relative).resolve()
        try:
            target.relative_to(WEB_DIR)
        except ValueError:
            self.send_error(HTTPStatus.FORBIDDEN)
            return
        if not target.exists() or not target.is_file():
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        content_type = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        raw = target.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)


def main() -> None:
    parser = argparse.ArgumentParser(description="Chay web local quan ly phien MBBank API.")
    parser.add_argument("--host", default="127.0.0.1", help="Host bind, mac dinh 127.0.0.1")
    parser.add_argument("--port", type=int, default=8000, help="Port web local, mac dinh 8000")
    args = parser.parse_args()

    httpd = ThreadingHTTPServer((args.host, args.port), ApiHandler)
    print(f"MBBank API Web Test dang chay: http://{args.host}:{args.port}")
    print("Nhan Ctrl+C de dung server.")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
