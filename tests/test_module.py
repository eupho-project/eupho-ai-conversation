"""Failure injection on the real SDK interface; callbacks use only synthetic inputs."""

import asyncio
import hashlib
import unittest
from unittest.mock import MagicMock, patch

from tenon_sdk import Pipe, RpcError, ServiceError, Session

import main
import processor
from tests.support import ACK, RAW, ROOT, request


class ModuleTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.peer = MagicMock(spec=Session)
        self.peer.select.return_value = "binding-1"
        self.peer.changed = asyncio.Event()
        self.module = main.Module(self.peer)
        self.addAsyncCleanup(self.module.close)

    def endpoint(self, *blocks):
        self.peer.reset_mock()
        pipe = MagicMock(spec=Pipe, pipe_id="pipe-1")
        pipe.__exit__.side_effect = lambda *_: pipe.close()
        pipe.close.return_value = None
        pipe.read.side_effect = blocks
        self.peer.create_pipe.return_value = pipe
        return pipe

    def calls(self):
        calls = self.peer.call.await_args_list
        self.assertTrue(
            all(
                c.args[0] == "binding-1"
                and c.args[2]["handle"] == "synthetic-handle"
                and "parent" not in c.kwargs
                for c in calls
            )
        )
        return [c.args[1] for c in calls]

    async def run_attempt(self, *responses, **metadata):
        self.peer.call.side_effect = responses
        await asyncio.wait_for(
            self.module.run_attempt(
                "binding-1",
                "synthetic-handle",
                request(**metadata)["arguments"]["input"],
            ),
            3,
        )

    def test_delivery_is_processor_only(self):
        self.assertEqual(main.ID, "eupho.ai_conversation.messages")
        self.assertEqual(main.MODULE["provides"], {"eupho.processor": ["2.0"]})
        self.assertEqual(
            main.MODULE["requires"],
            [{"service": main.CONTEXT, "version": "4.0", "optional": False}],
        )
        self.assertTrue(main.MODULE["pipe"])
        self.assertTrue((ROOT / "launch").stat().st_mode & 0o111)
        for name in main.PACKAGE["files"]:
            self.assertTrue((ROOT / name).is_file())
            self.assertFalse((ROOT / name).is_symlink())

    async def test_only_core_with_current_binding_and_exact_arguments(self):
        for change in (
            {"caller": {}},
            {"caller": {"module": "other", "instance": "synthetic"}},
            {"version": "2.1"},
            {"method": "describe"},
            {"arguments": request()["arguments"] | {"path": "nonexistent"}},
            request(size=True),
            request(source_id="not-allowed"),
        ):
            with self.assertRaises(ServiceError):
                await self.module.invoke(2, request() | change)
        self.peer.select.return_value = None
        with self.assertRaises(ServiceError):
            await self.module.invoke(3, request())
        with self.assertRaises(ValueError):
            await self.module.initialize({})
        self.peer.create_pipe.assert_not_awaited()

    async def test_wait_for_accept_response_and_abort_when_cancelled(self):
        reserved = asyncio.Event()

        async def blocked_handler():
            await self.module.invoke(2, request())
            reserved.set()
            await asyncio.Event().wait()

        task = asyncio.create_task(blocked_handler())
        await asyncio.wait_for(reserved.wait(), 1)
        with self.assertRaisesRegex(ServiceError, "busy"):
            await self.module.invoke(3, request())
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        self.peer.create_pipe.assert_not_awaited()
        self.assertIsNone(self.module.job)

    async def test_single_open_order_and_digest(self):
        pipe = self.endpoint(RAW[:10], RAW[10:], b"")
        await self.run_attempt({"size": len(RAW)}, ACK, ACK, ACK)
        self.peer.create_pipe.assert_awaited_once_with("binding-1", "receive")
        self.peer.cancel_pipe.assert_not_awaited()
        pipe.close.assert_called_once()
        self.assertEqual(self.calls(), ["open", "emit", "emit", "complete"])
        self.assertEqual(
            self.peer.call.await_args.args[2],
            {
                "handle": "synthetic-handle",
                "size": len(RAW),
                "sha256": hashlib.sha256(RAW).hexdigest(),
            },
        )

    async def test_reject_without_open(self):
        for change in (
            {"size": 0},
            {"size": processor.MAX_INPUT + 1},
            {"type": "ai_attachment"},
            {"media_type": "text/plain"},
            {"format": None},
        ):
            self.peer.reset_mock()
            await self.run_attempt(ACK, **change)
            self.peer.create_pipe.assert_not_awaited()
            self.assertEqual(self.calls(), ["reject"])

    async def test_reject_never_leaks_or_emits_a_prefix(self):
        secret = b'{"secret-content":true}'
        self.endpoint(secret, b"")
        await self.run_attempt(
            {"size": len(secret)}, RpcError(-32004), size=len(secret)
        )
        self.assertEqual(self.calls(), ["open", "reject"])
        self.assertNotIn("secret-content", str(self.peer.call.await_args))
        self.endpoint(RAW, b"")
        with patch.object(processor, "MAX_ROWS", 1):
            await self.run_attempt({"size": len(RAW)}, ACK)
        self.assertEqual(self.calls(), ["open", "reject"])

    async def test_unknown_open_withdraws_pipe_no_retry(self):
        for bad in (
            RpcError(-32004),
            TimeoutError(),
            {"size": len(RAW) + 1},
            {},
            {"size": True},
        ):
            pipe = self.endpoint(RAW)
            await self.run_attempt(bad, {})
            self.assertEqual(self.calls(), ["open", "fail"])
            self.peer.cancel_pipe.assert_awaited_once_with("pipe-1")
            pipe.close.assert_called_once()
            pipe.read.assert_not_awaited()

    async def test_truncated_overlong_or_broken_pipe(self):
        for seq in ((RAW[:-1], b""), (RAW, b"x"), (OSError(),), (TimeoutError(),)):
            pipe = self.endpoint(*seq)
            await self.run_attempt({"size": len(RAW)}, {})
            self.assertEqual(self.calls(), ["open", "fail"])
            pipe.close.assert_called_once()

    async def test_lost_receipts_and_internal_failure(self):
        for lost in ({"received": 1}, RpcError(-32004)):
            self.endpoint(RAW, b"")
            await self.run_attempt({"size": len(RAW)}, ACK, lost, {})
            self.assertEqual(self.calls(), ["open", "emit", "emit", "fail"])
            self.endpoint(RAW, b"")
            await self.run_attempt({"size": len(RAW)}, ACK, ACK, lost)
            self.assertEqual(self.calls(), ["open", "emit", "emit", "complete"])
        self.endpoint(RAW, b"")
        with patch.object(
            main, "process", side_effect=RuntimeError("synthetic-secret")
        ):
            await self.run_attempt({"size": len(RAW)}, {})
        self.assertEqual(self.calls(), ["open", "fail"])
        self.assertEqual(
            self.peer.call.await_args.args[2]["reason"], "processor-failed"
        )
        self.assertNotIn("synthetic-secret", str(self.peer.call.await_args))

    async def test_rebind_cancels_blocked_read_and_never_transfers_handle(self):
        pipe = self.endpoint()
        entered = asyncio.Event()

        async def block(size):
            entered.set()
            await asyncio.Event().wait()

        pipe.read.side_effect = block
        self.peer.call.return_value = {"size": len(RAW)}
        watcher = asyncio.create_task(self.module.watch())
        try:
            await asyncio.create_task(self.module.invoke(2, request()))
            await asyncio.wait_for(entered.wait(), 1)
            self.peer.select.return_value = "binding-2"
            self.peer.changed.set()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(self.module.job, 1)
            pipe.close.assert_called_once()
            self.assertEqual(self.calls(), ["open"])
        finally:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)
