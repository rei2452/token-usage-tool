from __future__ import annotations

import unittest
from datetime import datetime, timedelta, tzinfo
from itertools import pairwise
from typing import Any

import support
from support import JST, jst, ms
from tokenusage.pricing import PriceTable
from tokenusage.records import SessionTotal, UsageRecord
from tokenusage.report import bucket_starts, build_report
from tokenusage.store import Store

NOW = jst("2026-12-23T22:30:00")


class ReportTest(support.TempDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.store = Store(self.tmp / "usage.db")
        self.prices = PriceTable.load(support.PRICING_PATH)
        self.saved = 0

    def add(
        self,
        at: datetime,
        *,
        tool: str = "claude-code",
        model: str = "claude-opus-5-6",
        session: str = "s1",
        fresh: int = 0,
        read: int = 0,
        write_5m: int = 0,
        write_1h: int = 0,
        output: int = 0,
        thinking: int = 0,
    ) -> None:
        self.saved += 1
        usage = UsageRecord(
            tool, f"k{self.saved}", ms(at), session, model,
            fresh, read, write_5m, write_1h, output, thinking,
        )  # fmt: skip
        self.store.save(self.tmp / "log", [usage], 0)

    def report(self, period: str, now: datetime = NOW) -> dict[str, Any]:
        return build_report(self.store, self.prices, period, now, JST)

    def test_24h_is_the_latest_24_hour_slots(self) -> None:
        self.add(jst("2026-12-22T22:59:59"), output=1)  # 25個前の枠なので対象外
        self.add(jst("2026-12-22T23:00:00"), output=10)
        self.add(jst("2026-12-23T21:59:59"), output=100)
        self.add(jst("2026-12-23T22:00:00"), output=1000)
        report = self.report("24h")
        self.assertEqual(report["unit"], "hour")
        self.assertEqual(len(report["times"]), 24)
        self.assertEqual(report["times"][0]["start"], "2026-12-22T23:00:00+09:00")
        self.assertEqual(report["times"][-1]["start"], "2026-12-23T22:00:00+09:00")
        series = report["tools"][0]["series"]
        self.assertEqual((series[0], series[-2], series[-1]), (10, 100, 1000))
        self.assertEqual(report["totals"]["tokens"], 1110)

    def test_all_works_in_the_local_time_of_this_pc(self) -> None:
        now = datetime.now().astimezone().replace(microsecond=0)  # 丸めで未来にならないように
        self.add(now - timedelta(days=3), output=10)
        self.add(now, output=1)
        report = build_report(self.store, self.prices, "all", now)
        self.assertEqual(len(report["times"]), 4)
        self.assertEqual([t["tokens"] for t in report["times"]], [10, 0, 0, 1])

    def test_rows_without_a_session_do_not_add_a_session(self) -> None:
        self.add(NOW, session="", output=1)
        self.add(NOW, session="s1", output=2)
        totals = self.report("24h")["totals"]
        self.assertEqual((totals["tokens"], totals["sessions"]), (3, 1))

    def test_days_start_at_local_midnight_and_include_today(self) -> None:
        for period, first in (("7d", "2026-12-17"), ("30d", "2026-11-24")):
            with self.subTest(period):
                self.store = Store(self.tmp / f"{period}.db")
                start = jst(f"{first}T00:00:00")
                self.add(start - timedelta(milliseconds=1), output=1)
                self.add(start, output=10)
                self.add(jst("2026-12-23T00:00:00"), output=100)
                report = self.report(period)
                self.assertEqual(report["times"][0]["start"], start.isoformat())
                self.assertEqual(len(report["times"]), int(period[:-1]))
                self.assertEqual(report["totals"]["tokens"], 110)
                self.assertEqual(report["times"][-1]["tokens"], 100)

    def test_all_starts_on_the_first_recorded_day(self) -> None:
        self.add(jst("2026-12-20T23:59:59"), output=1)
        self.add(jst("2026-12-23T01:00:00"), output=2)
        self.assertEqual([t["tokens"] for t in self.report("all")["times"]], [1, 0, 0, 2])

    def test_usage_after_the_cutoff_is_excluded(self) -> None:
        self.add(NOW, output=1)
        self.add(NOW + timedelta(milliseconds=1), output=10)
        for period in ("24h", "7d", "all"):
            self.assertEqual(self.report(period)["totals"]["tokens"], 1)

    def test_unknown_period_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self.report("1y")

    def test_totals_and_kinds(self) -> None:
        self.add(
            NOW, fresh=1_000, read=2_000, write_5m=300, write_1h=400, output=500, thinking=200
        )
        report = self.report("24h")
        totals = report["totals"]
        self.assertEqual(totals["tokens"], 4_200)
        self.assertEqual(totals["cached_input_tokens"], 2_000)
        self.assertEqual(totals["uncached_input_tokens"], 1_000)
        self.assertEqual(totals["output_tokens"], 500)
        self.assertAlmostEqual(totals["savings_usd"], 0.0076)
        self.assertAlmostEqual(totals["cost_usd"], 0.004 + 0.0004 + 0.0015 + 0.0032 + 0.01)
        self.assertEqual(
            {kind["id"]: kind["tokens"] for kind in report["kinds"]},
            {
                "input": 1_000,
                "cache_read": 2_000,
                "cache_write": 700,
                "thinking": 200,
                "other_output": 300,
            },
        )
        self.assertAlmostEqual(sum(kind["share"] for kind in report["kinds"]), 1)

    def test_sessions_are_counted_once_per_period(self) -> None:
        self.add(jst("2026-12-23T10:00:00"), session="a", output=1)
        self.add(jst("2026-12-23T11:00:00"), session="a", output=1)
        self.add(jst("2026-12-23T11:00:00"), session="b", output=1, model="claude-sonnet-5")
        report = self.report("24h")
        self.assertEqual(report["totals"]["sessions"], 2)
        self.assertEqual(report["tools"][0]["sessions"], 2)

    def test_unregistered_model_is_reported_and_left_out_of_the_cost(self) -> None:
        self.add(NOW, output=1_000_000)
        self.add(NOW, output=3_000_000, model="claude-next")
        report = self.report("24h")
        self.assertAlmostEqual(report["totals"]["cost_usd"], 20)
        self.assertEqual(report["totals"]["unpriced_tokens"], 3_000_000)
        self.assertEqual(report["unpriced_models"], ["claude-next"])
        first, second = report["models"]
        self.assertEqual((first["model"], first["cost_usd"]), ("claude-next", None))
        self.assertAlmostEqual(first["share"], 0.75)
        self.assertAlmostEqual(second["cost_usd"], 20)

    def test_tool_status_separates_zero_from_no_records(self) -> None:
        def statuses() -> dict[str, str]:
            return {tool["id"]: tool["status"] for tool in self.report("24h")["tools"]}

        self.assertEqual(statuses()["claude-code"], "no_records")
        self.assertEqual(statuses()["antigravity"], "unsupported")
        self.add(jst("2026-01-01T00:00:00"), output=1)  # 期間の外でも「記録あり」
        self.assertEqual(statuses()["claude-code"], "ok")
        self.assertEqual(self.report("24h")["totals"]["cost_usd"], 0)

    def add_total(
        self, at: datetime, tokens: int, cost: float | None, start: datetime | None = None
    ) -> None:
        start_ms = 0 if start is None else ms(start)
        total = SessionTotal("claude-code", "s1", start_ms, ms(at), tokens, cost)
        self.store.save(self.tmp / "log", [], 0, totals=[total])

    def unrecorded(self) -> tuple[int, float | None, int]:
        gap = self.report("all")["unrecorded"]
        cost = gap["cost_usd"]
        return gap["tokens"], None if cost is None else round(cost, 6), gap["unpriced_tokens"]

    def test_unrecorded_is_only_the_intervals_where_the_total_is_larger(self) -> None:
        # 出力 1,000,000 トークンの単価から、応答1トークンの金額を出す
        self.add(NOW - timedelta(days=9), session="price", output=1_000_000)
        each = self.report("all")["totals"]["cost_usd"] / 1e6
        cases: dict[str, tuple[list[tuple[int, float]], tuple[int, float]]] = {
            # 応答は、1つ目の区間に100、2つ目の区間に100（終わりの時刻ちょうど）
            "larger": ([(130, 5), (250, 9)], (50, 9 - 200 * each)),
            "same": ([(100, 5), (200, 9)], (0, 0)),
            "smaller": ([(40, 5), (90, 9)], (0, 0)),
            "smaller does not cancel larger": ([(130, 5), (131, 6)], (30, 5 - 100 * each)),
            "total went down": ([(130, 5), (10, 1)], (30, 5 - 100 * each)),
        }
        hour = timedelta(hours=1)
        for number, (name, (totals, expected)) in enumerate(cases.items()):
            with self.subTest(name):
                self.store = Store(self.tmp / f"{number}.db")
                self.add(NOW - 5 * hour, output=100)
                self.add(NOW - 2 * hour, output=100)
                self.add(NOW - hour, output=1000)  # 最後の累計より後なので比べない
                self.add(NOW - 3 * hour, session="s2", output=1000)  # 累計のないセッション
                for back, (tokens, cost) in zip((4, 2), totals, strict=True):
                    self.add_total(NOW - back * hour, tokens, cost)
                before = self.report("all")
                self.assertEqual(self.unrecorded(), (expected[0], round(expected[1], 6), 0))
                gap = before["unrecorded"]
                self.assertEqual((gap["sessions"], gap["sessions_without_totals"]), (2, 1))
                # 最後の累計より後と、累計のないセッションの応答は、比べた分に入らない
                self.assertEqual(gap["compared_share"], 200 / 2200)
                self.assertEqual(before["totals"]["tokens"], 2200)  # 合計には足さない
                for period in ("24h", "7d", "30d"):
                    self.assertIsNone(self.report(period)["unrecorded"])

    def test_unrecorded_ignores_responses_before_the_total_started_counting(self) -> None:
        hour = timedelta(hours=1)
        self.add(NOW - 5 * hour, output=1000)
        self.add(NOW - 4 * hour, output=10)  # 数え始めた時刻ちょうど
        self.add(NOW - 3 * hour, output=10)
        self.add_total(NOW - 2 * hour, 50, 1.0, start=NOW - 4 * hour)
        self.add_total(NOW - hour, 60, 2.0, start=NOW - 4 * hour)
        self.assertEqual(self.unrecorded()[0], 40)
        self.assertEqual(self.report("all")["unrecorded"]["compared_share"], 20 / 1020)
        # 累計の時刻より後に数え始めた累計が0なら、比べる分がない
        self.store = Store(self.tmp / "late.db")
        self.add(NOW - 5 * hour, output=1000)
        self.add_total(NOW - 5 * hour, 0, 0.0, start=NOW - 2 * hour)
        self.assertEqual(self.unrecorded(), (0, 0, 0))
        # 数え始める前の応答は、2つ目以降の区間でも比べない
        self.add(NOW - 3 * hour, output=100)
        self.add(NOW - hour, output=10)
        self.add_total(NOW, 50, 1.0, start=NOW - 2 * hour)
        self.assertEqual(self.unrecorded()[0], 40)

    def test_compared_share_counts_only_tools_with_totals(self) -> None:
        self.add(NOW - timedelta(hours=2), output=30)
        self.add(NOW - timedelta(hours=2), output=70, session="")
        self.add(NOW - timedelta(hours=2), output=900, tool="codex", model="gpt-5.5")
        self.add_total(NOW - timedelta(hours=1), 30, 1.0)
        self.assertEqual(self.report("all")["unrecorded"]["compared_share"], 0.3)

    def test_unrecorded_cost_never_cancels_other_intervals(self) -> None:
        hour = timedelta(hours=1)
        self.add(NOW - 5 * hour, output=1_000_000)
        self.add_total(NOW - 4 * hour, 1_000_100, 1.0)  # 金額は応答の行の方が多い
        self.assertEqual(self.unrecorded(), (100, 0, 0))
        self.add_total(NOW - 3 * hour, 1_000_150, 3.0)
        self.assertEqual(self.unrecorded(), (150, 2.0, 0))

    def test_unrecorded_without_a_known_price_has_only_tokens(self) -> None:
        self.add(NOW - timedelta(hours=3), output=10, model="new-model")
        self.add_total(NOW - timedelta(hours=2), 30, 1.0)
        self.assertEqual(self.unrecorded(), (20, None, 20))
        self.add_total(NOW - timedelta(hours=1), 35, 3.0)
        self.assertEqual(self.unrecorded(), (25, 2.0, 20))
        self.add_total(NOW, 40, None)
        self.assertEqual(self.unrecorded(), (30, 2.0, 25))

    def test_unrecorded_needs_a_total_before_the_cutoff(self) -> None:
        self.add(NOW, output=10)
        self.assertIsNone(self.report("all")["unrecorded"])
        self.add_total(NOW + timedelta(seconds=1), 30, 1.0)
        self.assertIsNone(self.report("all")["unrecorded"])

    def test_empty_store(self) -> None:
        report = self.report("all")
        self.assertEqual(len(report["times"]), 1)
        self.assertEqual(report["totals"]["tokens"], 0)
        self.assertEqual(report["models"], [])


class SwitchingZone(tzinfo):
    """2026-11-01 06:00（協定世界時）に -4時間から -5時間へ変わる地域。"""

    switch = datetime(2026, 11, 1, 6)

    def _offset(self, before: bool) -> timedelta:
        return timedelta(hours=-4 if before else -5)

    def fromutc(self, dt: datetime) -> datetime:
        utc = dt.replace(tzinfo=None)
        local = utc + self._offset(utc < self.switch)
        repeated = self.switch <= utc < self.switch + timedelta(hours=1)
        return local.replace(tzinfo=self, fold=int(repeated))

    def utcoffset(self, dt: datetime | None) -> timedelta:
        assert dt is not None  # noqa: S101
        wall = dt.replace(tzinfo=None, fold=0)
        last_before = self.switch + self._offset(True)
        first_repeated = self.switch + self._offset(False)
        return self._offset(wall < first_repeated or (wall < last_before and not dt.fold))

    def dst(self, dt: datetime | None) -> timedelta:
        return timedelta(0)

    def tzname(self, dt: datetime | None) -> str:
        return "switching"


class DaylightSavingTest(unittest.TestCase):
    def test_hour_slots_never_skip_or_repeat(self) -> None:
        zone = SwitchingZone()
        now = datetime(2026, 11, 1, 12, 0, tzinfo=zone)
        starts = bucket_starts("24h", now, None, zone)
        self.assertEqual({start.utcoffset() for start in starts},
                         {timedelta(hours=-4), timedelta(hours=-5)})
        gaps = {b.timestamp() - a.timestamp() for a, b in pairwise(starts)}
        self.assertEqual(gaps, {3600.0})
