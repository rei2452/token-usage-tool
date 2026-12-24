from __future__ import annotations

import http.client
import io
import json
import re
import socket
import threading
import time
import unittest
from contextlib import redirect_stderr
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any
from unittest import mock

import support
from tokenusage import __main__ as command
from tokenusage.collect import CollectResult
from tokenusage.readers.claude_code import ClaudeCodeReader
from tokenusage.report import SUPPORTED_TOOLS
from tokenusage.server import ADDRESS, PAGES, WEB, UsageServer, UsageService
from tokenusage.store import Store

NOW = support.jst("2026-12-23T12:30:00")


class ServerTest(support.TempDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.log = support.write(
            self.tmp / "projects" / "p" / "s.jsonl",
            support.dump(
                support.claude_row(at="2026-12-23T03:00:00.000Z", input_tokens=10, output_tokens=5)
            ),
        )
        clock = mock.patch("tokenusage.server.datetime")
        clock.start().now.return_value = NOW
        self.addCleanup(clock.stop)
        self.pricing = support.write(self.tmp / "pricing.json", support.PRICING_PATH.read_bytes())
        reader = ClaudeCodeReader(self.tmp / "projects")
        store = Store(self.tmp / "usage.db")
        self.server = UsageServer(0, UsageService(store, self.pricing, [reader]))
        self.port = int(self.server.server_address[1])
        thread = threading.Thread(target=self.server.serve_forever, args=(0.01,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def get(self, path: str, host: str | None = "localhost") -> tuple[int, bytes, Any]:
        connection = http.client.HTTPConnection(ADDRESS, self.port, timeout=10)
        try:
            connection.putrequest("GET", path, skip_host=True)
            if host is not None:
                connection.putheader("Host", host)
            connection.endheaders()
            response = connection.getresponse()
            return response.status, response.read(), response.headers
        finally:
            connection.close()

    def usage(self, period: str = "24h") -> dict[str, Any]:
        status, body, _ = self.get(f"/api/usage?period={period}")
        self.assertEqual(status, 200)
        data: dict[str, Any] = json.loads(body)
        return data

    def test_usage_has_totals_for_every_period(self) -> None:
        for period, count in (("24h", 24), ("7d", 7), ("30d", 30), ("all", 1)):
            with self.subTest(period):
                data = self.usage(period)
                self.assertEqual(data["period"], period)
                self.assertEqual(data["totals"]["tokens"], 15)
                self.assertEqual(data["totals"]["sessions"], 1)
                self.assertEqual(len(data["times"]), count)
                self.assertEqual(sum(t["tokens"] for t in data["times"]), 15)
                self.assertEqual(data["files_failed"], 0)

    def test_default_period_is_24_hours(self) -> None:
        self.assertEqual(json.loads(self.get("/api/usage")[1])["period"], "24h")

    def test_new_records_appear_on_next_request(self) -> None:
        self.usage()
        row = support.claude_row("msg_2", at="2026-12-23T03:10:00.000Z", output_tokens=7)
        support.append(self.log, support.dump(row))
        self.assertEqual(self.usage()["totals"]["tokens"], 22)

    def test_unreadable_files_are_counted(self) -> None:
        gone = self.tmp / "projects" / "gone.jsonl"
        with mock.patch.object(ClaudeCodeReader, "files", return_value=[self.log, gone]):
            data = self.usage()
        self.assertEqual((data["files_failed"], data["totals"]["tokens"]), (1, 15))

    def test_broken_lines_are_reported_on_every_request(self) -> None:
        def claude_code() -> tuple[str, int]:
            tool = self.usage()["tools"][0]
            return tool["status"], tool["broken_lines"]

        self.assertEqual(claude_code(), ("ok", 0))
        odd = support.claude_row("odd", at="2026-12-23T03:10:00.000Z", output_tokens="7")
        support.append(self.log, support.dump(odd))
        self.assertEqual([claude_code() for _ in range(2)], [("ok", 1), ("ok", 1)])

    def test_tool_with_only_broken_lines_is_not_shown_as_no_records(self) -> None:
        support.write(self.log, support.dump(support.claude_row(output_tokens="5")))
        tool = self.usage("all")["tools"][0]
        self.assertEqual((tool["status"], tool["broken_lines"]), ("unreadable", 1))

    def test_requests_are_processed_one_at_a_time(self) -> None:
        running = 0
        most = 0

        def slow_collect(*_: object) -> CollectResult:
            nonlocal running, most
            running += 1
            most = max(most, running)
            time.sleep(0.05)
            running -= 1
            return CollectResult()

        with mock.patch("tokenusage.server.collect", slow_collect):
            usage = self.server.service.usage
            threads = [threading.Thread(target=usage, args=("24h",)) for _ in range(4)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        self.assertEqual(most, 1)

    def test_conversation_text_and_folders_are_not_returned(self) -> None:
        self.assertNotIn(b"SECRET", self.get("/api/usage?period=all")[1])

    def test_only_local_host_names_are_accepted(self) -> None:
        for good in ("localhost", "LOCALHOST", "127.0.0.1"):
            for host in (good, f"{good}:{self.port}"):
                with self.subTest(host):
                    self.assertEqual(self.get("/api/health", host)[0], 200)
        bad: tuple[str | None, ...] = (
            "evil.example",
            "localhost.evil.example",
            "127.0.0.1.evil.example",
            "evil@localhost",
            "localhost:80:80",
            "",
            None,
        )
        for bad_host in bad:
            for path in ("/", "/api/usage", "/api/health"):
                with self.subTest(host=bad_host, path=path):
                    status, body, _ = self.get(path, bad_host)
                    self.assertEqual(status, 403)
                    self.assertNotIn(b"tokens", body)

    def test_unknown_period_and_path_are_rejected(self) -> None:
        self.assertEqual(self.get("/api/usage?period=1y")[0], 400)
        for path in ("/server.py", "/../server.py", "/..%2fserver.py", "/web/app.js"):
            with self.subTest(path):
                self.assertEqual(self.get(path)[0], 404)

    def test_pages_allow_only_own_scripts(self) -> None:
        for path, (name, content_type) in PAGES.items():
            with self.subTest(path):
                status, body, headers = self.get(path)
                self.assertEqual((status, body), (200, (WEB / name).read_bytes()))
                self.assertEqual(headers["Content-Type"], content_type)
                self.assertIn("script-src 'self';", headers["Content-Security-Policy"])

    def test_failure_does_not_reveal_details(self) -> None:
        self.pricing.write_text("broken", encoding="utf-8")
        with self.assertLogs("tokenusage.server", "ERROR"):
            status, body, _ = self.get("/api/usage")
        self.assertEqual(status, 500)
        self.assertNotIn("pricing", body.decode())

    def test_only_real_errors_are_printed(self) -> None:
        for error, printed in ((ConnectionAbortedError(), False), (ValueError("x"), True)):
            with self.subTest(type(error).__name__), redirect_stderr(io.StringIO()) as output:
                try:
                    raise error
                except Exception:
                    self.server.handle_error(None, (ADDRESS, 1))
                self.assertEqual(bool(output.getvalue()), printed)

    def test_listens_only_on_this_pc_and_never_shares_the_port(self) -> None:
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        with self.assertRaises(OSError):
            UsageServer(self.port, self.server.service)

    def test_second_start_only_opens_the_browser(self) -> None:
        self.assertTrue(command.is_running(self.port))
        with (
            mock.patch("sys.argv", ["tokenusage", "--port", str(self.port)]),
            mock.patch("webbrowser.open") as opened,
            mock.patch.object(command, "UsageServer") as started,
            mock.patch("builtins.print"),
        ):
            self.assertEqual(command.main(), 0)
        opened.assert_called_once_with(f"http://127.0.0.1:{self.port}/")
        started.assert_not_called()


class OtherAppHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = b'{"app": "other"}'
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:
        pass


class CommandTest(unittest.TestCase):
    def test_other_software_on_the_port_is_not_this_tool(self) -> None:
        with HTTPServer((ADDRESS, 0), OtherAppHandler) as other:
            thread = threading.Thread(target=other.handle_request)
            thread.start()
            self.assertFalse(command.is_running(int(other.server_address[1])))
            thread.join()

    def test_nothing_listening_is_not_running(self) -> None:
        with socket.socket() as free:
            free.bind((ADDRESS, 0))
            self.assertFalse(command.is_running(free.getsockname()[1]))


class ScreenRuleTest(unittest.TestCase):
    def test_screen_never_builds_html_from_text(self) -> None:
        script = (WEB / "app.js").read_text(encoding="utf-8")
        for word in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
            self.assertNotIn(word, script)

    def test_every_supported_tool_has_a_reader(self) -> None:
        tools = [reader.tool for reader in command.default_readers()]
        self.assertEqual(sorted(tools), sorted(SUPPORTED_TOOLS))

    def test_every_file_the_screen_needs_is_served(self) -> None:
        html = (WEB / "index.html").read_text(encoding="utf-8")
        needed = set(re.findall(r'(?:href|src)="([^"]+)"', html))
        self.assertLessEqual(needed, set(PAGES))
        # 指定がないと、ブラウザが /favicon.ico を探して失敗を記録する
        self.assertIn('<link rel="icon"', html)

    def test_screen_uses_no_outside_address(self) -> None:
        for name, _ in PAGES.values():
            text = (WEB / name).read_text(encoding="utf-8")
            # SVG を作るための名前。通信はしない
            text = text.replace("http://www.w3.org/2000/svg", "")
            self.assertNotRegex(text, r"https?://|//cdn|@import")
