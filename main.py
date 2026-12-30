"""Single-slot Tenon Processor 2.0 entry point. No App or collector service."""

import asyncio
import hashlib
import sys
import tomllib
from contextlib import suppress
from pathlib import Path

from tenon_sdk import RpcError, ServiceError, Session

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))  # launch uses isolated Python (-I).
from processor import DESCRIPTION, Rejected, check_input, process

MANIFEST = tomllib.loads((ROOT / "package.toml").read_text(encoding="utf-8"))
PACKAGE = MANIFEST["package"]
(MODULE,) = MANIFEST["modules"]
ID = f"{PACKAGE['namespace']}.{PACKAGE['id']}.{MODULE['id']}"
CORE = "eupho.core.main"
CONTEXT = "eupho.task_context"
INPUT_KEYS = {
    "type",
    "format",
    "media_type",
    "started_at",
    "ended_at",
    "timezone",
    "file_size_bytes",
}
READ_TIMEOUT = 5


class Interrupted(Exception):
    """Binding lost or untrustworthy acknowledgement; never replay."""


COMMUNICATION_ERRORS = (Interrupted, RpcError, OSError, EOFError, TypeError, ValueError)


class Module:
    def __init__(self, peer):
        self.peer = peer
        self.binding = None
        self.job = None
        self.pending = False

    def current(self):
        return self.peer.select(CONTEXT, CORE, "4.0")

    async def initialize(self, config):
        if config or not self.current():
            raise ValueError("unexpected configuration or missing task context")

    async def watch(self):
        while True:
            await self.peer.changed.wait()
            self.peer.changed.clear()
            if self.job and self.current() != self.binding:
                self.job.cancel()  # close even a blocked, already delivered Pipe

    async def close(self):
        self.pending = False
        if self.job:
            self.job.cancel()
            await asyncio.gather(self.job, return_exceptions=True)

    async def invoke(self, key, params):
        caller = params.get("caller")
        if (
            params.get("service") != "eupho.processor"
            or params.get("version") != "2.0"
            or not isinstance(caller, dict)
            or caller.get("module") != CORE
            or not isinstance(caller.get("instance"), str)
            or not caller["instance"].strip()
        ):
            raise ServiceError("permission-denied")
        binding = self.current()
        if not binding:
            raise ServiceError("unavailable")
        args = params.get("arguments")
        if params.get("method") == "describe" and args == {}:
            return DESCRIPTION
        if (
            params.get("method") != "start"
            or not isinstance(args, dict)
            or set(args) != {"handle", "input"}
            or not isinstance(args["handle"], str)
            or not args["handle"].strip()
            or not isinstance(args["input"], dict)
            or set(args["input"]) != INPUT_KEYS
            or type(args["input"]["file_size_bytes"]) is not int
            or args["input"]["file_size_bytes"] < 0
        ):
            raise ServiceError("invalid-request")
        if self.pending or (self.job and not self.job.done()):
            raise ServiceError("busy")

        # In the pinned SDK the invoke task sends the response after returning
        # from this handler. Reserve the slot now, but do not open before send.
        def after_reply(reply):
            if not self.pending:
                return
            self.pending = False
            if reply.cancelled() or reply.exception() or self.current() != binding:
                return
            self.binding = binding
            self.job = asyncio.create_task(
                self.run_attempt(binding, args["handle"], args["input"])
            )

        self.pending = True
        asyncio.current_task().add_done_callback(after_reply)
        return {"accepted": True}

    async def read_source(self, binding, call, size):
        # Zero bytes and unsupported metadata are rejected before Pipe creation.
        data = bytearray()
        digest = hashlib.sha256()
        accepted = False
        pipe = await self.peer.create_pipe(binding, "receive")
        try:
            with pipe:
                result = await call("open", pipe_id=pipe.pipe_id)
                if (
                    set(result) != {"size"}
                    or type(result["size"]) is not int
                    or result["size"] != size
                ):
                    raise Interrupted
                accepted = True
                while True:
                    async with asyncio.timeout(READ_TIMEOUT):
                        block = await pipe.read(min(65536, size - len(data) + 1))
                    if not block:
                        break
                    if len(data) + len(block) > size:
                        raise Interrupted
                    data.extend(block)
                    digest.update(block)
                if len(data) != size:
                    raise Interrupted
        finally:
            if not accepted:
                with suppress(*COMMUNICATION_ERRORS):
                    async with asyncio.timeout(0.5):
                        await self.peer.cancel_pipe(pipe.pipe_id)
        return bytes(data), digest.hexdigest()

    async def run_attempt(self, binding, handle, source):
        async def call(method, **args):
            if self.current() != binding:
                raise Interrupted
            result = await self.peer.call(
                binding, method, {"handle": handle, **args}, timeout_ms=5000
            )
            if self.current() != binding or not isinstance(result, dict):
                raise Interrupted
            if method in ("emit", "complete", "reject") and (
                set(result) != {"received"} or result["received"] is not True
            ):
                raise Interrupted
            return result

        try:
            if self.current() != binding:
                return
            check_input(source)
            raw, digest = await self.read_source(
                binding, call, source["file_size_bytes"]
            )
            try:
                batch = await asyncio.to_thread(process, raw, source)
            except Rejected:
                raise
            except Exception as exc:
                raise RuntimeError("processing failed") from exc
            for row in batch:
                await call("emit", record=row)
            method, params = "complete", {"size": len(raw), "sha256": digest}
        except Rejected as error:
            reason, message = error.args
            method, params = "reject", {"reason": reason, "message": message}
        except COMMUNICATION_ERRORS:
            method, params = "fail", {"reason": "interrupted"}
        except RuntimeError:
            method, params = "fail", {"reason": "processor-failed"}
        # Exactly one terminal attempt, even if the receipt is lost. Cancellation
        # propagates; a stale handle is never forwarded through a new binding.
        with suppress(*COMMUNICATION_ERRORS):
            await call(method, **params)


async def main():
    peer = await Session.stdio()
    module = Module(peer)
    await peer.run(
        ID,
        MODULE["version"],
        module.initialize,
        module.invoke,
        module.watch,
        module.close,
    )


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (*COMMUNICATION_ERRORS, LookupError, RecursionError):
        sys.exit("AI 对话处理器启动或通信失败，请检查模块声明和服务绑定。")
