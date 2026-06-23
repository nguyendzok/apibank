from http import HTTPStatus
from http.server import BaseHTTPRequestHandler
from pathlib import Path
import json
import sys
import traceback

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

try:
    from web_test.server import ApiHandler as _BaseHandler
except Exception as exc:
    STARTUP_ERROR = exc
    STARTUP_TRACEBACK = traceback.format_exc()
    _BaseHandler = BaseHTTPRequestHandler
else:
    STARTUP_ERROR = None
    STARTUP_TRACEBACK = ""


class handler(_BaseHandler):
    def _send_startup_error(self) -> None:
        payload = {
            "ok": False,
            "mode": "vercel",
            "action": "startup",
            "error": {
                "type": type(STARTUP_ERROR).__name__,
                "message": str(STARTUP_ERROR),
                "traceback_tail": STARTUP_TRACEBACK.splitlines()[-18:],
            },
            "hint": "Serverless function loi ngay luc import. Kiem tra dependency/env trong Vercel.",
        }
        raw = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(HTTPStatus.INTERNAL_SERVER_ERROR)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        if STARTUP_ERROR is None:
            return super().do_GET()
        self._send_startup_error()

    def do_POST(self) -> None:
        if STARTUP_ERROR is None:
            return super().do_POST()
        self._send_startup_error()
