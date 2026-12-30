"""Real Tenon SDK over stdio and SCM_RIGHTS. Only the host and Core are simulated."""

import asyncio
import hashlib
import json
import os
import signal
import socket
import sys
import tomllib
import unittest
from array import array
from contextlib import suppress

from processor import DESCRIPTION, records
from tests.support import ACK, RAW, ROOT, request

ENTRY = [sys.executable, "-IB", "main.py"]
VERSION = tomllib.loads((ROOT / "package.toml").read_text())["modules"][0]["version"]


class WireTest(unittest.IsolatedAsyncioTestCase):
    async def test_turn(self):
        await self.run_turn(ENTRY, ROOT, None, 10)

    async def run_turn(self, entry, directory, env, timeout):
        async with asyncio.timeout(timeout):
            parent, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            with parent, child:
                proc = await asyncio.create_subprocess_exec(
                    *entry,
                    cwd=directory,
                    env=env,
                    start_new_session=True,
                    pass_fds=(child.fileno(),),
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE if env is None else None,
                )
                try:
                    await self.exchange(proc, parent, child.fileno())
                    self.assertEqual(await proc.wait(), 0)
                finally:
                    if proc.returncode is None:
                        # This subprocess owns a session. Terminate the startup
                        # shell and any installer it is currently waiting for.
                        with suppress(ProcessLookupError):
                            os.killpg(proc.pid, signal.SIGKILL)
                        await proc.wait()
                    proc.stdin.close()

    async def exchange(self, proc, parent, fd):
        async def send(key, **fields):
            frame = {"jsonrpc": "2.0", "id": key, **fields}
            proc.stdin.write(json.dumps(frame).encode() + b"\n")
            await proc.stdin.drain()

        async def read():
            line = await proc.stdout.readline()
            self.assertTrue(line)
            frame = json.loads(line)
            self.assertEqual(frame.pop("jsonrpc"), "2.0")
            return frame

        await send(
            1,
            method="tenon.initialize",
            params={
                "protocol": "1.0",
                "module": {"id": "eupho.ai_conversation.messages", "version": VERSION},
                "instance": "synthetic-processor",
                "resources": {},
                "config": {},
                "pipe": {"version": "1.0", "fd": fd},
                "dependencies": [
                    {
                        "service": "eupho.task_context",
                        "revision": 1,
                        "bindings": [
                            {"id": "b", "provider": "eupho.core.main", "version": "4.1"}
                        ],
                    }
                ],
            },
        )
        self.assertEqual(await read(), {"id": 1, "result": {}})
        ready = await read()
        self.assertEqual(ready["method"], "tenon.ready")
        await send(ready["id"], result={})
        await send(
            2,
            method="tenon.invoke",
            params=request() | {"method": "describe", "arguments": {}},
        )
        self.assertEqual(await read(), {"id": 2, "result": DESCRIPTION})
        await send(3, method="tenon.invoke", params=request())
        self.assertEqual(await read(), {"id": 3, "result": {"accepted": True}})
        create = await read()
        self.assertEqual(create["method"], "tenon.pipe.create")
        self.assertEqual(create["params"], {"binding": "b", "direction": "receive"})
        read_fd, write_fd = os.pipe()
        with os.fdopen(write_fd, "wb", buffering=0) as writer:
            with os.fdopen(read_fd, "rb"):
                parent.sendmsg(
                    [create["id"].to_bytes(8, "big")],
                    [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array("i", [read_fd]))],
                )
            await send(create["id"], result={"pipe_id": "p"})
            opened = await read()
            self.assertEqual(opened["method"], "tenon.call")
            self.assertEqual(
                opened["params"],
                {
                    "binding": "b",
                    "method": "open",
                    "arguments": {"pipe_id": "p", "handle": "synthetic-handle"},
                    "timeout_ms": 5000,
                },
            )
            await send(opened["id"], result={"size": len(RAW)})
            await asyncio.to_thread(writer.write, RAW)
        expected = [("emit", {"record": row}) for row in records(RAW)]
        expected.append(
            ("complete", {"size": len(RAW), "sha256": hashlib.sha256(RAW).hexdigest()})
        )
        for method, args in expected:
            frame = await read()
            self.assertEqual(frame["method"], "tenon.call")
            self.assertEqual(
                frame["params"],
                {
                    "binding": "b",
                    "method": method,
                    "arguments": {"handle": "synthetic-handle", **args},
                    "timeout_ms": 5000,
                },
            )
            await send(frame["id"], result=ACK)
        await send(4, method="tenon.shutdown", params={})
        self.assertEqual(await read(), {"id": 4, "result": {}})
