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
from support import ROOT, append, claude_row, dump, write
from tokenusage.store import Store

sys.path.insert(0, str(ROOT / "tools"))

import verify_real_data


def total_row(**changes: Any) -> dict[str, Any]:
    """セッションの累計の行。"""
    usage = dict.fromkeys(verify_real_data.TOTAL_FIELDS, 1)
    row = {"type": "cost-state", "sessionId": "session-1", "totalCostUSD": 0.5}
    return row | {"modelUsage": {"claude-opus-5-6": usage}} | changes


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
        ]
        append(self.log, dump(total_row(), *odd, {"type": "other", "timestamp": 5}))
        code, output = self.run_tool()
        self.assertEqual(code, 0, output)
        self.assertEqual(output.count(": 一致"), 4)  # 4つの期間
        self.assertIn("読めない累計の行: 5 件", output)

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
