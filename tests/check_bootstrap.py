"""Networked cold launch followed by offline recovery with a real SDK Pipe."""

import asyncio
import platform
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests import test_wire
from tests.test_launch import MANIFEST, deliver


class Bootstrap(test_wire.WireTest):
    async def test_turn(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder, cache = Path(tmp) / "pkg", Path(tmp) / "cache"
            deliver(folder)
            cache.mkdir(mode=0o700)
            env = {"TENON_MODULE_CACHE": str(cache)}
            for loc in (folder, folder / "vendor"):
                loc.chmod(0o500)
            try:
                timeout = MANIFEST["modules"][0]["startup_timeout_ms"] / 1000
                await self.run_turn(["./launch"], folder, env, timeout)
                self.assertEqual((cache / "prepare.status").read_text(), "prepared\n")
                python = (cache / "venv/bin/python").resolve(strict=True)
                self.assertTrue(python.is_relative_to(cache / "python"), python)
                binary = cache / f"uv-0.13.6-{platform.machine()}"
                binary.write_bytes(b"corrupt cached tool")
                env["UV_OFFLINE"] = "1"
                await self.run_turn(["./launch"], folder, env, 30)
                self.assertGreater(binary.stat().st_size, 1000000)
                await asyncio.gather(
                    asyncio.to_thread(verify_prewarm, folder, env),
                    asyncio.to_thread(verify_prewarm, folder, env),
                )
            finally:
                for loc in (folder, folder / "vendor"):
                    loc.chmod(0o700)


def verify_prewarm(folder, env):
    result = subprocess.run(
        ["./launch", "--prewarm"],
        cwd=folder,
        env=env,
        check=True,
        capture_output=True,
        timeout=30,
    )
    if result.stdout:
        raise AssertionError("prewarm must not write to the protocol channel")


if __name__ == "__main__":
    unittest.main()
