"""単価表（config/pricing.json）と、1回の応答ごとの金額の計算。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tokenusage.records import UsageRecord

PER_MILLION = 1_000_000
# 「claude-haiku-4-5-20251001」「gpt-…-2026-01-02」のような末尾の日付
_DATE_SUFFIX = re.compile(r"-(\d{8}|\d{4}-\d{2}-\d{2})$")


@dataclass(frozen=True, slots=True)
class Cost:
    usd: float
    cache_savings_usd: float


class PriceTable:
    def __init__(self, data: dict[str, Any]) -> None:
        self._models: dict[str, dict[str, Any]] = data["models"]
        self.checked_on: str = data["checked_on"]

    @classmethod
    def load(cls, path: Path) -> PriceTable:
        return cls(json.loads(path.read_text(encoding="utf-8")))

    def cost(self, record: UsageRecord) -> Cost | None:
        """金額の目安。単価のわからない使い方なら None（0円とは区別する）。"""
        model = self._models.get(record.model) or self._models.get(
            _DATE_SUFFIX.sub("", record.model)
        )
        if model is None:
            return None
        multiplier = 1.0
        if record.fast:
            if "fast_multiplier" not in model:
                return None
            multiplier = model["fast_multiplier"]
        rates = model
        long_context = model.get("long_context")
        if long_context and record.prompt_tokens > long_context["over_input_tokens"]:
            rates = long_context

        amount = 0.0
        for tokens, rate_name in (
            (record.input_tokens, "input"),
            (record.cache_read_tokens, "cache_read"),
            (record.cache_write_5m_tokens, "cache_write_5m"),
            (record.cache_write_1h_tokens, "cache_write_1h"),
            (record.output_tokens, "output"),
        ):
            if tokens == 0:
                continue
            if rate_name not in rates:
                return None
            amount += tokens * rates[rate_name]
        savings = record.cache_read_tokens * (rates["input"] - rates["cache_read"])
        scale = multiplier / PER_MILLION
        return Cost(usd=amount * scale, cache_savings_usd=savings * scale)
