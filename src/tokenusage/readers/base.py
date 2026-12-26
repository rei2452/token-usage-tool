"""読み取りの共通部分：続きから読む JSONL と、値の確かめ。"""

from __future__ import annotations

import json
import os
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from tokenusage.records import SessionTotal, UsageRecord

# 1回の応答ではあり得ない量。SQLite に入らない巨大な数もここで止める
MAX_COUNT = 10**12
# 後ろから読むときに、最初に読む大きさ
TAIL_BYTES = 1 << 16
# 読み取る対象のツールがどれもなかった頃の時刻と、遠い未来の時刻は、時計の狂いか壊れた記録とみなす
EARLIEST_MS = round(datetime(2020, 1, 1, tzinfo=UTC).timestamp() * 1000)
LATEST_MS = round(datetime(2100, 1, 1, tzinfo=UTC).timestamp() * 1000)


@dataclass(slots=True)
class ReadResult:
    """1ファイルを読んだ結果。next_offset は次に読み始める位置、broken は壊れた行の終わりの位置。"""

    next_offset: int
    records: list[UsageRecord] = field(default_factory=list)
    totals: list[SessionTotal] = field(default_factory=list)
    broken: list[int] = field(default_factory=list)


class Reader(Protocol):
    @property
    def tool(self) -> str: ...

    def files(self) -> Iterable[Path]:
        """記録ファイルの一覧。"""
        ...

    def read(self, path: Path, offset: int) -> ReadResult:
        """offset から後ろを読む。読めないファイルは OSError を出す。"""
        ...


def find_files(root: Path, suffix: str) -> list[Path]:
    """root の下で名前が suffix で終わるファイル。探す間に消えたフォルダは飛ばす。"""
    return sorted(
        Path(folder, name)
        for folder, _, names in os.walk(root)
        for name in names
        if name.endswith(suffix)
    )


def iter_lines(path: Path, offset: int) -> Iterator[tuple[bytes, int]]:
    """offset から1行ずつ、（行、その行まで読み終えた位置）を返す。

    改行のない行は書きかけかもしれないので、位置を進めずに返し、そこで終わる（読む間に続きが
    書かれることがある）。次回もう一度読まれるが、鍵で重複を防げる。
    offset が行の先頭でなければ、別の内容に替わったとみなし最初から読む。
    最初に空の行を1つ返し、実際に読み始めた位置を伝える。
    """
    with path.open("rb") as file:
        if offset > 0:
            file.seek(offset - 1)
            if file.read(1) != b"\n":  # 短くなったファイルは空が返る
                file.seek(0)
                offset = 0
        yield b"", offset
        for line in file:
            if not line.endswith(b"\n"):
                yield line, offset
                return
            offset += len(line)
            yield line, offset


def time_before(path: Path, end: int) -> int | None:
    """end より前にある、いちばん近い時刻のある行の時刻。後ろから、見つかるまで広げて読む。"""
    size = TAIL_BYTES
    with path.open("rb") as file:
        while True:
            start = max(0, end - size)
            file.seek(start)
            lines = file.read(end - start).split(b"\n")
            # 途中から読んだときの最初の行は、欠けているかもしれないので使わない
            for line in reversed(lines[1:] if start else lines):
                row = parse_object(line) if b'"timestamp"' in line else None
                when = None if row is None else timestamp_ms(row.get("timestamp"))
                if when is not None:
                    return when
            if not start:
                return None
            size *= 4


def parse_object(line: bytes) -> dict[str, Any] | None:
    """JSON のオブジェクトなら返す。壊れた行は None。"""
    try:
        value = json.loads(line)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def count(value: object, *, nullable: bool = False) -> int:
    """トークン数。項目がないときの None も含め、使えない値は ValueError にする。

    0にすると、記録の形が変わったときに気づけない。null が書かれうる項目だけ、nullable で0にする。
    """
    if value is None and nullable:
        return 0
    if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= MAX_COUNT:
        raise ValueError("トークン数として使えない値です")
    return value


def text(value: object) -> str:
    """文字列だけを通し、ほかは空にする。保存できない文字を含めば ValueError。"""
    if not isinstance(value, str):
        return ""
    value.encode()  # 対になっていないサロゲートがあると UnicodeEncodeError（ValueError の一種）
    return value


def mapping(value: object) -> dict[str, Any]:
    """入れ子の項目。ないときは空にする。別の形なら、count と同じ理由で ValueError。"""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("入れ子の形が違います")
    return value


def timestamp_ms(value: object) -> int | None:
    """ISO 8601 の時刻をミリ秒にする。時差のない時刻と、あり得ない時刻は使わない。"""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            return None
        value_ms = round(parsed.timestamp() * 1000)
    except (ValueError, OverflowError, OSError):
        return None
    return value_ms if EARLIEST_MS <= value_ms < LATEST_MS else None
