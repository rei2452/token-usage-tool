"""画面と集計結果を、この PC の中だけに返すサーバー。"""

from __future__ import annotations

import json
import logging
import re
import sys
import threading
from collections.abc import Sequence
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from tokenusage.collect import collect
from tokenusage.pricing import PriceTable
from tokenusage.readers.base import Reader
from tokenusage.report import PERIODS, build_report
from tokenusage.store import Store

ADDRESS = "127.0.0.1"
APP_ID = "tokenusage"
WEB = Path(__file__).resolve().parent / "web"
# 返してよいファイルはこれだけ。要求された文字列からファイルの場所を組み立てない
PAGES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/icon.svg": ("icon.svg", "image/svg+xml"),
}
ALLOWED_HOST = re.compile(r"(127\.0\.0\.1|localhost)(:\d{1,5})?", re.IGNORECASE)

log = logging.getLogger(__name__)


class UsageService:
    """新しい記録を取り込んでから集計する。同時に来た要求は順番に処理する。"""

    def __init__(self, store: Store, pricing_path: Path, readers: Sequence[Reader]) -> None:
        self._store = store
        self._pricing_path = pricing_path
        self._readers = readers
        self._lock = threading.Lock()

    def usage(self, period: str) -> dict[str, Any]:
        with self._lock:
            result = collect(self._store, self._readers)
            # 単価表を直したら、サーバーを動かし直さなくても反映されるよう毎回読む
            prices = PriceTable.load(self._pricing_path)
            report = build_report(self._store, prices, period, datetime.now().astimezone())
        return {**report, "files_failed": result.files_failed}


class UsageServer(ThreadingHTTPServer):
    daemon_threads = True
    # Windows では True だと、使用中のポートにも二重に割り込めてしまう
    allow_reuse_address = False

    def __init__(self, port: int, service: UsageService) -> None:
        self.service = service
        super().__init__((ADDRESS, port), Handler)

    def handle_error(self, request: Any, client_address: Any) -> None:
        # 期間を続けて切り替えると、画面は前の要求を途中で切る。失敗ではないので出さない
        if not isinstance(sys.exc_info()[1], ConnectionError):
            super().handle_error(request, client_address)


class Handler(BaseHTTPRequestHandler):
    server: UsageServer

    def do_GET(self) -> None:
        # 外部のサイトが名前解決を細工して、この PC の数字を読むのを防ぐ
        if not ALLOWED_HOST.fullmatch(self.headers.get("Host", "")):
            self._send_json({"error": "この宛先では使えません"}, HTTPStatus.FORBIDDEN)
            return
        url = urlsplit(self.path)
        if url.path in PAGES:
            name, content_type = PAGES[url.path]
            self._send((WEB / name).read_bytes(), content_type)
        elif url.path == "/api/health":
            self._send_json({"app": APP_ID})
        elif url.path == "/api/usage":
            self._send_usage(parse_qs(url.query).get("period", [PERIODS[0]])[0])
        else:
            self._send_json({"error": "見つかりません"}, HTTPStatus.NOT_FOUND)

    def _send_usage(self, period: str) -> None:
        if period not in PERIODS:
            self._send_json({"error": "期間が正しくありません"}, HTTPStatus.BAD_REQUEST)
            return
        try:
            usage = self.server.service.usage(period)
        except Exception:
            log.exception("集計に失敗しました")
            error = {"error": "集計に失敗しました。サーバーの画面に理由が出ています"}
            self._send_json(error, HTTPStatus.INTERNAL_SERVER_ERROR)
            return
        self._send_json(usage)

    def _send_json(self, data: dict[str, Any], status: HTTPStatus = HTTPStatus.OK) -> None:
        body = json.dumps(data, ensure_ascii=False).encode()
        self._send(body, "application/json; charset=utf-8", status)

    def _send(self, body: bytes, content_type: str, status: HTTPStatus = HTTPStatus.OK) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
            "img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
        )
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:
        """正常な要求まで1件ずつ画面に出さない。失敗は _send_usage が出す。"""
