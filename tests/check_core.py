"""Optional compatibility probe. Run with an isolated Core source tree on PYTHONPATH."""

import json
import tempfile
import unittest
from pathlib import Path
from uuid import uuid7

from src.eupho_core.processing.capabilities import parse_description
from src.eupho_core.processing.registry import Processor
from src.eupho_core.processing.staging import Candidates
from src.eupho_core.processing.worker import validate_record

import main
import processor as p
from tests.support import RAW


class CoreTest(unittest.TestCase):
    def test_description_staging_rendering_and_recheck(self):
        description = parse_description(p.DESCRIPTION)
        processor = Processor(main.ID, main.MODULE["version"], description.spec)
        formats = {f.name: (f.definition, f.template) for f in description.formats}

        def measure(row):
            item, text = validate_record(processor, row, formats.__getitem__)
            self.assertIsNone(item.ended_at)
            self.assertEqual(text, p.TEMPLATE.format_map(row["data"]))
            return len(text.encode())

        large = json.loads(RAW)
        large["messages"][0]["parts"].extend(
            [
                {"type": "text", "text": "\x01{body}🥝汉字\n" * 25000},
                {"type": "data", "data": {"x": [True, None, "a" * 120000]}},
            ]
        )
        for raw in (RAW, json.dumps(large).encode()):
            rows = p.records(raw)
            with tempfile.TemporaryDirectory() as directory:
                claim = uuid7()
                staged = Candidates(claim, Path(directory))
                try:
                    for row in rows:
                        staged.append(row, measure)
                    staged.seal()
                    restored = list(staged.records(claim))
                    self.assertEqual(restored, rows)
                    for row in restored:
                        measure(row)
                finally:
                    staged.close()


if __name__ == "__main__":
    unittest.main()
