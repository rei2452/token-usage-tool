from __future__ import annotations

import unittest
from datetime import datetime, timedelta, tzinfo
from itertools import pairwise
from typing import Any

import support
from support import JST, jst, ms
from tokenusage.pricing import PriceTable
from tokenusage.records import UsageRecord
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
            "claude-code", f"k{self.saved}", ms(at), session, model,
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
