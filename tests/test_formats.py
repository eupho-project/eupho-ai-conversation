"""Verify the vendored reader independently of an installed processor or the network."""

import hashlib
import json
import os
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class FormatsTest(unittest.TestCase):
    def test_vendored_files(self):
        lock = json.loads((ROOT / "formats.lock.json").read_bytes())
        self.assertEqual(lock["repository"], "eupho-project/eupho-formats")
        self.assertRegex(lock["commit"], r"^[0-9a-f]{40}$")
        self.assertEqual(
            set(lock["files"]), {"acf.py", "turn.schema.json", "examples/turn.json"}
        )
        for name, info in lock["files"].items():
            with self.subTest(file=name):
                path = ROOT / name
                self.assertEqual(path.resolve(), path)
                content = path.read_bytes()
                self.assertEqual(hashlib.sha256(content).hexdigest(), info["sha256"])
                if checkout := os.environ.get("FORMATS_REPO"):
                    obj = f"{lock['commit']}:{info['path']}"
                    expected = subprocess.check_output(
                        ["git", "-C", checkout, "cat-file", "blob", obj], timeout=10
                    )
                    self.assertEqual(content, expected)
