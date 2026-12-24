from __future__ import annotations

import os
from pathlib import Path
from typing import Any
from unittest import mock

import support
from support import append, dump, write
from tokenusage.collect import CollectResult, collect
from tokenusage.pricing import PriceTable
from tokenusage.readers.codex import CodexReader, default_root
from tokenusage.records import UsageRecord
from tokenusage.report import build_report
from tokenusage.store import Store

FAR_FUTURE = 10**15


def usage(
    total_input: int = 0, cached: int = 0, write: int = 0, output: int = 0, reasoning: int = 0
) -> dict[str, int]:
    return {
        "input_tokens": total_input,
        "cached_input_tokens": cached,
        "cache_write_input_tokens": write,
        "output_tokens": output,
        "reasoning_output_tokens": reasoning,
        "total_tokens": total_input + output,
    }


def codex_row(
    response_id: str = "resp_1",
    *,
    at: str = "2026-12-23T01:00:00.000Z",
    model: str | None = "gpt-6.2-sol",
    session: str = "session-1",
    thread: str = "thread-1",
    **tokens: int,
) -> dict[str, Any]:
    """公式ソースの RolloutLine と TokenUsageRecord の形。累計には大きな数を入れておく。"""
    payload: dict[str, Any] = {
        "thread_id": thread,
        "turn_id": "turn-1",
        "session_id": session,
        "root_turn_id": "turn-1",
        "response_id": response_id,
        "usage": usage(**tokens),
        "turn_token_usage": usage(total_input=70_000, output=7_000),
        "thread_token_usage": usage(total_input=900_000, output=90_000),
    }
    if model is not None:
        payload["model"] = model
    return {"timestamp": at, "ordinal": 3, "type": "token_usage_record", "payload": payload}


def turn_row(model: str, turn: str = "turn-1") -> dict[str, Any]:
    """ターンの設定の行（TurnContextItem）。使う項目だけ。"""
    return {
        "timestamp": "2026-12-23T00:59:59.000Z",
        "type": "turn_context",
        "payload": {"turn_id": turn, "model": model},
    }


def token_count_row() -> dict[str, Any]:
    info = {
        "total_token_usage": usage(total_input=900_000, output=90_000),
        "last_token_usage": usage(total_input=100, output=10),
        "model_context_window": 272_000,
    }
    return {
        "timestamp": "2026-12-23T01:00:01.000Z",
        "type": "event_msg",
        "payload": {"type": "token_count", "info": info, "rate_limits": None},
    }


class CodexCollectTest(support.TempDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.root = self.tmp / ".codex"
        self.log = self.root / "sessions" / "2026" / "12" / "23" / "rollout-a.jsonl"
        self.store = Store(self.tmp / "data" / "usage.db")

    def collect(self) -> CollectResult:
        return collect(self.store, [CodexReader(self.root)])

    def records(self) -> list[UsageRecord]:
        return list(self.store.records(0, FAR_FUTURE))

    def test_cache_is_inside_input_and_reasoning_is_inside_output(self) -> None:
        # 公式ソースのテスト（codex-api/src/sse/responses.rs）と同じ数
        row = codex_row(total_input=100, cached=40, write=60, output=10, reasoning=5)
        write(self.log, dump(row))
        write(
            self.root / "sessions" / "rollout-b.jsonl",
            dump(codex_row("resp_2", total_input=100, cached=30, write=20, output=10)),
        )
        self.collect()
        first, second = self.records()
        self.assertEqual(
            first,
            UsageRecord(
                tool="codex",
                key="resp_1",
                timestamp_ms=support.ms(support.jst("2026-12-23T10:00:00")),
                session_id="session-1",
                model="gpt-6.2-sol",
                input_tokens=0,
                cache_read_tokens=40,
                cache_write_5m_tokens=60,
                cache_write_1h_tokens=0,
                output_tokens=10,
                thinking_tokens=5,
            ),
        )
        self.assertEqual((second.input_tokens, second.prompt_tokens), (50, 100))
        self.assertEqual((first.total_tokens, second.total_tokens), (110, 110))

    def test_running_totals_are_not_added(self) -> None:
        rows = [
            codex_row("resp_1", total_input=100, output=10),
            token_count_row(),
            codex_row("resp_2", total_input=200, output=20),
            token_count_row(),
            token_count_row(),
        ]
        write(self.log, dump(*rows))
        self.assertEqual(self.collect(), CollectResult(files_read=1))
        self.assertEqual(sum(record.total_tokens for record in self.records()), 330)

    def test_rows_copied_to_a_forked_session_are_counted_once(self) -> None:
        original = codex_row(total_input=100, output=10)
        copied = codex_row(at="2026-12-24T01:00:00.000Z", total_input=100, output=10)
        fork = self.root / "sessions" / "2026" / "12" / "22" / "rollout-fork.jsonl"
        # 複写された側を先に読んでも、元の時刻が残る
        write(fork, dump(copied, codex_row("resp_2", session="session-2", output=1)))
        write(self.log, dump(original))
        self.collect()
        self.assertEqual([record.key for record in self.records()].count("resp_1"), 1)
        kept = next(record for record in self.records() if record.key == "resp_1")
        self.assertEqual(kept.timestamp_ms, support.ms(support.jst("2026-12-23T10:00:00")))
        self.assertEqual(sum(record.total_tokens for record in self.records()), 111)

    def test_model_can_change_in_a_session(self) -> None:
        rows = [
            codex_row("resp_1", model="gpt-6.2-sol", output=1),
            codex_row("resp_2", model="gpt-6-luna", output=2),
            codex_row("resp_3", model=None, output=3),
        ]
        write(self.log, dump(*rows))
        self.collect()
        self.assertEqual(
            {record.model: record.output_tokens for record in self.records()},
            {"gpt-6.2-sol": 1, "gpt-6-luna": 2, "unknown": 3},
        )

    def test_missing_model_is_taken_from_the_turn(self) -> None:
        # 0.153.0 から 0.173.0 までの形
        other = codex_row("resp_2", model=None, output=2)
        other["payload"]["turn_id"] = "turn-2"
        lost = codex_row("resp_3", model=None, output=3)
        lost["payload"]["turn_id"] = "turn-9"
        write(
            self.log,
            dump(
                turn_row("gpt-6.2-sol"),
                codex_row("resp_1", model=None, output=1),
                turn_row("gpt-6-luna", "turn-2"),
                other,
                lost,
                codex_row("resp_4", model="gpt-6.3-astra", output=4),  # 行の値を優先する
            ),
        )
        self.collect()
        self.assertEqual(
            {record.model: record.output_tokens for record in self.records()},
            {"gpt-6.2-sol": 1, "gpt-6-luna": 2, "unknown": 3, "gpt-6.3-astra": 4},
        )

    def test_turn_read_last_time_still_gives_the_model(self) -> None:
        write(self.log, dump(turn_row("gpt-6-luna"), turn_row("gpt-6.2-sol")))
        self.collect()
        append(self.log, dump(codex_row("resp_1", model=None, output=1)))
        self.collect()
        append(
            self.log,
            dump(turn_row("gpt-6-luna"), codex_row("resp_2", model=None, output=2)),
        )
        self.collect()
        self.assertEqual(
            {record.model: record.output_tokens for record in self.records()},
            {"gpt-6.2-sol": 1, "gpt-6-luna": 2},
        )

    def test_model_does_not_depend_on_where_reading_stopped(self) -> None:
        write(self.log, dump(turn_row("gpt-6-luna"), codex_row("resp_1", model=None, output=1)))
        self.collect()
        append(
            self.log,
            dump(
                codex_row("resp_2", model=None, output=2),
                turn_row("gpt-6.2-sol"),  # resp_2 より後の設定は、resp_2 には使わない
                codex_row("resp_3", model=None, output=3),
            ),
        )
        self.collect()
        self.assertEqual(
            {record.key: record.model for record in self.records()},
            {"resp_1": "gpt-6-luna", "resp_2": "gpt-6-luna", "resp_3": "gpt-6.2-sol"},
        )

    def test_newly_read_turn_wins_over_the_one_read_last_time(self) -> None:
        write(self.log, dump(turn_row("gpt-6-luna"), turn_row("gpt-6-luna", "turn-2")))
        self.collect()
        other = codex_row("resp_1", model=None, output=1)
        other["payload"]["turn_id"] = "turn-2"  # 前回までの部分を探し直すきっかけになる
        append(
            self.log,
            dump(turn_row("gpt-6.2-sol"), other, codex_row("resp_2", model=None, output=2)),
        )
        self.collect()
        self.assertEqual(
            {record.key: record.model for record in self.records()},
            {"resp_1": "gpt-6-luna", "resp_2": "gpt-6.2-sol"},
        )

    def test_known_model_replaces_unknown_in_any_order(self) -> None:
        unknown, known = codex_row(model=None, output=1), codex_row(output=1)
        for name, rows in (("a", (unknown, known)), ("b", (known, unknown))):
            store = Store(self.tmp / name / "usage.db")
            write(self.log, dump(*rows))
            collect(store, [CodexReader(self.root)])
            self.assertEqual(
                [record.model for record in store.records(0, FAR_FUTURE)], ["gpt-6.2-sol"]
            )

    def test_archived_sessions_are_read_and_moving_does_not_double(self) -> None:
        write(self.log, dump(codex_row(output=1)))
        self.collect()
        archived = self.root / "archived_sessions" / self.log.name
        archived.parent.mkdir()
        self.log.rename(archived)
        append(archived, dump(codex_row("resp_2", output=2)))
        write(self.root / "history.jsonl", dump(codex_row("resp_3", output=4)))  # 対象外の場所
        self.collect()
        self.assertEqual(sorted(record.output_tokens for record in self.records()), [1, 2])

    def test_broken_rows_are_counted_and_conversation_is_ignored(self) -> None:
        no_id = codex_row("", output=1)
        no_time = codex_row("resp_2", at="", output=1)
        no_usage = codex_row("resp_3")
        no_usage["payload"]["usage"] = None
        too_big = codex_row("resp_4", output=10**13)
        talk = {"type": "response_item", "payload": {"text": "SECRET token_usage_record"}}
        data = dump(no_id, no_time, no_usage, too_big, talk) + b'{"token_usage_record"\n'
        write(self.log, data + dump(codex_row("resp_5", output=5)))
        self.assertEqual(self.collect(), CollectResult(files_read=1, broken_lines=5))
        self.assertEqual(self.store.broken_lines(), {"codex": 5})
        self.assertEqual([record.key for record in self.records()], ["resp_5"])

    def test_changed_shapes_are_never_counted_as_zero(self) -> None:
        for name, value in (
            ("input_tokens", "1"),
            ("input_tokens", None),
            ("output_tokens", -1),
            ("output_tokens", None),
            ("cached_input_tokens", 1.5),
            ("cached_input_tokens", None),
            ("cache_write_input_tokens", True),
            ("cache_write_input_tokens", None),
            ("reasoning_output_tokens", [1]),
            ("reasoning_output_tokens", None),
        ):
            with self.subTest(name=name, value=value):
                self.store = Store(self.tmp / f"{name}-{value}.db")
                odd = codex_row("odd", total_input=1, output=1)
                odd["payload"]["usage"][name] = value
                write(self.log, dump(odd, codex_row("good", output=5)))
                self.assertEqual(self.collect().broken_lines, 1)
                self.assertEqual([record.key for record in self.records()], ["good"])

    def test_renamed_fields_are_never_counted_as_zero(self) -> None:
        for name in (
            "input_tokens",
            "cached_input_tokens",
            "cache_write_input_tokens",
            "output_tokens",
            "reasoning_output_tokens",
        ):
            with self.subTest(name):
                self.store = Store(self.tmp / f"{name}.db")
                odd = codex_row("odd", total_input=9, cached=4, write=3, output=5, reasoning=2)
                fields = odd["payload"]["usage"]
                fields["renamed"] = fields.pop(name)
                write(self.log, dump(odd, codex_row("good", output=5)))
                self.assertEqual(self.collect().broken_lines, 1)
                self.assertEqual([record.key for record in self.records()], ["good"])

    def test_payload_of_another_shape_does_not_stop_reading(self) -> None:
        turn = turn_row("gpt-6-luna") | {"payload": ["turn-1"]}
        row = codex_row("odd") | {"payload": "usage"}
        write(self.log, dump(turn, row, codex_row("good", model=None, output=5)))
        self.assertEqual(self.collect().broken_lines, 1)
        self.assertEqual([(r.key, r.model) for r in self.records()], [("good", "unknown")])

    def test_moving_to_the_archive_does_not_count_broken_lines_twice(self) -> None:
        write(self.log, dump(codex_row("", output=1), codex_row("resp_1", output=5)))
        self.collect()
        archived = self.root / "archived_sessions" / self.log.name
        archived.parent.mkdir()
        self.log.rename(archived)
        self.assertEqual(self.collect().broken_lines, 1)  # 場所が変わったので最初から読む
        self.assertEqual(self.store.broken_lines(), {"codex": 1})

    def test_half_written_row_is_read_again(self) -> None:
        row = dump(codex_row(output=1))
        write(self.log, row[:-20])
        self.assertEqual(self.collect().broken_lines, 0)
        append(self.log, row[-20:])
        self.collect()
        self.assertEqual(len(self.records()), 1)

    def test_parts_larger_than_the_whole_are_broken(self) -> None:
        # 入力や出力が内数を含まない形に変わると、合計も金額も決められない
        odd_parts: dict[str, dict[str, Any]] = {
            "cache read": {"total_input": 10, "cached": 11},
            "cache read and write": {"total_input": 10, "cached": 6, "write": 5},
            "reasoning": {"output": 2, "reasoning": 3},
        }
        for name, tokens in odd_parts.items():
            with self.subTest(name):
                self.store = Store(self.tmp / f"{name}.db")
                write(self.log, dump(codex_row("odd", **tokens), codex_row("good", output=5)))
                self.assertEqual(self.collect().broken_lines, 1)
                self.assertEqual([record.key for record in self.records()], ["good"])

    def test_parts_can_be_as_large_as_the_whole(self) -> None:
        write(self.log, dump(codex_row(total_input=9, cached=4, write=5, output=2, reasoning=2)))
        self.assertEqual(self.collect().broken_lines, 0)
        (record,) = self.records()
        self.assertEqual((record.input_tokens, record.total_tokens), (0, 11))
        self.assertEqual(record.thinking_tokens, 2)

    def test_thread_is_used_when_session_is_missing(self) -> None:
        row = codex_row(output=1)
        del row["payload"]["session_id"]
        write(self.log, dump(row))
        self.collect()
        self.assertEqual([record.session_id for record in self.records()], ["thread-1"])

    def test_folder_can_be_configured(self) -> None:
        with mock.patch.dict(os.environ, {"CODEX_HOME": str(self.tmp)}):
            self.assertEqual(default_root(), self.tmp)
        with mock.patch.dict(os.environ, {"CODEX_HOME": ""}):
            self.assertEqual(default_root(), Path.home() / ".codex")

    def test_report_shows_codex_beside_claude_code(self) -> None:
        now = support.jst("2026-12-23T10:30:00")
        prices = PriceTable.load(support.PRICING_PATH)

        def codex() -> dict[str, Any]:
            report = build_report(self.store, prices, "24h", now, support.JST)
            tools: list[dict[str, Any]] = report["tools"]
            return next(tool for tool in tools if tool["id"] == "codex")

        self.assertEqual(codex()["status"], "no_records")
        write(self.log, dump(codex_row(total_input=100, cached=40, output=10)))
        self.collect()
        shown = codex()
        self.assertEqual((shown["status"], shown["tokens"], shown["sessions"]), ("ok", 110, 1))
