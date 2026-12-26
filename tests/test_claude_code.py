from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest import mock

import support
from support import claude_row, dump, jst, ms, total_row, write
from tokenusage.collect import CollectResult, collect
from tokenusage.readers import claude_code
from tokenusage.readers.base import iter_lines
from tokenusage.readers.claude_code import ClaudeCodeReader, default_root
from tokenusage.records import UsageRecord
from tokenusage.store import Store

FAR_FUTURE = 10**15


class ClaudeCodeCollectTest(support.TempDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.root = self.tmp / "projects"
        self.log = self.root / "D--work" / "session-1.jsonl"
        self.database = self.tmp / "data" / "usage.db"
        self.store = Store(self.database)

    def collect(self) -> CollectResult:
        return collect(self.store, [ClaudeCodeReader(self.root)])

    def records(self) -> list[UsageRecord]:
        return list(self.store.records(0, FAR_FUTURE))

    def test_reads_every_field(self) -> None:
        row = claude_row(
            input_tokens=1,
            cache_read_input_tokens=2,
            cache_creation_input_tokens=7,
            cache_creation={"ephemeral_5m_input_tokens": 3, "ephemeral_1h_input_tokens": 4},
            output_tokens=50,
            output_tokens_details={"thinking_tokens": 6},
            speed="fast",
        )
        write(self.log, dump(row))
        self.collect()
        self.assertEqual(
            self.records(),
            [
                UsageRecord(
                    tool="claude-code",
                    key="msg_1:req_1",
                    timestamp_ms=support.ms(support.jst("2026-12-23T10:00:00")),
                    session_id="session-1",
                    model="claude-opus-5-6",
                    input_tokens=1,
                    cache_read_tokens=2,
                    cache_write_5m_tokens=3,
                    cache_write_1h_tokens=4,
                    output_tokens=50,
                    thinking_tokens=6,
                    fast=True,
                )
            ],
        )
        self.assertEqual(self.records()[0].total_tokens, 60)

    def test_repeated_rows_count_once_and_largest_output_wins(self) -> None:
        rows = [
            claude_row(output_tokens=5, at="2026-12-23T01:00:00Z"),
            claude_row(output_tokens=90, input_tokens=3, at="2026-12-23T01:00:02Z"),
            claude_row(output_tokens=90, input_tokens=3, at="2026-12-23T01:00:01Z"),
            claude_row(output_tokens=7, at="2026-12-23T01:00:03Z"),
        ]
        expected_time = support.ms(support.jst("2026-12-23T10:00:01"))
        for name, ordered in (("forward", rows), ("backward", rows[::-1])):
            with self.subTest(name):
                self.store = Store(self.tmp / f"{name}.db")
                write(self.log, dump(*ordered))
                self.collect()
                (record,) = self.records()
                self.assertEqual((record.output_tokens, record.input_tokens), (90, 3))
                self.assertEqual(record.timestamp_ms, expected_time)

    def test_same_message_in_two_files_counts_once(self) -> None:
        write(self.log, dump(claude_row(output_tokens=5)))
        write(self.root / "other" / "copy.jsonl", dump(claude_row(output_tokens=5)))
        self.collect()
        self.assertEqual(len(self.records()), 1)

    def test_one_id_is_enough_to_remove_duplicates(self) -> None:
        for name, ids in (("no request ID", ("msg_1", None)), ("no message ID", (None, "req_1"))):
            with self.subTest(name):
                self.store = Store(self.tmp / f"{name}.db")
                # uuid は行ごとに違うので、鍵に使うと同じ応答を2回数えてしまう
                rows = [claude_row(*ids, uuid=uuid, output_tokens=5) for uuid in ("a", "b")]
                write(self.log, dump(*rows, claude_row("msg_2", "req_2", output_tokens=3)))
                self.assertEqual(self.collect().broken_lines, 0)
                self.assertEqual(sorted(r.output_tokens for r in self.records()), [3, 5])

    def test_rows_without_any_id_are_broken(self) -> None:
        write(self.log, dump(*(claude_row(None, None, uuid=uuid) for uuid in ("a", "b"))))
        self.assertEqual(self.collect().broken_lines, 2)
        self.assertEqual(self.records(), [])

    def test_skips_rows_that_are_not_real_responses(self) -> None:
        user = claude_row(output_tokens=1) | {"type": "user", "note": "assistant"}
        write(self.log, dump(user, claude_row(model="<synthetic>", output_tokens=1)))
        self.assertEqual(self.collect().broken_lines, 0)
        self.assertEqual(self.records(), [])

    def test_rows_without_a_model_are_counted_as_unknown(self) -> None:
        rows = [claude_row(f"msg_{i}", output_tokens=5) for i in range(3)]
        del rows[0]["message"]["model"]
        rows[1]["message"]["model"] = None
        rows[2]["message"]["model"] = ["claude-opus-5-6"]
        write(self.log, dump(*rows))
        self.assertEqual(self.collect().broken_lines, 0)
        self.assertEqual([(r.model, r.output_tokens) for r in self.records()], [("unknown", 5)] * 3)

    def assert_only_this_row_is_broken(self, name: str, row: dict[str, Any]) -> None:
        self.store = Store(self.tmp / f"{name}.db")
        write(self.log, dump(row, claude_row("good", output_tokens=5)))
        self.assertEqual(self.collect().broken_lines, 1)
        self.assertEqual([r.key for r in self.records()], ["good:req_1"])

    def test_cache_writes_that_do_not_match_the_total_are_broken(self) -> None:
        # 5分と1時間は単価が違うので、どちらか分からない分が残ると金額を決められない
        details: dict[str, dict[str, int] | None] = {
            "no breakdown": None,
            "unknown lifetime": {
                "ephemeral_5m_input_tokens": 4,
                "ephemeral_1h_input_tokens": 0,
                "ephemeral_24h_input_tokens": 7,
            },
            "more than the total": {"ephemeral_5m_input_tokens": 12},
        }
        for name, detail in details.items():
            with self.subTest(name):
                row = claude_row("odd", cache_creation_input_tokens=11, cache_creation=detail)
                self.assert_only_this_row_is_broken(name, row)

    def test_broken_rows_are_counted_and_do_not_stop_reading(self) -> None:
        broken = (
            b'{"type":"assistant","usage":\n'
            b'["assistant","usage"]\n'
            b'{"type":"assistant","message":"usage"}\n'
            b"\xff\xfe\n\n"
        )
        no_time = claude_row(message_id="msg_2", at="yesterday", output_tokens=1)
        odd_values = claude_row(message_id="msg_3", input_tokens="9", output_tokens=-4)
        write(self.log, broken + dump(no_time, odd_values, claude_row(output_tokens=8)))
        result = self.collect()
        self.assertEqual(result.broken_lines, 5)
        self.assertEqual([r.total_tokens for r in self.records()], [8])

    def test_changed_shapes_are_never_counted_as_zero(self) -> None:
        odd_usages: dict[str, dict[str, Any]] = {
            "text": {"input_tokens": "9"},
            "negative": {"output_tokens": -1},
            "fraction": {"output_tokens": 1.5},
            "true": {"output_tokens": True},
            "no input": {"input_tokens": None},
            "no output": {"output_tokens": None},
            "cache read": {"cache_read_input_tokens": "1"},
            "cache write": {"cache_creation_input_tokens": [1]},
            "cache write group": {"cache_creation": [1]},
            "cache write part": {"cache_creation": {"ephemeral_1h_input_tokens": "1"}},
            "thinking group": {"output_tokens_details": "1"},
            "thinking part": {"output_tokens_details": {"thinking_tokens": -1}},
            "more thinking than output": {
                "output_tokens": 2,
                "output_tokens_details": {"thinking_tokens": 3},
            },
        }
        rows = {name: claude_row("odd", **usage) for name, usage in odd_usages.items()}
        for name, usage in (("no usage", None), ("empty usage", {}), ("usage is a list", [1])):
            rows[name] = claude_row("odd")
            rows[name]["message"]["usage"] = usage
        rows["usage was renamed"] = claude_row("odd")
        rows["usage was renamed"]["message"]["tokens"] = rows["usage was renamed"]["message"].pop(
            "usage"
        )
        rows["no message"] = claude_row("odd") | {"message": None}
        rows["no cache write total"] = claude_row("odd")
        del rows["no cache write total"]["message"]["usage"]["cache_creation_input_tokens"]
        for name, row in rows.items():
            with self.subTest(name):
                self.assert_only_this_row_is_broken(name, row)

    def test_renamed_fields_are_never_counted_as_zero(self) -> None:
        for path in (
            "input_tokens",
            "cache_read_input_tokens",
            "cache_creation_input_tokens",
            "cache_creation",
            "cache_creation.ephemeral_5m_input_tokens",
            "cache_creation.ephemeral_1h_input_tokens",
            "output_tokens",
            "output_tokens_details.thinking_tokens",
        ):
            with self.subTest(path):
                row = claude_row(
                    "odd",
                    input_tokens=1,
                    cache_read_input_tokens=2,
                    cache_creation_input_tokens=7,
                    cache_creation={"ephemeral_5m_input_tokens": 3, "ephemeral_1h_input_tokens": 4},
                    output_tokens=50,
                    output_tokens_details={"thinking_tokens": 6},
                )
                *groups, name = path.split(".")
                fields = row["message"]["usage"]
                for group in groups:
                    fields = fields[group]
                fields["renamed"] = fields.pop(name)
                self.assert_only_this_row_is_broken(path, row)

    def test_null_counts_and_missing_thinking_details_are_zero(self) -> None:
        names = (
            "cache_read_input_tokens",
            "cache_creation_input_tokens",
            "cache_creation",
            "output_tokens_details",
        )
        nulls: dict[str, Any] = dict.fromkeys(names)
        write(self.log, dump(claude_row("a", output_tokens=5), claude_row("b", **nulls)))
        self.assertEqual(self.collect().broken_lines, 0)
        self.assertEqual([r.total_tokens for r in self.records()], [5, 0])

    def test_all_output_can_be_thinking(self) -> None:
        detail = {"thinking_tokens": 4}
        write(self.log, dump(claude_row(output_tokens=4, output_tokens_details=detail)))
        self.assertEqual(self.collect().broken_lines, 0)
        self.assertEqual([r.thinking_tokens for r in self.records()], [4])

    def test_clearing_the_positions_reads_fixed_rows_again(self) -> None:
        """読めない行を読めるように直したあと、残っている記録を最初から読み直す手順。"""
        write(self.log, dump(claude_row("old", output_tokens=5)))
        self.collect()
        support.append(self.log, dump(claude_row("new", output_tokens=6)))
        with mock.patch("tokenusage.readers.claude_code._record", return_value=None):  # 直す前
            self.collect()
        self.assertEqual(self.collect(), CollectResult())  # 直しただけでは読み直さない
        self.assertEqual(self.store.broken_lines(), {"claude-code": 1})
        with closing(sqlite3.connect(self.database)) as connection, connection:
            connection.execute("DELETE FROM files")
            connection.execute("DELETE FROM broken")
        self.collect()
        self.assertEqual(self.store.broken_lines(), {})
        self.assertEqual(sorted(r.output_tokens for r in self.records()), [5, 6])

    def test_rebuilding_after_changing_how_saved_rows_are_read(self) -> None:
        """ID や数字の読み方を変えたあと、新しい保存先に作り直す手順。"""
        read = claude_code._record

        def changed(row: dict[str, Any]) -> UsageRecord | None:
            """直したあとの読み方。鍵は uuid、出力は1少なく、msg_2 は読めない行とする。"""
            record = read(row)
            if record is None or row["message"]["id"] == "msg_2":
                return None
            return replace(record, key=row["uuid"], output_tokens=record.output_tokens - 1)

        rows = [
            claude_row(f"msg_{i}", f"req_{i}", uuid=f"uuid-{i}", output_tokens=5)
            for i in range(1, 4)
        ]
        kept = rows[:2]
        write(self.log, dump(*kept))
        gone = write(self.root / "gone.jsonl", dump(rows[2]))
        self.collect()
        gone.unlink()
        before = self.records()
        self.store = Store(self.tmp / "new.db")
        with mock.patch.object(claude_code, "_record", changed):
            self.collect()  # 残っている記録から作り直す
        found = {i for row in kept for i in (row["message"]["id"], row["requestId"], row["uuid"])}
        self.store.save(gone, [r for r in before if found.isdisjoint(r.key.split(":"))], 0)
        self.assertEqual(
            sorted((r.key, r.output_tokens) for r in self.records()),
            [("msg_3:req_3", 5), ("uuid-1", 4)],
        )
        self.assertEqual(self.store.broken_lines(), {"claude-code": 1})

    def test_broken_lines_are_remembered_without_counting_twice(self) -> None:
        def broken() -> int:
            return Store(self.database).broken_lines().get("claude-code", 0)

        odd = [claude_row(f"odd_{i}", output_tokens="1") for i in range(3)]
        write(self.log, dump(odd[0], claude_row(output_tokens=5)))
        self.collect()
        self.assertEqual(broken(), 1)
        self.collect()  # 新しい行がなくても、前に見つけた分を忘れない
        self.assertEqual(broken(), 1)
        support.append(self.log, dump(odd[1]))
        self.collect()
        self.assertEqual(broken(), 2)
        write(self.log, dump(odd[0]))  # 短くなったファイルは最初から読み直す
        self.collect()
        self.assertEqual(broken(), 2)
        write(self.root / "other" / "session-2.jsonl", dump(odd[2]))
        self.collect()
        self.assertEqual(broken(), 3)

    def test_database_made_before_broken_lines_were_stored_still_works(self) -> None:
        write(self.log, dump(claude_row(output_tokens=5)))
        self.collect()
        with closing(sqlite3.connect(self.database)) as connection:
            connection.execute("DROP TABLE broken")
        self.store = Store(self.database)
        self.assertEqual(self.store.broken_lines(), {})
        support.append(self.log, dump(claude_row("odd", output_tokens="1")))
        self.assertEqual(self.collect(), CollectResult(files_read=1, broken_lines=1))
        self.assertEqual(self.store.broken_lines(), {"claude-code": 1})
        self.assertEqual([r.output_tokens for r in self.records()], [5])

    def totals(self) -> list[tuple[str, int, int, float | None]]:
        """累計を、セッション、時刻（2026-12-23T01:00Z からの秒数）、トークン、金額で返す。"""
        first = ms(jst("2026-12-23T10:00:00"))
        return [
            (t.session_id, (t.timestamp_ms - first) // 1000, t.tokens, t.cost_usd)
            for t in self.store.session_totals(FAR_FUTURE)
        ]

    def test_session_totals_take_the_time_of_the_line_before(self) -> None:
        late = claude_row("late", at="2026-12-23T01:00:09.000Z", output_tokens=5)
        near = {"type": "user", "timestamp": "2026-12-23T01:00:07.000Z"}
        write(self.log, dump(late, near, {"type": "mode"}, total_row(100, 1.5)))
        self.assertEqual(self.collect(), CollectResult(files_read=1))
        self.assertEqual(self.totals(), [("session-1", 7, 100, 1.5)])
        self.assertEqual([r.output_tokens for r in self.records()], [5])

    def test_session_totals_read_later_get_the_same_time(self) -> None:
        filler = {"type": "user", "text": "x" * 200_000}  # 後ろから読む大きさより長い
        write(self.log, dump(claude_row(output_tokens=5), filler))
        self.collect()
        support.append(self.log, dump(total_row(100, 1.5)))
        self.collect()
        self.assertEqual(self.totals(), [("session-1", 0, 100, 1.5)])
        with closing(sqlite3.connect(self.database)) as connection, connection:
            connection.execute("DELETE FROM files")
        self.collect()
        self.assertEqual(self.totals(), [("session-1", 0, 100, 1.5)])

    def test_larger_session_total_at_the_same_time_wins(self) -> None:
        for rows in ((total_row(100, 1), total_row(90, 2)), (total_row(90, 2), total_row(100, 1))):
            with self.subTest(rows[0]["totalCostUSD"]):
                self.store = Store(self.tmp / f"{rows[0]['totalCostUSD']}.db")
                write(self.log, dump(claude_row(output_tokens=5), *rows))
                self.collect()
                self.assertEqual(self.totals(), [("session-1", 0, 100, 1.0)])

    def test_session_total_keeps_when_its_count_started(self) -> None:
        start = ms(jst("2026-12-23T09:59:00"))
        write(self.log, dump(claude_row(), total_row(90), total_row(100, startTime=start)))
        self.collect()
        self.assertEqual([t.start_ms for t in self.store.session_totals(FAR_FUTURE)], [start])

    def test_same_session_total_keeps_the_later_start_in_any_order(self) -> None:
        early, late = (ms(jst(f"2026-12-23T09:{minute}:00")) for minute in (10, 50))
        for number, starts in enumerate(((early, late), (late, early))):
            with self.subTest(number):
                self.store = Store(self.tmp / f"start-{number}.db")
                write(self.log, dump(claude_row(), *(total_row(startTime=at) for at in starts)))
                self.collect()
                totals = self.store.session_totals(FAR_FUTURE)
                self.assertEqual([total.start_ms for total in totals], [late])

    def test_unusable_session_totals_are_skipped_and_not_broken(self) -> None:
        negative = total_row()["modelUsage"]["claude-opus-5-6"] | {"inputTokens": -1}
        odd = [
            total_row(modelUsage=None),
            total_row(modelUsage={"m": {"input": 1}}),
            total_row(modelUsage={"m": negative}),
            total_row(cost=None),
            total_row(cost="1"),
            total_row(cost=True),
            total_row(cost=-1),
            total_row(cost=float("nan")),
            total_row(cost=float("inf")),
            total_row(sessionId=""),
            total_row(sessionId=[]),
            total_row(startTime=None),
            total_row(startTime=True),
            total_row(startTime="2026-12-01T00:00:00Z"),
            total_row(startTime=1_796_050_800),  # 秒
            total_row(startTime=10**20),
        ]
        without_model, without_start = total_row(), total_row()
        del without_model["modelUsage"], without_start["startTime"]
        odd += [without_model, without_start]
        write(self.log, dump(claude_row(output_tokens=5), *odd) + b'{"cost-state"\n')
        write(self.root / "no-time.jsonl", dump(total_row()))
        self.assertEqual(self.collect(), CollectResult(files_read=2))
        self.assertEqual(self.totals(), [])
        self.assertEqual([r.output_tokens for r in self.records()], [5])

    def test_session_total_with_an_unknown_price_has_no_cost(self) -> None:
        write(self.log, dump(claude_row(), total_row(100, 1.5, hasUnknownModelCost=True)))
        self.collect()
        self.assertEqual(self.totals(), [("session-1", 0, 100, None)])

    def test_response_that_mentions_session_totals_is_still_counted(self) -> None:
        row = claude_row(output_tokens=5) | {"note": "cost-state"}
        write(self.log, dump(row))
        self.collect()
        self.assertEqual([r.output_tokens for r in self.records()], [5])

    def test_database_made_before_session_totals_were_stored_is_read_again_once(self) -> None:
        gone = write(self.root / "gone.jsonl", dump(claude_row("gone", output_tokens=7)))
        write(self.log, dump(claude_row(output_tokens=5), total_row(100, 1.5)))
        self.collect()
        before = self.records()
        with closing(sqlite3.connect(self.database)) as connection:
            connection.execute("DROP TABLE session_totals")
        gone.unlink()
        self.store = Store(self.database)
        self.assertEqual(self.records(), before)  # 消えた記録の分も残る
        self.assertEqual(self.collect(), CollectResult(files_read=1))
        self.assertEqual(self.totals(), [("session-1", 0, 100, 1.5)])
        self.assertEqual(self.records(), before)
        self.store = Store(self.database)
        self.assertEqual(self.collect().files_read, 0)

    def test_values_that_cannot_be_saved_skip_only_that_row(self) -> None:
        odd_rows = {
            "huge number": claude_row(output_tokens=10**19),
            "broken text in model": claude_row(model="x\ud800", output_tokens=1),
            "broken text in session": claude_row(session="x\ud800", output_tokens=1),
            "broken text in key": claude_row(message_id="x\ud800", output_tokens=1),
            "year 1": claude_row(at="0001-01-01T00:00:00Z", output_tokens=1),
            "1970": claude_row(at="1970-01-01T00:00:00Z", output_tokens=1),
            "year 9999": claude_row(at="9999-12-31T23:59:59Z", output_tokens=1),
        }
        good = claude_row(message_id="good", output_tokens=5)
        other = claude_row(message_id="other", output_tokens=6)
        for name, odd in odd_rows.items():
            with self.subTest(name):
                self.store = Store(self.tmp / f"{name}.db")
                write(self.log, dump(odd, good))
                write(self.root / "z.jsonl", dump(other))
                self.assertEqual(self.collect().broken_lines, 1)
                self.assertEqual(sorted(r.output_tokens for r in self.records()), [5, 6])
                self.assertEqual(self.collect().files_read, 0)

    def test_token_count_limit_is_one_trillion(self) -> None:
        most = claude_row(message_id="most", output_tokens=10**12)
        over = claude_row(message_id="over", output_tokens=10**12 + 1)
        write(self.log, dump(most, over))
        self.assertEqual(self.collect().broken_lines, 1)
        self.assertEqual([r.output_tokens for r in self.records()], [10**12])

    def test_reading_order_does_not_change_the_result(self) -> None:
        rows = [
            claude_row(session="A", input_tokens=1, output_tokens=5),
            claude_row(session="B", input_tokens=2, output_tokens=5),
            claude_row(session="C", input_tokens=2, output_tokens=5),
        ]
        for name, ordered in (("forward", rows), ("backward", rows[::-1])):
            with self.subTest(name):
                self.store = Store(self.tmp / f"{name}.db")
                write(self.log, dump(*ordered))
                self.collect()
                (record,) = self.records()
                self.assertEqual((record.session_id, record.input_tokens), ("C", 2))

    def test_line_completed_while_reading_does_not_shift_the_position(self) -> None:
        first = dump(claude_row(output_tokens=1))
        second = dump(claude_row(message_id="msg_2", output_tokens=2))
        write(self.log, first + second[:40])
        positions = []
        for line, position in iter_lines(self.log, 0):
            positions.append(position)
            if line == second[:40]:
                support.append(self.log, second[40:])
        self.assertEqual(positions, [0, len(first), len(first)])

    def test_partial_last_line_is_read_after_it_is_completed(self) -> None:
        first = dump(claude_row(output_tokens=1))
        second = dump(claude_row(message_id="msg_2", output_tokens=2))
        write(self.log, first + second[:40])
        self.assertEqual(self.collect().broken_lines, 0)
        self.assertEqual([r.output_tokens for r in self.records()], [1])
        support.append(self.log, second[40:])
        self.collect()
        self.assertEqual([r.output_tokens for r in self.records()], [1, 2])

    def test_complete_last_line_without_newline_is_counted_once(self) -> None:
        line = dump(claude_row(output_tokens=4))
        write(self.log, line.rstrip())
        self.collect()
        self.assertEqual([r.output_tokens for r in self.records()], [4])
        support.append(self.log, b"\n")
        self.collect()
        self.assertEqual([r.output_tokens for r in self.records()], [4])

    def test_only_the_appended_part_is_read(self) -> None:
        write(self.log, dump(claude_row(output_tokens=1)))
        self.assertEqual(self.collect().files_read, 1)
        self.assertEqual(self.collect().files_read, 0)
        size = self.log.stat().st_size
        # 読み終えた部分を同じ長さで壊しても影響がなければ、続きだけを読んでいる
        support.append(self.log, dump(claude_row(message_id="msg_2", output_tokens=2)))
        data = self.log.read_bytes()
        write(self.log, b"x" * (size - 1) + b"\n" + data[size:])
        result = self.collect()
        self.assertEqual((result.files_read, result.broken_lines), (1, 0))
        self.assertEqual([r.output_tokens for r in self.records()], [1, 2])

    def test_shortened_file_is_read_from_the_start(self) -> None:
        long_rows = [claude_row(message_id=f"old_{i}", output_tokens=1) for i in range(5)]
        write(self.log, dump(*long_rows))
        self.collect()
        write(self.log, dump(claude_row(message_id="new", output_tokens=2)))
        self.collect()
        self.assertEqual(len(self.records()), 6)
        support.append(self.log, dump(claude_row(message_id="new_2", output_tokens=3)))
        self.collect()
        self.assertEqual(len(self.records()), 7)

    def test_usage_remains_after_the_log_is_deleted(self) -> None:
        write(self.log, dump(claude_row(output_tokens=1)))
        self.collect()
        self.log.unlink()
        self.assertEqual(self.collect(), CollectResult())
        self.assertEqual(len(self.records()), 1)

    def test_file_that_disappears_while_reading_is_skipped(self) -> None:
        write(self.log, dump(claude_row(output_tokens=1)))
        other = write(self.root / "z.jsonl", dump(claude_row(message_id="m2", output_tokens=2)))
        reader = ClaudeCodeReader(self.root)
        gone = self.root / "gone.jsonl"
        with mock.patch.object(reader, "files", return_value=[self.log, gone, other]):
            result = collect(self.store, [reader])
        self.assertEqual((result.files_read, result.files_failed), (2, 1))
        self.assertEqual(len(self.records()), 2)

    def test_missing_folder_is_not_an_error(self) -> None:
        self.assertEqual(self.collect(), CollectResult())

    def test_subagent_usage_belongs_to_the_parent_session(self) -> None:
        write(self.log, dump(claude_row(output_tokens=1)))
        write(
            self.log.with_suffix("") / "subagents" / "agent-1.jsonl",
            dump(claude_row(message_id="msg_2", output_tokens=2)),
        )
        self.collect()
        records = self.records()
        self.assertEqual(len(records), 2)
        self.assertEqual({r.session_id for r in records}, {"session-1"})

    def test_conversation_and_folder_names_are_not_stored(self) -> None:
        secret_log = self.root / "D--SECRET-FOLDER" / "session-1.jsonl"
        write(secret_log, dump(claude_row(output_tokens=1), claude_row(output_tokens="1")))
        self.collect()
        self.assertEqual(len(self.records()), 1)
        self.assertEqual(self.store.broken_lines(), {"claude-code": 1})
        self.assertNotIn(b"SECRET", self.database.read_bytes())

    def test_logs_are_not_modified(self) -> None:
        write(self.log, dump(claude_row(output_tokens=1)))
        before = (self.log.read_bytes(), self.log.stat().st_mtime_ns)
        self.collect()
        self.assertEqual((self.log.read_bytes(), self.log.stat().st_mtime_ns), before)
        self.assertEqual([p.name for p in self.root.rglob("*.*")], ["session-1.jsonl"])


class DefaultRootTest(support.TempDirTestCase):
    def test_environment_variable_changes_the_folder(self) -> None:
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.tmp)}):
            self.assertEqual(default_root(), self.tmp / "projects")
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": ""}):
            self.assertEqual(default_root(), Path.home() / ".claude" / "projects")
