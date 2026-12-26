"""紹介の動画とサイトに使う見本の数字を、本物の読み取りと集計に通して作る。

実際の使用量は読まない。記録も保存先も一時フォルダに作り、終わると消える。

    python -X utf8 docs/promo/source/sample.py                見本の画面を出す（下の PORT で開く）
    python -X utf8 docs/promo/source/sample.py --json 書き先   集計結果だけを書き出して終わる
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import tempfile
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT / "src"))

from tokenusage.collect import collect  # noqa: E402
from tokenusage.pricing import PriceTable  # noqa: E402
from tokenusage.readers.claude_code import TOTAL_FIELDS, ClaudeCodeReader  # noqa: E402
from tokenusage.readers.codex import CodexReader  # noqa: E402
from tokenusage.report import PERIODS, build_report  # noqa: E402
from tokenusage.server import Handler, UsageServer, UsageService  # noqa: E402
from tokenusage.store import Store  # noqa: E402

PORT = 47846
JST = timezone(timedelta(hours=9))
NOW = datetime(2026, 12, 24, 19, 42, tzinfo=JST)  # いつ作り直しても同じ絵になるよう、時刻を止める
FIRST_DAY = datetime(2026, 10, 12, tzinfo=JST)

OPUS, SONNET, HAIKU = "claude-opus-5-6", "claude-sonnet-5-6", "claude-haiku-5-5"
SOL, TERRA = "gpt-6.2-sol", "gpt-6.1-terra"
# 24時間の画面に出る分だけは、形が読みやすいように時刻と応答の数を決めておく
LAST_DAY = [
    ("claude", datetime(2026, 12, 23, 20, 50, tzinfo=JST), 95, OPUS),
    ("codex", datetime(2026, 12, 23, 21, 30, tzinfo=JST), 60, SOL),
    ("claude", datetime(2026, 12, 24, 8, 40, tzinfo=JST), 40, SONNET),
    ("claude", datetime(2026, 12, 24, 9, 30, tzinfo=JST), 170, OPUS),
    ("codex", datetime(2026, 12, 24, 10, 15, tzinfo=JST), 80, SOL),
    ("claude", datetime(2026, 12, 24, 13, 5, tzinfo=JST), 210, OPUS),
    ("claude", datetime(2026, 12, 24, 13, 40, tzinfo=JST), 60, HAIKU),
    ("codex", datetime(2026, 12, 24, 15, 0, tzinfo=JST), 120, SOL),
    ("claude", datetime(2026, 12, 24, 16, 20, tzinfo=JST), 120, SONNET),
    ("codex", datetime(2026, 12, 24, 18, 10, tzinfo=JST), 45, TERRA),
    ("claude", datetime(2026, 12, 24, 18, 30, tzinfo=JST), 65, OPUS),
]
Session = tuple[str, datetime, int, str]
# 累計の行の TOTAL_FIELDS と同じ順番
USAGE_FIELDS = (
    "input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens",
)  # fmt: skip
PRICE_NAMES = ("input", "cache_read", "cache_write_1h", "output")


def sessions(dice: random.Random) -> Iterator[Session]:
    """平日は多め、休日は少なめの、架空の作業。"""
    day = FIRST_DAY
    while day < datetime(2026, 12, 23, tzinfo=JST):
        busy = 0.35 if day.weekday() >= 5 else 1.0
        for tool, usual in (("claude", 5), ("codex", 2)):
            for _ in range(round(usual * busy * dice.uniform(0.3, 1.5))):
                start = day + timedelta(minutes=dice.triangular(8 * 60, 23 * 60, 15 * 60))
                models = (OPUS, OPUS, SONNET, HAIKU) if tool == "claude" else (SOL, SOL, TERRA)
                yield tool, start, dice.randint(25, 130), dice.choice(models)
        day += timedelta(days=1)
    yield from LAST_DAY


def responses(
    dice: random.Random, start: datetime, count: int
) -> Iterator[tuple[str, dict[str, int]]]:
    """1つのセッションの応答。会話が伸びるほど、キャッシュから読む量が増える。"""
    when, context = start, dice.randint(16_000, 24_000)
    for _ in range(count):
        when += timedelta(seconds=dice.uniform(15, 75))
        added = round(dice.triangular(300, 6_000, 900))
        output = round(dice.triangular(60, 3_200, 260))
        yield when.astimezone(UTC).isoformat().replace("+00:00", "Z"), {
            "input": dice.randint(2, 400),
            "read": context,
            "write": added,
            "output": output,
            "thinking": round(output * dice.uniform(0, 0.6)),
        }
        context = context + added if context < 165_000 else 30_000


def claude_row(
    session: str, model: str, number: int, at: str, use: dict[str, int]
) -> dict[str, Any]:
    usage = {
        "input_tokens": use["input"],
        "cache_read_input_tokens": use["read"],
        "cache_creation_input_tokens": use["write"],
        "cache_creation": {
            "ephemeral_5m_input_tokens": 0,
            "ephemeral_1h_input_tokens": use["write"],
        },
        "output_tokens": use["output"],
        "output_tokens_details": {"thinking_tokens": use["thinking"]},
    }
    message = {"id": f"msg_{session}_{number}", "model": model, "usage": usage}
    return {
        "type": "assistant",
        "requestId": f"req_{session}_{number}",
        "sessionId": session,
        "timestamp": at,
        "message": message,
    }


def codex_row(
    session: str, model: str, number: int, at: str, use: dict[str, int]
) -> dict[str, Any]:
    fresh = use["input"] + use["write"]
    usage = {
        "input_tokens": fresh + use["read"],
        "cached_input_tokens": use["read"],
        "cache_write_input_tokens": use["write"],
        "output_tokens": use["output"],
        "reasoning_output_tokens": use["thinking"],
    }
    payload = {
        "response_id": f"resp_{session}_{number}",
        "session_id": session,
        "model": model,
        "usage": usage,
    }
    return {"type": "token_usage_record", "timestamp": at, "payload": payload}


def total_row(session: str, model: str, rows: list[dict[str, Any]], missing: int) -> dict[str, Any]:
    """セッションの累計の行。応答の行にない missing トークン（キャッシュの読み取り）を足す。"""
    prices = json.loads((ROOT / "config/pricing.json").read_text(encoding="utf-8"))["models"]
    base, cost = prices[model], missing * prices[model]["cache_read"]
    counts = [0, missing, 0, 0]
    for row in rows:
        used = [row["message"]["usage"][name] for name in USAGE_FIELDS]
        counts = [total + n for total, n in zip(counts, used, strict=True)]
        long = base.get("long_context")
        price = long if long and sum(used[:3]) > long["over_input_tokens"] else base
        cost += sum(n * price[name] for n, name in zip(used, PRICE_NAMES, strict=True))
    return {
        "type": "cost-state",
        "sessionId": session,
        "startTime": round(datetime.fromisoformat(rows[0]["timestamp"]).timestamp() * 1000),
        "totalCostUSD": cost / 1e6,
        "modelUsage": {model: dict(zip(TOTAL_FIELDS, counts, strict=True))},
    }


def write_records(folder: Path) -> None:
    dice = random.Random(20261224)  # noqa: S311  見本の数字を作るだけで、秘密には使わない
    for number, (tool, start, count, model) in enumerate(sessions(dice)):
        name = f"sample-{number:03}"
        make, place = (
            (claude_row, "claude") if tool == "claude" else (codex_row, "codex/sessions")
        )
        rows = [
            make(name, model, i, at, use)
            for i, (at, use) in enumerate(responses(dice, start, count))
        ]
        if tool == "claude" and number % 9:  # 累計のない、比べられないセッションも残す
            rows.append(total_row(name, model, rows, 40_000 * (number % 4)))
        path = folder / place / f"{name}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def sample_reports() -> dict[str, dict[str, Any]]:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as name:
        folder = Path(name)
        write_records(folder)
        store = Store(folder / "sample.db")
        readers = [ClaudeCodeReader(folder / "claude"), CodexReader(folder / "codex")]
        result = collect(store, readers)
        if result.files_failed or store.broken_lines():
            raise RuntimeError("見本の記録に、読めない行があります")
        prices = PriceTable.load(ROOT / "config" / "pricing.json")
        return {
            period: {**build_report(store, prices, period, NOW, JST), "files_failed": 0}
            for period in PERIODS
        }


class SampleService(UsageService):
    def __init__(self, reports: dict[str, dict[str, Any]]) -> None:
        self._reports = reports

    def usage(self, period: str) -> dict[str, Any]:
        return self._reports[period]


class SampleHandler(Handler):
    """本物の画面に、動画の場面を足す。場面の中へ本物の画面をはめ込めるように許可も変える。"""

    def do_GET(self) -> None:
        if urlsplit(self.path).path == "/scenes.html":
            self._send((HERE / "scenes.html").read_bytes(), "text/html; charset=utf-8")
        else:
            super().do_GET()

    def send_header(self, keyword: str, value: str) -> None:
        if keyword == "Content-Security-Policy":
            value = "default-src 'self' 'unsafe-inline'; frame-ancestors 'self'"
        super().send_header(keyword, value)


class SampleServer(UsageServer):
    request_queue_size = 128  # 動画を作るときは、同じ画面をいくつも同時に開く


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", type=Path)
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--strict", action="store_true", help="本物の画面と同じ許可のまま出す")
    options = parser.parse_args()
    reports = sample_reports()
    if options.json:
        options.json.write_text(json.dumps(reports, ensure_ascii=False), encoding="utf-8")
        return
    server = SampleServer(options.port, SampleService(reports))
    if not options.strict:
        server.RequestHandlerClass = SampleHandler
    print(f"http://127.0.0.1:{server.server_port}/", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
