"""Claude Code の記録（~/.claude/projects/**/*.jsonl）を読む。"""

from __future__ import annotations

import math
import os
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from tokenusage.readers.base import (
    EARLIEST_MS,
    LATEST_MS,
    MAX_COUNT,
    ReadResult,
    count,
    find_files,
    iter_lines,
    mapping,
    parse_object,
    text,
    time_before,
    timestamp_ms,
)
from tokenusage.records import UNKNOWN_MODEL, SessionTotal, UsageRecord

TOOL = "claude-code"
SYNTHETIC_MODEL = "<synthetic>"
TOTAL_FIELDS = ("inputTokens", "cacheReadInputTokens", "cacheCreationInputTokens", "outputTokens")


def default_root() -> Path:
    configured = os.environ.get("CLAUDE_CONFIG_DIR")
    base = Path(configured) if configured else Path.home() / ".claude"
    return base / "projects"


class ClaudeCodeReader:
    tool = TOOL

    def __init__(self, root: Path | None = None) -> None:
        self._root = root if root is not None else default_root()

    def files(self) -> Iterable[Path]:
        return find_files(self._root, ".jsonl")

    def read(self, path: Path, offset: int) -> ReadResult:
        result = ReadResult(next_offset=offset)
        for line, position in iter_lines(path, offset):
            start = result.next_offset  # この行の先頭
            complete = position != start
            result.next_offset = position
            if b'"cost-state"' in line:
                total = _session_total(path, start, line)
                if total is not None:
                    result.totals.append(total)
                    continue
            # 記録のほとんどは応答でない行なので、JSON として読む前に落とす
            if b'"assistant"' not in line:
                continue
            row = parse_object(line)
            try:
                if row is not None and not _is_response(row):
                    continue
                record = None if row is None else _record(row)
            except (KeyError, ValueError):  # 項目がないか、使えない値がある。この行だけを飛ばす
                record = None
            if record is not None:
                result.records.append(record)
            elif complete:
                result.broken.append(position)
        return result


def _session_total(path: Path, start: int, line: bytes) -> SessionTotal | None:
    """セッションの累計の行。目安にだけ使うので、使えない行は壊れた行に数えず None にする。"""
    row = parse_object(line)
    if row is None or row.get("type") != "cost-state":
        return None
    try:
        if row["modelUsage"] is None:
            return None
        models = [mapping(usage) for usage in mapping(row["modelUsage"]).values()]
        tokens = sum(count(usage[name]) for usage in models for name in TOTAL_FIELDS)
        cost = _dollars(row["totalCostUSD"])
        start_ms = _milliseconds(row["startTime"])
        session_id = text(row["sessionId"])
    except (KeyError, ValueError):
        return None
    when = time_before(path, start)
    if not session_id or when is None:
        return None
    return SessionTotal(
        tool=TOOL,
        session_id=session_id,
        start_ms=start_ms,
        timestamp_ms=when,
        tokens=tokens,
        cost_usd=None if row.get("hasUnknownModelCost") else cost,
    )


def _milliseconds(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError("時刻として使えない値です")
    if not EARLIEST_MS <= value <= LATEST_MS:
        raise ValueError("時刻として使えない値です")
    return value


def _dollars(value: object) -> float:
    if not isinstance(value, int | float) or isinstance(value, bool):
        raise ValueError("金額として使えない値です")
    if not (math.isfinite(value) and 0 <= value <= MAX_COUNT):
        raise ValueError("金額として使えない値です")
    return float(value)


def _is_response(row: dict[str, Any]) -> bool:
    """応答の行か。usage の有無は見ない（項目の名前が変わったら、壊れた行として数えるため）。"""
    if row.get("type") != "assistant":
        return False
    return mapping(row.get("message")).get("model") != SYNTHETIC_MODEL


def _record(row: dict[str, Any]) -> UsageRecord | None:
    message = mapping(row.get("message"))
    usage = mapping(message.get("usage"))
    key = _key(row, message)
    when = timestamp_ms(row.get("timestamp"))
    if not key or when is None:
        return None
    write_5m, write_1h = _cache_writes(usage)
    output = count(usage.get("output_tokens"))
    return UsageRecord(
        tool=TOOL,
        key=key,
        timestamp_ms=when,
        session_id=text(row.get("sessionId")),
        model=text(message.get("model")) or UNKNOWN_MODEL,
        input_tokens=count(usage.get("input_tokens")),
        cache_read_tokens=count(usage["cache_read_input_tokens"], nullable=True),
        cache_write_5m_tokens=write_5m,
        cache_write_1h_tokens=write_1h,
        output_tokens=output,
        thinking_tokens=_thinking(usage, output),
        fast=usage.get("speed") == "fast",
    )


def _key(row: dict[str, Any], message: dict[str, Any]) -> str:
    """重複を防ぐ鍵。2つの ID はどちらも応答ごとに決まるので、片方しかなくても見分けられる。"""
    return ":".join(filter(None, (text(message.get("id")), text(row.get("requestId")))))


def _cache_writes(usage: dict[str, Any]) -> tuple[int, int]:
    """キャッシュの書き込みを5分と1時間に分ける。単価が違うので、和が合計と違えば ValueError。"""
    detail = mapping(usage.get("cache_creation"))
    write_5m = count(detail.get("ephemeral_5m_input_tokens"), nullable=True)
    write_1h = count(detail.get("ephemeral_1h_input_tokens"), nullable=True)
    if write_5m + write_1h != count(usage["cache_creation_input_tokens"], nullable=True):
        raise ValueError("キャッシュの書き込みの内訳が、合計と合いません")
    return write_5m, write_1h


def _thinking(usage: dict[str, Any], output: int) -> int:
    """思考のトークン数。出力の内数なので、出力より大きければ ValueError。

    内訳を書かない版があるので、内訳ごとなければ0とする。
    """
    detail = usage.get("output_tokens_details")
    thinking = 0 if detail is None else count(mapping(detail).get("thinking_tokens"))
    if thinking > output:
        raise ValueError("思考が、出力より大きくなっています")
    return thinking
