from __future__ import annotations

import unittest

import support
from tokenusage.pricing import Cost, PriceTable
from tokenusage.records import UsageRecord

MILLION = 1_000_000


def record(
    model: str,
    *,
    fresh: int = 0,
    read: int = 0,
    write_5m: int = 0,
    write_1h: int = 0,
    output: int = 0,
    thinking: int = 0,
    fast: bool = False,
) -> UsageRecord:
    return UsageRecord(
        "claude-code", "k", 0, "s", model, fresh, read, write_5m, write_1h, output, thinking, fast
    )


class PricingTest(unittest.TestCase):
    """期待値は config/pricing.json の単価から手で計算した値。"""

    def setUp(self) -> None:
        self.prices = PriceTable.load(support.PRICING_PATH)

    def cost(self, usage: UsageRecord) -> Cost:
        cost = self.prices.cost(usage)
        assert cost is not None  # noqa: S101
        return cost

    def test_each_kind_has_its_own_rate(self) -> None:
        model = "claude-opus-5-6"
        self.assertAlmostEqual(self.cost(record(model, fresh=MILLION)).usd, 4)
        self.assertAlmostEqual(self.cost(record(model, read=MILLION)).usd, 0.2)
        self.assertAlmostEqual(self.cost(record(model, write_5m=MILLION)).usd, 5)
        self.assertAlmostEqual(self.cost(record(model, write_1h=MILLION)).usd, 8)
        self.assertAlmostEqual(self.cost(record(model, output=MILLION)).usd, 20)

    def test_thinking_is_not_charged_twice(self) -> None:
        usage = record("claude-opus-5-6", output=MILLION, thinking=MILLION)
        self.assertAlmostEqual(self.cost(usage).usd, 20)

    def test_savings_is_the_discount_on_cache_reads(self) -> None:
        usage = record("claude-opus-5-6", read=MILLION, write_1h=MILLION)
        self.assertAlmostEqual(self.cost(usage).cache_savings_usd, 3.8)

    def test_fast_mode_multiplies_cost_and_savings(self) -> None:
        cost = self.cost(record("claude-opus-5-6", read=MILLION, output=MILLION, fast=True))
        self.assertAlmostEqual(cost.usd, 40.4)
        self.assertAlmostEqual(cost.cache_savings_usd, 7.6)

    def test_fast_mode_without_a_known_rate_is_unpriced(self) -> None:
        self.assertIsNone(self.prices.cost(record("claude-sonnet-5-6", output=1, fast=True)))

    def test_haiku_5_5_long_context_boundary_includes_cache(self) -> None:
        model = "claude-haiku-5-5"
        at_limit = record(model, fresh=20_000, read=50_000, write_5m=10_000, write_1h=20_000)
        self.assertAlmostEqual(self.cost(at_limit).usd, 0.002 + 0.0005 + 0.00125 + 0.004)
        over = record(
            model, fresh=20_001, read=50_000, write_5m=10_000, write_1h=20_000, output=1_000
        )
        self.assertAlmostEqual(
            self.cost(over).usd, 0.0100005 + 0.0025 + 0.00625 + 0.02 + 0.0025
        )
        self.assertAlmostEqual(self.cost(over).cache_savings_usd, 0.0225)

    def test_output_does_not_count_toward_the_boundary(self) -> None:
        usage = record("claude-haiku-5-5", fresh=100_000, output=MILLION)
        self.assertAlmostEqual(self.cost(usage).usd, 0.01 + 0.5)

    def test_date_suffix_is_ignored(self) -> None:
        usage = record("claude-haiku-4-5-20251001", output=MILLION)
        self.assertAlmostEqual(self.cost(usage).usd, 5)

    def test_unknown_model_is_unpriced(self) -> None:
        self.assertIsNone(self.prices.cost(record("claude-opus-9", output=1)))

    def test_gpt_cache_writes(self) -> None:
        # 5.6 以降は入力の1.25倍。それより前は入力と同じ
        self.assertAlmostEqual(self.cost(record("gpt-6.2-sol", write_5m=100_000)).usd, 0.25)
        self.assertAlmostEqual(self.cost(record("gpt-5.5", write_5m=100_000)).usd, 0.5)
        # 272,000 を超えると、書き込みも高い単価になる
        self.assertAlmostEqual(self.cost(record("gpt-6.2-sol", write_5m=MILLION)).usd, 5)

    def test_missing_rate_is_unpriced_only_when_used(self) -> None:
        self.assertIsNone(self.prices.cost(record("gpt-6.2-sol", write_1h=1)))
        self.assertAlmostEqual(self.cost(record("gpt-6.2-sol", output=MILLION)).usd, 10)
