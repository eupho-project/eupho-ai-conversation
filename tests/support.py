from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAW = (ROOT / "examples/turn.json").read_bytes()
ACK = {"received": True}


RAW_SIZE = len(RAW)


def request(size=RAW_SIZE, **changes):
    return {
        "caller": {"module": "eupho.core.main", "instance": "synthetic-core"},
        "method": "start",
        "service": "eupho.processor",
        "version": "2.0",
        "timeout_ms": 5000,
        "arguments": {
            "handle": "synthetic-handle",
            "input": {
                "type": "ai_conversation",
                "format": "acf.turn.v1",
                "media_type": "application/json",
                "started_at": "2026-01-01T23:59:59.000000Z",
                "ended_at": "2026-01-02T00:00:03.001000Z",
                "file_size_bytes": size,
                "timezone": None,
            }
            | changes,
        },
    }
