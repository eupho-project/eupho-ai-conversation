"""Offline verification of the actual package payload, not a substitute for a cold boot."""

import hashlib
import platform
import shutil
import subprocess
import tarfile
import tempfile
import tomllib
import unittest
from pathlib import Path

from tests.support import ROOT

MANIFEST = tomllib.loads((ROOT / "package.toml").read_text())


def deliver(folder):
    folder.mkdir()
    for name in ["package.toml", *MANIFEST["package"]["files"]]:
        dest = folder / name
        dest.parent.mkdir(exist_ok=True)
        shutil.copy2(ROOT / name, dest)


class LauncherTests(unittest.TestCase):
    def test_both_upstream_archives_and_binary_digests(self):
        vendor = ROOT / "vendor"
        for arch in ["x86_64", "aarch64"]:
            with self.subTest(arch=arch):
                name = f"uv-{arch}-unknown-linux-musl"
                path = vendor / f"{name}.tar.gz"
                outer, archive = (vendor / f"{arch}.archive.sha256").read_text().split()
                inner, exe = (vendor / f"{arch}.binary.sha256").read_text().split()
                self.assertEqual(archive, path.name)
                self.assertEqual(exe, f"uv-0.13.6-{arch}")
                self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), outer)
                with tarfile.open(path) as tar:
                    member = tar.getmember(f"{name}/uv")
                    self.assertTrue(member.isfile())
                    with tar.extractfile(member) as stream:
                        self.assertEqual(
                            hashlib.sha256(stream.read()).hexdigest(), inner
                        )

    def test_bad_archive_cannot_execute_or_fall_back_to_system_uv(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder, cache = Path(tmp) / "pkg", Path(tmp) / "cache"
            deliver(folder)
            cache.mkdir()
            arch = platform.machine()
            (folder / "vendor" / f"uv-{arch}-unknown-linux-musl.tar.gz").write_bytes(
                b"corrupt"
            )
            result = subprocess.run(
                ["./launch"],
                check=False,
                cwd=folder,
                env={"TENON_MODULE_CACHE": str(cache), "UV_OFFLINE": "1"},
                input=b"",
                capture_output=True,
                timeout=15,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, b"")
            self.assertIn(b"uv-archive", result.stderr)
            self.assertIn("failed uv-archive", (cache / "prepare.status").read_text())
            self.assertFalse((cache / "venv").exists())
