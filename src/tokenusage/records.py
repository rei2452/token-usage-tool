"""読み取り、保存、集計が共通で使う、使用量の形。"""

from __future__ import annotations

from dataclasses import dataclass

UNKNOWN_MODEL = "unknown"  # 記録にモデル名がないとき


@dataclass(frozen=True, slots=True)
class UsageRecord:
    """1回の API 応答の使用量。会話の本文とフォルダ名は持たない。"""

    tool: str
    key: str  # 重複を防ぐ鍵
    timestamp_ms: int
    session_id: str
    model: str
    input_tokens: int  # キャッシュを含まない入力
    cache_read_tokens: int
    cache_write_5m_tokens: int  # 短い保存期間の書き込み。Codex（30分）もここに入れる
    cache_write_1h_tokens: int
    output_tokens: int
    thinking_tokens: int  # output_tokens の内数
    fast: bool = False

    @property
    def cache_write_tokens(self) -> int:
        return self.cache_write_5m_tokens + self.cache_write_1h_tokens

    @property
    def prompt_tokens(self) -> int:
        """キャッシュ込みの入力。長い入力の単価の境目に使う。"""
        return self.input_tokens + self.cache_read_tokens + self.cache_write_tokens

    @property
    def total_tokens(self) -> int:
        """処理トークン。思考は出力に含まれるので足さない。"""
        return self.prompt_tokens + self.output_tokens


@dataclass(frozen=True, slots=True)
class SessionTotal:
    """ツールが記録した、start_ms から timestamp_ms までのセッションの累計。"""

    tool: str
    session_id: str
    start_ms: int
    timestamp_ms: int
    tokens: int
    cost_usd: float | None  # 金額のわからないモデルを含むときは None
