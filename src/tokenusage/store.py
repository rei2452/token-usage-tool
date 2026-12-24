"""使用量の保存（SQLite）。元の記録が消えた後も過去分を残す。"""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import closing
from dataclasses import astuple, fields
from pathlib import Path

from tokenusage.records import UsageRecord

# usage の列は UsageRecord の項目と同じ名前、同じ順番にする
COLUMNS = [item.name for item in fields(UsageRecord)]
SCHEMA = """
CREATE TABLE IF NOT EXISTS usage (
    tool TEXT NOT NULL,
    key TEXT NOT NULL,
    timestamp_ms INTEGER NOT NULL,
    session_id TEXT NOT NULL,
    model TEXT NOT NULL,
    input_tokens INTEGER NOT NULL,
    cache_read_tokens INTEGER NOT NULL,
    cache_write_5m_tokens INTEGER NOT NULL,
    cache_write_1h_tokens INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    thinking_tokens INTEGER NOT NULL,
    fast INTEGER NOT NULL,
    PRIMARY KEY (tool, key)
);
CREATE INDEX IF NOT EXISTS usage_time ON usage (timestamp_ms);
CREATE TABLE IF NOT EXISTS files (
    path_hash TEXT PRIMARY KEY,
    next_offset INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS broken (
    tool TEXT NOT NULL,
    name_hash TEXT NOT NULL,
    position INTEGER NOT NULL,
    PRIMARY KEY (tool, name_hash, position)
);
"""

# 同じ応答が何度来ても、出力が最大の行（同じなら最も早い行）が残る。それも同じなら残りの列の
# 大きい方とし、読む順番に左右されないようにする。モデル名は、分からない行より分かる行を残す
UPSERT = """
INSERT INTO usage VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT (tool, key) DO UPDATE SET
    timestamp_ms = excluded.timestamp_ms,
    session_id = excluded.session_id,
    model = excluded.model,
    input_tokens = excluded.input_tokens,
    cache_read_tokens = excluded.cache_read_tokens,
    cache_write_5m_tokens = excluded.cache_write_5m_tokens,
    cache_write_1h_tokens = excluded.cache_write_1h_tokens,
    output_tokens = excluded.output_tokens,
    thinking_tokens = excluded.thinking_tokens,
    fast = excluded.fast
WHERE (excluded.output_tokens, -excluded.timestamp_ms, excluded.input_tokens,
       excluded.cache_read_tokens, excluded.cache_write_5m_tokens,
       excluded.cache_write_1h_tokens, excluded.thinking_tokens, excluded.fast,
       excluded.model <> 'unknown', excluded.session_id, excluded.model)
    > (usage.output_tokens, -usage.timestamp_ms, usage.input_tokens,
       usage.cache_read_tokens, usage.cache_write_5m_tokens,
       usage.cache_write_1h_tokens, usage.thinking_tokens, usage.fast,
       usage.model <> 'unknown', usage.session_id, usage.model)
"""


class Store:
    """呼び出しごとに接続を開くので、複数のスレッドから使える。"""

    def __init__(self, path: Path) -> None:
        self._path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection:
            connection.executescript(SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self._path, timeout=30)

    @staticmethod
    def file_key(path: Path) -> str:
        """フォルダ名を保存しないよう、ファイルの場所はハッシュにする。"""
        return hashlib.sha256(str(path).encode("utf-8", "surrogatepass")).hexdigest()

    def offsets(self) -> dict[str, int]:
        """ファイルごとの読み終えた位置。鍵は file_key。"""
        with closing(self._connect()) as connection:
            return dict(connection.execute("SELECT path_hash, next_offset FROM files"))

    def save(
        self,
        path: Path,
        records: Iterable[UsageRecord],
        next_offset: int,
        broken: Iterable[tuple[str, int]] = (),
    ) -> None:
        """1ファイルぶんの使用量、読み終えた位置、壊れた行（ツールと位置）を、まとめて確定する。"""
        # 最初から読み直しても、別のフォルダへ移っても同じ行と分かるよう、名前と位置で覚える
        name_hash = self.file_key(Path(path.name))
        with closing(self._connect()) as connection, connection:
            connection.executemany(UPSERT, map(astuple, records))
            connection.executemany(
                "INSERT OR IGNORE INTO broken VALUES (?, ?, ?)",
                [(tool, name_hash, position) for tool, position in broken],
            )
            connection.execute(
                "INSERT INTO files VALUES (?, ?) "
                "ON CONFLICT (path_hash) DO UPDATE SET next_offset = excluded.next_offset",
                (self.file_key(path), next_offset),
            )

    def broken_lines(self) -> dict[str, int]:
        """これまでに見つけた壊れた行の数。鍵はツール。"""
        with closing(self._connect()) as connection:
            return dict(connection.execute("SELECT tool, COUNT(*) FROM broken GROUP BY tool"))

    def tools(self) -> set[str]:
        """1件でも記録のあるツール。"""
        with closing(self._connect()) as connection:
            return {row[0] for row in connection.execute("SELECT DISTINCT tool FROM usage")}

    def first_timestamp_ms(self) -> int | None:
        with closing(self._connect()) as connection:
            value = connection.execute("SELECT MIN(timestamp_ms) FROM usage").fetchone()[0]
            return None if value is None else int(value)

    def records(self, start_ms: int, end_ms: int) -> Iterator[UsageRecord]:
        """start_ms 以上 end_ms 以下の使用量を、時刻の順に返す。"""
        with closing(self._connect()) as connection:
            cursor = connection.execute(
                "SELECT * FROM usage WHERE timestamp_ms BETWEEN ? AND ? ORDER BY timestamp_ms",
                (start_ms, end_ms),
            )
            for row in cursor:
                values = dict(zip(COLUMNS, row, strict=True))
                values["fast"] = bool(values["fast"])
                yield UsageRecord(**values)
