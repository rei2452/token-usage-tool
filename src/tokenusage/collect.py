"""記録ファイルの新しい部分だけを読み、保存する。"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from tokenusage.readers.base import Reader
from tokenusage.store import Store


@dataclass(slots=True)
class CollectResult:
    files_read: int = 0
    files_failed: int = 0
    broken_lines: int = 0


def collect(store: Store, readers: Iterable[Reader]) -> CollectResult:
    result = CollectResult()
    offsets = store.offsets()
    for reader in readers:
        for path in reader.files():
            offset = offsets.get(store.file_key(path), 0)
            try:
                if path.stat().st_size == offset:
                    continue
                read = reader.read(path, offset)
            except OSError:  # 読む間に消えた、ほかのプログラムが使用中など。次回また試す
                result.files_failed += 1
                continue
            broken = [(reader.tool, position) for position in read.broken]
            store.save(path, read.records, read.next_offset, broken, read.totals)
            result.files_read += 1
            result.broken_lines += len(read.broken)
    return result
