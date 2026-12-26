"""テスト共通の部品。src を読めるようにし、見本の記録を作る。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

JST = timezone(timedelta(hours=9))
PRICING_PATH = ROOT / "config" / "pricing.json"


class TempDirTestCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name)


def jst(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=JST)


def ms(when: datetime) -> int:
    return round(when.timestamp() * 1000)


def claude_row(
    message_id: str | None = "msg_1",
    request_id: str | None = "req_1",
    *,
    at: str = "2026-12-23T01:00:00.000Z",
    session: str = "session-1",
    model: str = "claude-opus-5-6",
    uuid: str = "uuid-1",
    **usage: Any,
) -> dict[str, Any]:
    return {
        "type": "assistant",
        "uuid": uuid,
        "requestId": request_id,
        "sessionId": session,
        "timestamp": at,
        "cwd": "D:/SECRET-FOLDER",
        "message": {
            "id": message_id,
            "model": model,
            "content": [{"type": "text", "text": "SECRET-BODY"}],
            "usage": {
                "input_tokens": 0,
                "cache_read_input_tokens": 0,
                "cache_creation_input_tokens": 0,
                "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 0},
                "output_tokens": 0,
                **usage,
            },
        },
    }


def total_row(tokens: int = 4, cost: object = 0.5, **changes: Any) -> dict[str, Any]:
    """Claude Code が書く、セッションの累計の行。入っている時刻は、数え始めた時刻だけ。"""
    usage = {
        "inputTokens": 1,
        "cacheReadInputTokens": tokens - 3,
        "cacheCreationInputTokens": 1,
        "outputTokens": 1,
    }
    row = {"type": "cost-state", "sessionId": "session-1", "totalCostUSD": cost}
    row["startTime"] = ms(jst("2026-12-01T00:00:00"))
    return row | {"modelUsage": {"claude-opus-5-6": usage}} | changes


def dump(*rows: dict[str, Any]) -> bytes:
    return b"".join(json.dumps(row).encode() + b"\n" for row in rows)


def write(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def append(path: Path, data: bytes) -> None:
    with path.open("ab") as file:
        file.write(data)
