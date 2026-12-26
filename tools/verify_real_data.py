"""実データの集計を、本体とは別に書いた単純な検算と突き合わせる。

使い方：python tools/verify_real_data.py
記録は読むだけ。本体側の保存先は一時フォルダなので data/usage.db には触れない。
検算の側は本体の部品を使わず、全行を JSON として読み直す。
応答の行に残らない使用量の目安（全期間の unrecorded）も、累計の行から別に計算して突き合わせる。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from tokenusage.collect import collect  # noqa: E402
from tokenusage.pricing import PriceTable  # noqa: E402
from tokenusage.readers.claude_code import ClaudeCodeReader  # noqa: E402
from tokenusage.report import PERIODS, build_report  # noqa: E402
from tokenusage.store import Store  # noqa: E402

Row = dict[str, Any]
# セッションごとの、累計の行。時刻ごとに、トークン数、金額（わからなければ None）、数え始めた時刻
Totals = dict[str, dict[datetime, tuple[int, float | None, datetime]]]
TOTAL_FIELDS = ("inputTokens", "cacheReadInputTokens", "cacheCreationInputTokens", "outputTokens")


def read_rows(root: Path) -> tuple[list[Row], Totals, int]:
    """応答の行（鍵ごとに1行）、セッションの累計の行（cost-state）、読めない累計の行の数を返す。"""
    best: dict[str, Row] = {}
    session_totals: Totals = {}
    unreadable = 0
    for path in root.rglob("*.jsonl"):
        latest = None  # 累計の行には書いた時刻がないので、その前の行の時刻で代える
        for line in path.read_bytes().split(b"\n"):
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            if isinstance(row.get("timestamp"), str):
                with suppress(ValueError):
                    latest = when(row)
            if row.get("type") == "cost-state":
                try:
                    models = row["modelUsage"].values()
                    tokens = sum(usage[name] or 0 for usage in models for name in TOTAL_FIELDS)
                    cost = float(row["totalCostUSD"])
                    begin = datetime.fromtimestamp(row["startTime"] / 1000, UTC)
                    total = (tokens, None if row.get("hasUnknownModelCost") else cost, begin)
                    group = session_totals.setdefault(row["sessionId"], {})
                    if latest is None:
                        raise ValueError("前に時刻のある行がない")
                    if latest not in group or total_rank(total) > total_rank(group[latest]):
                        group[latest] = total
                except (AttributeError, KeyError, OSError, OverflowError, TypeError, ValueError):
                    unreadable += 1  # 本体も飛ばす行。数だけ出す
            if row.get("type") != "assistant":
                continue
            message = row["message"]
            if not message.get("usage") or message.get("model") == "<synthetic>":
                continue
            model = message.get("model")
            message["model"] = model if model and isinstance(model, str) else "unknown"
            key = f"{message.get('id')}|{row.get('requestId')}"
            old = best.get(key)
            if old is None or rank(row) > rank(old):
                best[key] = row
    return list(best.values()), session_totals, unreadable


def rank(row: Row) -> tuple[int, float]:
    return row["message"]["usage"]["output_tokens"], -when(row).timestamp()


def total_rank(total: tuple[int, float | None, datetime]) -> tuple[int, float, datetime]:
    tokens, cost, begin = total
    return tokens, -1 if cost is None else cost, begin


def when(row: Row) -> datetime:
    return datetime.fromisoformat(row["timestamp"]).astimezone()


def simple_totals(rows: list[Row]) -> dict[str, float]:
    models = json.loads((ROOT / "config/pricing.json").read_text(encoding="utf-8"))["models"]
    out: dict[str, float] = dict.fromkeys(
        ("tokens", "read", "write", "fresh", "output", "thinking", "cost", "savings", "unpriced"), 0
    )
    sessions = set()
    for row in rows:
        usage = row["message"]["usage"]
        fresh, read = usage["input_tokens"], usage["cache_read_input_tokens"]
        write, output = usage["cache_creation_input_tokens"], usage["output_tokens"]
        hour = (usage.get("cache_creation") or {}).get("ephemeral_1h_input_tokens", 0)
        out["tokens"] += fresh + read + write + output
        out["read"] += read
        out["write"] += write
        out["fresh"] += fresh
        out["output"] += output
        out["thinking"] += (usage.get("output_tokens_details") or {}).get("thinking_tokens", 0)
        if row.get("sessionId"):
            sessions.add(row["sessionId"])
        name = row["message"]["model"]
        price = models.get(name) or models.get(name[:-9])
        if price is None:
            out["unpriced"] += fresh + read + write + output
            continue
        factor = price["fast_multiplier"] if usage.get("speed") == "fast" else 1
        long = price.get("long_context")
        if long and fresh + read + write > long["over_input_tokens"]:
            price = long
        dollars = fresh * price["input"] + read * price["cache_read"] + output * price["output"]
        dollars += (write - hour) * price["cache_write_5m"] + hour * price["cache_write_1h"]
        out["cost"] += dollars * factor / 1e6
        out["savings"] += read * (price["input"] - price["cache_read"]) * factor / 1e6
    out["sessions"] = len(sessions)
    return out


def simple_start(period: str, end: datetime) -> datetime:
    if period == "24h":
        return end.replace(minute=0, second=0, microsecond=0) - timedelta(hours=23)
    if period == "all":
        return datetime(2000, 1, 1).astimezone()
    midnight = end.replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight - timedelta(days=int(period[:-1]) - 1)


def same(actual: dict[str, Any], expected: dict[str, float]) -> bool:
    """actual にある項目がすべて検算と合うか。金額の null は、検算では0になる。"""
    return all(abs((actual[name] or 0) - expected[name]) < 1e-6 for name in actual)


def differing_groups(items: dict[str, Row], rows: list[Row], names: list[str]) -> list[str]:
    """モデル別、時間別の合計を比べ、合わないものの名前を返す。names は rows と同じ順番。"""
    groups: dict[str, list[Row]] = {name: [] for name in items}
    for row, name in zip(rows, names, strict=True):
        groups.setdefault(name, []).append(row)
    different = []
    for name, group in groups.items():
        item = items.get(name, {"tokens": 0, "cost_usd": 0, "sessions": 0})
        actual = {"tokens": item["tokens"], "cost": item["cost_usd"], "sessions": item["sessions"]}
        if not same(actual, simple_totals(group)):
            different.append(name)
    return different


def simple_unrecorded(
    rows: list[Row], session_totals: Totals, end: datetime
) -> dict[str, float | None] | None:
    """累計で区切った区間ごとに応答の行の合計と比べ、累計の方が多い分を足す。区間の数も表示する。"""
    by_session: dict[str, list[Row]] = {}
    for row in rows:
        if row.get("sessionId"):
            by_session.setdefault(row["sessionId"], []).append(row)
    usable = {
        session: sorted((at, *total) for at, total in group.items() if at <= end)
        for session, group in session_totals.items()
    }
    usable = {session: totals for session, totals in usable.items() if totals}
    if not usable:
        return None
    missing, unpriced, dollars, priced = 0, 0, 0.0, False
    first = 0  # 多ければ、最初の区間の始まりの決め方が合っていない
    moved = sum(len({begin for *_, begin in totals}) > 1 for totals in usable.values())
    compared = 0
    sizes = {"累計の方が多い": 0, "同じ": 0, "応答の行の方が多い": 0}
    for session, totals in usable.items():
        begin = totals[0][3]
        start, tokens, cost = begin - timedelta(microseconds=1), 0, None
        for index, (at, next_tokens, next_cost, _) in enumerate(totals):
            if index == 0 and next_cost is not None:
                cost = 0.0  # 始まりは0から数える
            inside = [
                row
                for row in by_session.get(session, [])
                if start < when(row) <= at and when(row) >= begin
            ]
            counted = simple_totals(inside)
            compared += int(counted["tokens"])
            gap = next_tokens - tokens - int(counted["tokens"])
            if gap > 0:
                sizes["累計の方が多い"] += 1
                missing += gap
                if next_cost is None or cost is None or counted["unpriced"]:
                    unpriced += gap
                else:
                    priced = True
                    dollars += max(0, next_cost - cost - counted["cost"])
            else:
                first += index == 0 and gap < 0
                sizes["応答の行の方が多い" if gap else "同じ"] += 1
            start, tokens, cost = at, next_tokens, next_cost
    print("  累計で区切った区間: " + "、".join(f"{name} {n}" for name, n in sizes.items()))
    print(f"  うち、最初の区間で応答の行の方が多いセッション: {first}")
    print(f"  数え始めた時刻が途中で変わったセッション: {moved}")
    everything = simple_totals(rows)["tokens"]
    return {
        "tokens": missing,
        "cost_usd": dollars if priced or not missing else None,
        "unpriced_tokens": unpriced,
        "compared_share": compared / everything if everything else 0,
        "sessions": len(by_session),
        "sessions_without_totals": len(by_session.keys() - usable.keys()),
    }


def same_unrecorded(actual: dict[str, Any] | None, expected: dict[str, Any] | None) -> bool:
    if actual is None or expected is None:
        return actual is expected
    if (actual["cost_usd"] is None) != (expected["cost_usd"] is None):
        return False
    return actual.keys() == expected.keys() and same(
        actual, {name: value or 0 for name, value in expected.items()}
    )


def main() -> int:
    # 記録は今も増えているので、書き終わっている10分前を共通の締め時刻にする
    end = (datetime.now() - timedelta(minutes=10)).replace(microsecond=0).astimezone()
    configured = os.environ.get("CLAUDE_CONFIG_DIR")
    root = (Path(configured) if configured else Path.home() / ".claude") / "projects"
    prices = PriceTable.load(ROOT / "config/pricing.json")
    # 検算の全行読みは時間がかかるので、本体の読み取りと同時に別プロセスで進める
    with tempfile.TemporaryDirectory() as folder, ProcessPoolExecutor(1) as pool:
        scan = pool.submit(read_rows, root)
        store = Store(Path(folder) / "usage.db")
        for label in ("初回の読み取り", "2回目の読み取り"):
            began = time.perf_counter()
            result = collect(store, [ClaudeCodeReader()])
            print(f"{label}: {time.perf_counter() - began:.1f}秒 {result}")
        broken = store.broken_lines()
        failed = bool(broken)  # 両側が同じ行を落とすと合計は一致するので、行の数でも確かめる
        print(f"読めない行: {broken or 'なし'}")
        rows, session_totals, unreadable = scan.result()
        print(f"締め時刻 {end.isoformat()}")
        for period in PERIODS:
            report = build_report(store, prices, period, end)
            totals = report["totals"]
            actual = {
                "tokens": totals["tokens"],
                "read": totals["cached_input_tokens"],
                "write": report["kinds"][2]["tokens"],
                "fresh": totals["uncached_input_tokens"],
                "output": totals["output_tokens"],
                "thinking": report["kinds"][3]["tokens"],
                "cost": totals["cost_usd"],
                "savings": totals["savings_usd"],
                "sessions": totals["sessions"],
            }
            chosen = [row for row in rows if simple_start(period, end) <= when(row) <= end]
            expected = simple_totals(chosen)
            matched = same(actual, expected)
            length = 13 if period == "24h" else 10  # 「日付T時」か「日付」までで分ける
            different = differing_groups(
                {item["model"]: item for item in report["models"]},
                chosen,
                [row["message"]["model"] for row in chosen],
            ) + differing_groups(
                {item["start"][:length]: item for item in report["times"]},
                chosen,
                [when(row).isoformat()[:length] for row in chosen],
            )
            failed |= not matched or bool(different)
            print(f"{period}: {'一致' if matched else '不一致'} {actual}")
            print(
                f"  モデル別 {len(report['models'])} 件、時間別 {len(report['times'])} 件: "
                + (f"不一致 {different}" if different else "すべて一致")
            )
            if not matched:
                print(f"  検算: {expected}")
            if report["unpriced_models"]:
                print(f"  単価が未登録: {report['unpriced_models']}")
            if period != "all":
                failed |= report["unrecorded"] is not None  # 全期間でだけ出す
                continue
            gap = simple_unrecorded(chosen, session_totals, end)
            agreed = same_unrecorded(report["unrecorded"], gap)
            failed |= not agreed
            print(f"  応答の記録にない分の目安は検算と{'同じ' if agreed else '違う'} {gap}")
            if not agreed:
                print(f"  本体: {report['unrecorded']}")
        print(f"読めない累計の行: {unreadable} 件")
        print(f"sessionId のない応答: {sum(not row.get('sessionId') for row in rows)} 件")
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
