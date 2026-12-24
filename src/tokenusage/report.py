"""保存した使用量を、期間を決めて集計する。"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from typing import Any

from tokenusage.pricing import PriceTable
from tokenusage.records import UsageRecord
from tokenusage.store import Store

PERIOD_DAYS = {"7d": 7, "30d": 30}
PERIODS = ("24h", *PERIOD_DAYS, "all")

# 画面に出すツールと順番。対応していないものも、0 と混同しないよう状態を付けて出す
TOOLS = (("claude-code", "Claude Code"), ("codex", "Codex"), ("antigravity", "Antigravity"))
SUPPORTED_TOOLS = frozenset({"claude-code", "codex"})


@dataclass(slots=True)
class Tally:
    """ひとまとまりの合計。単価のわからない分は金額に入れず、量だけ数える。"""

    tokens: int = 0
    input_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    output_tokens: int = 0
    thinking_tokens: int = 0
    unpriced_tokens: int = 0
    cost_usd: float = 0.0
    savings_usd: float = 0.0
    priced: bool = False
    sessions: set[tuple[str, str]] = field(default_factory=set)

    def add(self, record: UsageRecord, prices: PriceTable) -> None:
        self.tokens += record.total_tokens
        self.input_tokens += record.input_tokens
        self.cache_read_tokens += record.cache_read_tokens
        self.cache_write_tokens += record.cache_write_tokens
        self.output_tokens += record.output_tokens
        self.thinking_tokens += record.thinking_tokens
        if record.session_id:  # どのセッションかわからない行は、量だけ数える
            self.sessions.add((record.tool, record.session_id))
        cost = prices.cost(record)
        if cost is None:
            self.unpriced_tokens += record.total_tokens
        else:
            self.priced = True
            self.cost_usd += cost.usd
            self.savings_usd += cost.cache_savings_usd

    def summary(self, all_tokens: int) -> dict[str, Any]:
        return {
            "tokens": self.tokens,
            "share": _share(self.tokens, all_tokens),
            # 使用量があるのに単価がひとつもわからないときだけ null
            "cost_usd": self.cost_usd if self.priced or not self.tokens else None,
            "unpriced_tokens": self.unpriced_tokens,
            "sessions": len(self.sessions),
        }


def _share(part: int, whole: int) -> float:
    return part / whole if whole else 0.0


def bucket_starts(
    period: str, now: datetime, first_timestamp_ms: int | None, zone: tzinfo | None
) -> list[datetime]:
    """集計の区切りの先頭を古い順に返す。zone が None なら PC の現地時間。"""
    local_now = now.astimezone(zone)
    if period == "24h":
        # 夏時間のある地域でもずれないよう、引き算は協定世界時で行う
        current = local_now.replace(minute=0, second=0, microsecond=0).astimezone(UTC)
        return [(current - timedelta(hours=i)).astimezone(zone) for i in range(23, -1, -1)]
    today = local_now.date()
    if period in PERIOD_DAYS:
        first = today - timedelta(days=PERIOD_DAYS[period] - 1)
    elif period == "all":
        first = today
        if first_timestamp_ms is not None:
            first = min(today, datetime.fromtimestamp(first_timestamp_ms / 1000, zone).date())
    else:
        raise ValueError(f"期間が正しくありません: {period}")
    days = (today - first).days + 1
    return [_midnight(first + timedelta(days=i), zone) for i in range(days)]


def _midnight(day: date, zone: tzinfo | None) -> datetime:
    start = datetime.combine(day, time.min, zone)
    return start if zone is not None else start.astimezone()


def build_report(
    store: Store,
    prices: PriceTable,
    period: str,
    now: datetime,
    zone: tzinfo | None = None,
) -> dict[str, Any]:
    """now までの使用量を集計し、そのまま JSON にできる形で返す。"""
    starts = bucket_starts(period, now, store.first_timestamp_ms(), zone)
    start_ms = [round(start.timestamp() * 1000) for start in starts]
    now_ms = int(now.timestamp() * 1000)

    total = Tally()
    by_tool = {tool: Tally() for tool, _ in TOOLS}
    by_model: dict[tuple[str, str], Tally] = {}
    by_time = [Tally() for _ in starts]
    series = {tool: [0] * len(starts) for tool, _ in TOOLS}
    for record in store.records(start_ms[0], now_ms):
        slot = bisect_right(start_ms, record.timestamp_ms) - 1
        series[record.tool][slot] += record.total_tokens
        model = by_model.setdefault((record.tool, record.model), Tally())
        for tally in (total, by_tool[record.tool], model, by_time[slot]):
            tally.add(record, prices)

    recorded = store.tools()
    broken = store.broken_lines()
    models = [
        {"tool": tool, "model": model, **tally.summary(total.tokens)}
        for (tool, model), tally in sorted(by_model.items(), key=lambda item: -item[1].tokens)
    ]
    return {
        "period": period,
        "unit": "hour" if period == "24h" else "day",
        "generated_at": now.astimezone(zone).isoformat(timespec="seconds"),
        "pricing_checked_on": prices.checked_on,
        "totals": {
            **total.summary(total.tokens),
            "cached_input_tokens": total.cache_read_tokens,
            "uncached_input_tokens": total.input_tokens,
            "output_tokens": total.output_tokens,
            # 金額と同じく、単価がひとつもわからないときは null
            "savings_usd": total.savings_usd if total.priced or not total.tokens else None,
        },
        "kinds": _kinds(total),
        "tools": [
            {
                "id": tool,
                "name": name,
                "status": _status(tool, recorded, broken),
                # 期間に関係なく、これまでの全部
                "broken_lines": broken.get(tool, 0),
                "series": series[tool],
                **by_tool[tool].summary(total.tokens),
            }
            for tool, name in TOOLS
        ],
        "models": models,
        "times": [
            {"start": start.isoformat(), **tally.summary(total.tokens)}
            for start, tally in zip(starts, by_time, strict=True)
        ],
        "unpriced_models": sorted({m["model"] for m in models if m["unpriced_tokens"]}),
    }


def _status(tool: str, recorded: set[str], broken: dict[str, int]) -> str:
    if tool not in SUPPORTED_TOOLS:
        return "unsupported"
    if tool in recorded:
        return "ok"
    return "unreadable" if tool in broken else "no_records"


def _kinds(total: Tally) -> list[dict[str, Any]]:
    kinds = (
        ("input", total.input_tokens),
        ("cache_read", total.cache_read_tokens),
        ("cache_write", total.cache_write_tokens),
        ("thinking", total.thinking_tokens),
        ("other_output", total.output_tokens - total.thinking_tokens),
    )
    return [
        {"id": kind, "tokens": tokens, "share": _share(tokens, total.tokens)}
        for kind, tokens in kinds
    ]
