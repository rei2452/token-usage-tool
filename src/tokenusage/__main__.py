"""サーバーを動かし、ブラウザで画面を開く。"""

from __future__ import annotations

import argparse
import http.client
import json
import logging
import sys
import webbrowser
from pathlib import Path

from tokenusage.readers.base import Reader
from tokenusage.readers.claude_code import ClaudeCodeReader
from tokenusage.readers.codex import CodexReader
from tokenusage.server import ADDRESS, APP_ID, UsageServer, UsageService
from tokenusage.store import Store

ROOT = Path(__file__).resolve().parents[2]
PORT = 47830


def default_readers() -> list[Reader]:
    """画面で「対応済み」と出すツールの読み取り役。"""
    return [ClaudeCodeReader(), CodexReader()]


def is_running(port: int) -> bool:
    """このツールがすでに動いているか。同じポートを使う別のソフトとは区別する。"""
    connection = http.client.HTTPConnection(ADDRESS, port, timeout=2)
    try:
        connection.request("GET", "/api/health")
        data = json.loads(connection.getresponse().read(1000))
    except (OSError, http.client.HTTPException, ValueError):
        return False
    finally:
        connection.close()
    return isinstance(data, dict) and data.get("app") == APP_ID


def main() -> int:
    parser = argparse.ArgumentParser(prog="tokenusage")
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--no-browser", action="store_true", help="ブラウザを開かない")
    options = parser.parse_args()
    logging.basicConfig(format="%(asctime)s %(message)s")

    url = f"http://{ADDRESS}:{options.port}/"
    if is_running(options.port):
        print(f"すでに動いています: {url}", flush=True)
        if not options.no_browser:
            webbrowser.open(url)
        return 0
    store = Store(ROOT / "data" / "usage.db")
    service = UsageService(store, ROOT / "config" / "pricing.json", default_readers())
    try:
        server = UsageServer(options.port, service)
    except OSError as error:
        print(f"ポート {options.port} を使えません: {error}", file=sys.stderr)
        return 1
    with server:
        print(f"動いています: {url}\n止めるときは、この画面を閉じてください。", flush=True)
        if not options.no_browser:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("止めました。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
