"""Codex の記録（~/.codex/sessions と archived_sessions の rollout-*.jsonl）を読む。

公式ソース（openai/codex の codex-rs/history、protocol、rollout。2026-12-24 に確認）をもとに作った。
実物の記録では確かめていない。
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from tokenusage.readers.base import (
    ReadResult,
    count,
    find_files,
    iter_lines,
    mapping,
    parse_object,
    text,
    timestamp_ms,
)
from tokenusage.records import UNKNOWN_MODEL, UsageRecord

TOOL = "codex"
# 1回の応答ごとに1行書かれる種類。累計を繰り返し書く token_count は、数え過ぎるので使わない
ROW_TYPE = "token_usage_record"
# ターンの始まりなどに書かれる設定の行。0.173.0 までは応答の行に model がないので、ここから補う
TURN_TYPE = "turn_context"
FOLDERS = ("sessions", "archived_sessions")


def default_root() -> Path:
    configured = os.environ.get("CODEX_HOME")
    return Path(configured) if configured else Path.home() / ".codex"


class CodexReader:
    tool = TOOL

    def __init__(self, root: Path | None = None) -> None:
        self._root = root if root is not None else default_root()

    def files(self) -> Iterable[Path]:
        return [path for name in FOLDERS for path in find_files(self._root / name, ".jsonl")]

    def read(self, path: Path, offset: int) -> ReadResult:
        result = ReadResult(next_offset=offset)
        models: dict[str, str] = {}
        unread: int | None = None  # まだ設定の行を探していない、前回までに読んだ部分の終わり
        for line, position in iter_lines(path, offset):
            complete = position != result.next_offset
            result.next_offset = position
            if unread is None:
                unread = position  # 最初の空の行が、実際に読み始めた位置を伝える
            if TURN_TYPE.encode() in line:
                _remember_model(line, models)
            if ROW_TYPE.encode() not in line:
                continue
            row = parse_object(line)
            if row is not None and row.get("type") != ROW_TYPE:
                continue  # 会話の本文に同じ文字が出てきただけの行
            try:
                if row is not None and unread and _needs_model(row, models):
                    models = _models_before(path, unread) | models
                    unread = 0
                record = None if row is None else _record(row, models)
            except ValueError:  # 形の違う値か、保存できない値。この行だけを飛ばす
                record = None
            if record is not None:
                result.records.append(record)
            elif complete:
                result.broken.append(position)
        return result


def _remember_model(line: bytes, models: dict[str, str]) -> None:
    """設定の行なら、ターンのモデル名を覚える。同じターンに何度もあれば、後の行を採る。"""
    row = parse_object(line)
    if row is None or row.get("type") != TURN_TYPE:
        return
    try:
        payload = mapping(row.get("payload"))
        turn, model = text(payload.get("turn_id")), text(payload.get("model"))
    except ValueError:
        return
    if turn and model:
        models[turn] = model


def _models_before(path: Path, end: int) -> dict[str, str]:
    """前回までに読んだ部分にある、ターンごとのモデル名。"""
    models: dict[str, str] = {}
    for line, position in iter_lines(path, 0):
        if position > end:
            break
        if TURN_TYPE.encode() in line:
            _remember_model(line, models)
    return models


def _needs_model(row: dict[str, Any], models: dict[str, str]) -> bool:
    payload = mapping(row.get("payload"))
    return not text(payload.get("model")) and text(payload.get("turn_id")) not in models


def _record(row: dict[str, Any], models: dict[str, str]) -> UsageRecord | None:
    payload = mapping(row.get("payload"))
    # turn_token_usage と thread_token_usage は累計なので使わない
    usage = mapping(payload.get("usage"))
    # 分岐したセッションには同じ応答の行が複写されるため、応答の ID で1件にまとめる
    key = text(payload.get("response_id"))
    when = timestamp_ms(row.get("timestamp"))
    if not usage or not key or when is None:
        return None
    # 5つの項目は必ず整数で書かれる。
    # input_tokens はキャッシュの読み書きを、output_tokens は思考を含む
    all_input = count(usage.get("input_tokens"))
    cache_read = count(usage.get("cached_input_tokens"))
    cache_write = count(usage.get("cache_write_input_tokens"))
    output = count(usage.get("output_tokens"))
    thinking = count(usage.get("reasoning_output_tokens"))
    if cache_read + cache_write > all_input or thinking > output:
        raise ValueError("内数が、元の数より大きくなっています")
    return UsageRecord(
        tool=TOOL,
        key=key,
        timestamp_ms=when,
        session_id=text(payload.get("session_id")) or text(payload.get("thread_id")),
        model=text(payload.get("model"))
        or models.get(text(payload.get("turn_id")), UNKNOWN_MODEL),
        input_tokens=all_input - cache_read - cache_write,
        cache_read_tokens=cache_read,
        cache_write_5m_tokens=cache_write,
        cache_write_1h_tokens=0,
        output_tokens=output,
        thinking_tokens=thinking,
    )
