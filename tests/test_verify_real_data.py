"""実データの検算の道具（tools/verify_real_data.py）が、見本の記録で正しく合否を出すか。"""

from __future__ import annotations

import io
import os
import sys
from contextlib import redirect_stdout
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest import mock

import support
from support import ROOT, append, claude_row, dump, ms, total_row, write
from tokenusage.store import Store

sys.path.insert(0, str(ROOT / "tools"))

import verify_real_data


class VerifyRealDataTest(support.TempDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.log = self.tmp / "projects" / "D--work" / "session-1.jsonl"
        recent = f"{datetime.now(UTC) - timedelta(hours=1):%Y-%m-%dT%H:%M:%SZ}"  # 4つの期間に入る
        rows = [claude_row(f"msg_{i}", at=recent, output_tokens=5) for i in range(5)]
        rows[1]["message"]["model"] = None
        del rows[2]["message"]["model"]
        rows[3]["message"]["model"] = ["claude-opus-5-6"]
        rows[4]["message"]["model"] = "<synthetic>"  # 応答ではないので、数えない
        write(self.log, dump(*rows))

    def run_tool(self) -> tuple[int, str]:
        output = io.StringIO()
        folder = mock.patch.dict(os.environ, CLAUDE_CONFIG_DIR=str(self.tmp))
        with folder, redirect_stdout(output):
            code = verify_real_data.main()
        return code, output.getvalue()

    def test_unreadable_session_totals_do_not_stop_the_comparison(self) -> None:
        odd = [
            total_row(modelUsage=None),
            total_row(modelUsage={"claude-opus-5-6": {"input": 1}}),
            total_row(totalCostUSD=None),
            total_row(totalCostUSD="?"),
            total_row(sessionId=[]),
            total_row(startTime=10**20),
        ]
        append(self.log, dump(total_row(), *odd, {"type": "other", "timestamp": 5}))
        code, output = self.run_tool()
        self.assertEqual(code, 0, output)
        self.assertEqual(output.count(": 一致"), 4)  # 4つの期間
        self.assertIn("読めない累計の行: 6 件", output)

    def test_unreadable_responses_fail_even_if_both_sides_skip_them(self) -> None:
        append(self.log, b'{"type": "assistant", broken\n')
        code, output = self.run_tool()
        self.assertEqual(code, 1, output)
        self.assertEqual(output.count(": 一致"), 4)

    def test_a_difference_in_either_comparison_fails(self) -> None:
        for matched, different in ((False, []), (True, ["claude-opus-5-6"])):
            with (
                self.subTest(matched=matched),
                mock.patch.object(verify_real_data, "same", return_value=matched),
                mock.patch.object(verify_real_data, "differing_groups", return_value=different),
            ):
                code, output = self.run_tool()
                self.assertEqual(code, 1, output)

    def test_missing_records_are_found(self) -> None:
        with mock.patch.object(Store, "records", return_value=[]):
            code, output = self.run_tool()
        self.assertEqual(code, 1, output)
        self.assertEqual(output.count(": 不一致"), 8)  # 4つの期間の合計と、その内訳

    def test_unrecorded_usage_is_compared(self) -> None:
        append(self.log, dump(total_row(100, 1.5)))
        code, output = self.run_tool()
        self.assertEqual(code, 0, output)
        self.assertIn("目安は検算と同じ {'tokens': 80,", output)  # 応答は 5 トークンが4つ
        self.assertIn("'compared_share': 1.0", output)
        self.assertIn("最初の区間で応答の行の方が多いセッション: 0", output)
        self.assertIn("数え始めた時刻が途中で変わったセッション: 0", output)
        with mock.patch.object(Store, "session_totals", return_value=[]):
            code, output = self.run_tool()
        self.assertEqual(code, 1, output)
        self.assertIn("目安は検算と違う", output)

    def test_totals_that_start_late_or_restart_are_compared(self) -> None:
        now = datetime.now(UTC)

        def response(hours: int) -> dict[str, Any]:  # 5 トークン
            at = f"{now - timedelta(hours=hours):%Y-%m-%dT%H:%M:%SZ}"
            return claude_row(f"msg_{hours}", at=at, output_tokens=5)

        def total(tokens: int, start: int) -> dict[str, Any]:
            return total_row(tokens, startTime=ms(now - timedelta(hours=start)))

        cases = {
            # 最初の累計は数え始める前にあり、最後の累計で数え始めた時刻が変わる。
            # 6時間前と5時間前の応答は比べない：3 + (47 - 5) + (10 - 5)
            "restart": (
                [
                    response(6),
                    total(3, 4),
                    response(5),
                    response(3),
                    total(50, 4),
                    response(2),
                    total(60, 1),
                ],
                ("'tokens': 50,", "'compared_share': 0.5,", "変わったセッション: 1"),
            ),
            # 同じ時刻の累計は、数え始めた時刻の遅い方を使う：50 - 5
            "same time": (
                [response(3), response(1), total(50, 4), total(50, 2)],
                ("'tokens': 45,", "'compared_share': 0.5,", "変わったセッション: 0"),
            ),
        }
        for name, (rows, expected) in cases.items():
            with self.subTest(name):
                write(self.log, dump(*rows))
                code, output = self.run_tool()
                self.assertEqual(code, 0, output)
                for text in expected:
                    self.assertIn(text, output)
