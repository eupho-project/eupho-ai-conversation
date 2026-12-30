"""Pure offline transformations; no SDK, network, attachments or accounts."""

import json
import unittest
from pathlib import Path
from unittest.mock import patch

from jsonschema import Draft202012Validator

import processor as p

RAW = (Path(__file__).resolve().parents[1] / "examples/turn.json").read_bytes()


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


def one(*parts):
    doc = json.loads(RAW)
    doc["messages"] = [doc["messages"][0] | {"parts": list(parts)}]
    doc["assets"] = []
    return doc


class RecordsTest(unittest.TestCase):
    def test_cross_midnight_and_core_output_contract(self):
        (fmt,) = p.DESCRIPTION["formats"]
        Draft202012Validator.check_schema(fmt["definition"])
        validator = Draft202012Validator(fmt["definition"])
        source = {
            "started_at": "2026-01-01T23:59:59.000000Z",
            "ended_at": "2026-01-02T00:00:03.001000Z",
        }
        doc = json.loads(RAW)
        with (
            patch("builtins.open", side_effect=AssertionError),
            patch("pathlib.Path.open", side_effect=AssertionError),
        ):
            rows = p.process(RAW, source)
        self.assertEqual(len(rows), 2)
        for i, (row, message) in enumerate(zip(rows, doc["messages"], strict=True), 1):
            self.assertEqual(
                set(row),
                {"type", "format", "evidence", "started_at", "ended_at", "data"},
            )
            self.assertEqual(row["type"], "ai_message")
            self.assertEqual(row["format"], "acf.message.v1")
            self.assertEqual(row["evidence"], "observed")
            self.assertEqual(row["started_at"], message["created_at"])
            self.assertIsNone(row["ended_at"])
            data = row["data"]
            validator.validate(data)
            for key in ("platform", "conversation", "turn"):
                self.assertEqual(data[key], doc[key])
            self.assertEqual(data["message_id"], message["id"])
            self.assertEqual(data["message_index"], i)
            self.assertEqual(data["parent_id"], message["parent_id"])
            self.assertEqual(data.get("model"), message.get("model"))
            self.assertEqual(
                [part["type"] for part in data["parts"]],
                [part["type"] for part in message["parts"]],
            )
            for part in data["parts"]:
                if "asset" in part:
                    self.assertIn(part["asset"], doc["assets"])
                    self.assertEqual(part["asset"]["id"], part["asset_id"])
        self.assertEqual(
            fmt["template"].format_map(rows[0]["data"]),
            "用户（1/1）：根据这份数据[文件]和说明绘图。[音频][视频 · 不可用]",
        )
        self.assertEqual(
            fmt["template"].format_map(rows[1]["data"]),
            "助手（1/1）：[图片]这是示意图。",
        )
        for bad in (
            {"started_at": None},
            {"ended_at": doc["turn"]["ended_at"]},
            {"ended_at": "2026-01-02T00:00:03.002Z"},
        ):
            with self.assertRaises(p.Rejected):
                p.process(RAW, source | bad)

    def test_same_time_order_links_and_no_cross_turn_state(self):
        doc = json.loads(RAW)
        last = doc["messages"][-1]
        last.update(
            interrupted=True,
            replaces_id="old",
            created_at=doc["messages"][0]["created_at"],
        )
        last["parts"] *= 2
        doc["turn"]["status"] = "interrupted"
        first, second = p.records(encode(doc))
        self.assertEqual(first["started_at"], second["started_at"])
        self.assertEqual(second["data"]["message_index"], 2)
        self.assertEqual(second["data"]["replaces_id"], "old")
        self.assertTrue(second["data"]["interrupted"])
        self.assertEqual(
            second["data"]["parts"][0]["asset"], second["data"]["parts"][2]["asset"]
        )
        doc["assets"][0]["name"] = "other.png"
        doc["platform"] = "other"
        changed = p.records(encode(doc))[-1]
        self.assertNotIn("plot.png", str(changed))
        self.assertNotIn("other.png", str(second))

    def test_lossless_fragmentation_and_untrusted_literals(self):
        text = (
            "\r\n{speaker}file:///no-access "
            + "甲" * 20471
            + '👩‍🔬e\u0301\t\x01"\\' * 12000
            + "  \n"
        )
        data = {"nested": {"items": [None, True, 123, {"message": "文" * 50000}]}}
        for _ in range(20):
            data = {"nested": data}
        rows = p.records(
            encode(
                one(
                    {"type": "text", "text": text},
                    {"type": "data", "data": data},
                    {"type": "text", "text": "\n"},
                )
            )
        )
        self.assertGreater(len(rows), 3)
        fragments = []
        for index, row in enumerate(rows, 1):
            d = row["data"]
            self.assertEqual(
                (d["segment_index"], d["segment_count"]), (index, len(rows))
            )
            self.assertLessEqual(len(encode(row)), 512 * 1024)
            self.assertLessEqual(len(encode(d)), 256 * 1024)
            self.assertLessEqual(len(p.TEMPLATE.format_map(d).encode()), 65536)
            fragments.extend(d["parts"])
        self.assertIn(
            "{speaker}file:///no-access", p.TEMPLATE.format_map(rows[0]["data"])
        )
        self.assertEqual("".join(f["text"] for f in fragments if f["index"] == 1), text)
        self.assertEqual(
            json.loads("".join(f["data_json"] for f in fragments if f["index"] == 2)),
            data,
        )
        self.assertEqual(fragments[-1], {"type": "text", "index": 3, "text": "\n"})

    def test_strict_eupho_profile_and_private_errors(self):
        doc = json.loads(RAW)
        asset = doc["assets"][0]
        asset["location"] = {
            "type": "relative_path",
            "path": "assets/" + asset["sha256"],
        }
        for raw in (
            b"",
            b"\xff",
            b'{"secret":1,"secret":2}',
            encode(doc),
            encode(json.loads(RAW) | {"assets": []}),
            encode(json.loads(RAW) | {"schema_version": 2}),
        ):
            with self.assertRaises(p.Rejected) as exc:
                p.records(raw)
            self.assertEqual(exc.exception.args[0], "invalid-input")
            self.assertNotIn("secret", str(exc.exception))

    def test_limits_are_inclusive_and_never_return_a_prefix(self):
        rows = p.records(RAW)
        rendered = [len(p.TEMPLATE.format_map(r["data"]).encode()) for r in rows]
        for name, exact in {
            "MAX_INPUT": len(RAW),
            "MAX_ROWS": len(rows),
            "MAX_BATCH": sum(len(encode(r)) for r in rows),
            "MAX_RECORD": max(len(encode(r)) for r in rows),
            "MAX_DATA": max(len(encode(r["data"])) for r in rows),
            "MAX_CONTENT": max(rendered),
            "MAX_RENDERED": sum(rendered),
        }.items():
            with self.subTest(name=name), patch.object(p, name, exact):
                self.assertEqual(p.records(RAW), rows)
            with patch.object(p, name, exact - 1), self.assertRaises(p.Rejected):
                p.records(RAW)
        with self.assertRaisesRegex(p.Rejected, "input-too-large"):
            p.records(b" " * (4 * 1024 * 1024 + 1))
        doc = one({"type": "text", "text": "x" * (4 * 1024 * 1024 - 1000)})
        with self.assertRaisesRegex(p.Rejected, "output-too-large"):
            p.records(encode(doc))
