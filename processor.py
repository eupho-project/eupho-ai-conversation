"""One immutable ACF turn -> a complete, preflighted batch of Eupho candidates."""

import json
from datetime import datetime, timedelta

from acf import loads

INPUT_TYPE = "ai_conversation"
INPUT_FORMAT = "acf.turn.v1"
MEDIA_TYPE = "application/json"
OUTPUT = {"type": "ai_message", "format": "acf.message.v1", "evidence": "observed"}
MAX_INPUT = 4 * 1024 * 1024
MAX_DATA = 256 * 1024
MAX_CONTENT = 64 * 1024
MAX_RECORD = 512 * 1024
MAX_ROWS = 4096
MAX_BATCH = 8 * 1024 * 1024
MAX_RENDERED = 16 * 1024 * 1024

# Leave room for the speaker/segment header and repeated message metadata. Also
# budget JSON escapes separately from rendered UTF-8, including duplicated text.
BODY_BUDGET = 60 * 1024
PAYLOAD_BUDGET = 192 * 1024
SPEAKERS = {"user": "用户", "assistant": "助手"}
MEDIA = {"image": "图片", "audio": "音频", "video": "视频", "file": "文件"}
TEMPLATE = "{speaker}（{segment_index}/{segment_count}）：{body}"


def _object(fields, *required):
    return {
        "type": "object",
        "properties": fields,
        "required": list(required),
        "additionalProperties": False,
    }


def _choice(*values):
    return {"type": "string", "enum": list(values)}


# Core implements a closed subset of JSON Schema. ACF validation supplies the
# cross-field rules (e.g. media vs text); no $refs, oneOf or recursive schemas.
_STRING = {"type": "string", "minLength": 1}
_INDEX = {"type": "integer", "minimum": 1}
_ROLE = _choice(*SPEAKERS)
_ASSET = _object(
    {
        "id": _STRING,
        "origin": _ROLE,
        "quality": _choice("original", "normalized", "preview", "unknown"),
        "name": _STRING,
        "media_type": _STRING,
        "sha256": _STRING,
        "size_bytes": {"type": "integer", "minimum": 0},
        "location": _object(
            {
                "type": _choice("eupho_raw_data", "unavailable"),
                "raw_data_id": _STRING,
                "reason": _STRING,
            },
            "type",
        ),
    },
    "id",
    "origin",
    "quality",
    "location",
)
_PART = _object(
    {
        "index": _INDEX,
        "type": _choice("text", "data", *MEDIA),
        "text": _STRING,
        "data_json": _STRING,
        "asset_id": _STRING,
        "asset": _ASSET,
    },
    "index",
    "type",
)
_DEFINITION = _object(
    {
        "platform": _STRING,
        "conversation": _object(
            {k: _STRING for k in ("id", "title", "project", "forked_from")}, "id"
        ),
        "turn": _object(
            {
                "id": _STRING,
                "interaction_type": _choice(
                    "interactive", "goal", "scheduled", "automation", "subagent"
                ),
                "status": _choice("completed", "interrupted", "failed"),
                "started_at": _STRING,
                "ended_at": _STRING,
            },
            "id",
            "interaction_type",
            "status",
            "started_at",
            "ended_at",
        ),
        "message_id": _STRING,
        "message_index": _INDEX,
        "role": _ROLE,
        "parent_id": _STRING,
        "replaces_id": _STRING,
        "interrupted": {"type": "boolean"},
        "model": _object({"name": _STRING, "provider": _STRING}, "name"),
        "segment_index": _INDEX,
        "segment_count": _INDEX,
        "parts": {"type": "array", "items": _PART, "minItems": 1},
        "speaker": _choice(*SPEAKERS.values()),
        "body": _STRING,
    },
    "platform",
    "conversation",
    "turn",
    "message_id",
    "message_index",
    "role",
    "segment_index",
    "segment_count",
    "parts",
    "speaker",
    "body",
)
DESCRIPTION = {
    "inputs": [
        {"type": INPUT_TYPE, "formats": [INPUT_FORMAT], "media_types": [MEDIA_TYPE]}
    ],
    "outputs": [OUTPUT],
    "formats": [
        {"name": OUTPUT["format"], "definition": _DEFINITION, "template": TEMPLATE}
    ],
}


class Rejected(ValueError):
    """Only static public diagnostics may cross the RPC boundary."""


def _invalid():
    return Rejected("invalid-input", "原件不符合 AI 对话格式或时间范围不匹配。")


def _limit():
    return Rejected("output-too-large", "这一轮对话超出记录容量限制，未生成记录。")


def check_input(source):
    if (source["type"], source["format"], source["media_type"]) != (
        INPUT_TYPE,
        INPUT_FORMAT,
        MEDIA_TYPE,
    ):
        raise _invalid()
    _check_size(source["file_size_bytes"])


def _check_size(size):
    if size > MAX_INPUT:
        raise Rejected("input-too-large", "对话原件超过 4 MiB。")
    if not size:
        raise _invalid()


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _size(value):
    return len(_json(value).encode())


def _chunks(text):
    # Slice UTF-8 at code point boundaries; never normalize, strip or drop bytes.
    raw = text.encode()
    start = 0
    while start < len(raw):
        end = min(start + BODY_BUDGET, len(raw))
        while end < len(raw) and raw[end] & 0xC0 == 0x80:
            end -= 1
        chunk = raw[start:end].decode()
        # A control character can cost six bytes per copy in compact JSON.
        while _size(chunk) > 90 * 1024:
            chunk = chunk[: len(chunk) // 2]
        yield chunk
        start += len(chunk.encode())


def _fragments(message, assets):
    for index, part in enumerate(message["parts"], 1):
        kind = part["type"]
        base = {"index": index, "type": kind}
        if kind == "text":
            for text in _chunks(part["text"]):
                yield base | {"text": text}, text
        elif kind == "data":
            # Arbitrary JSON may exceed Core's nesting depth. Preserve it as
            # compact JSON, decoded only after all fragments have been joined.
            for piece in _chunks(_json(part["data"])):
                yield base | {"data_json": piece}, "[结构化数据]"
        else:
            asset = assets[part["asset_id"]]
            suffix = " · 不可用" if asset["location"]["type"] == "unavailable" else ""
            yield base | part | {"asset": asset}, f"[{MEDIA[kind]}{suffix}]"


def _segments(message, assets):
    parts, body = [], []
    rendered = payload = 0
    for part, text in _fragments(message, assets):
        width = len(text.encode())
        cost = _size(part) + _size(text) + 1
        if parts and (
            rendered + width > BODY_BUDGET or payload + cost > PAYLOAD_BUDGET
        ):
            yield {"parts": parts, "body": "".join(body)}
            parts, body = [], []
            rendered = payload = 0
        parts.append(part)
        body.append(text)
        rendered += width
        payload += cost
    if parts:
        yield {"parts": parts, "body": "".join(body)}


def records(raw: bytes) -> list[dict]:
    """Return a full batch or raise Rejected before any candidate is exposed."""
    _check_size(len(raw))
    try:
        doc = loads(raw, profile="eupho")
    except ValueError:
        raise _invalid() from None
    if len(doc["messages"]) > MAX_ROWS:
        raise _limit()
    assets = {a["id"]: a for a in doc["assets"]}
    common = {k: doc[k] for k in ("platform", "conversation", "turn")}
    rows = []
    batch_size = total_content = 0
    for position, message in enumerate(doc["messages"], 1):
        info = common | {
            "message_id": message["id"],
            "message_index": position,
            "role": message["role"],
            "speaker": SPEAKERS[message["role"]],
        }
        for key in ("parent_id", "replaces_id", "model", "interrupted"):
            if key in message:
                info[key] = message[key]
        segments = list(_segments(message, assets))
        if len(rows) + len(segments) > MAX_ROWS:
            raise _limit()
        for index, segment in enumerate(segments, 1):
            data = (
                info
                | segment
                | {"segment_index": index, "segment_count": len(segments)}
            )
            row = OUTPUT | {
                "started_at": message["created_at"],
                "ended_at": None,
                "data": data,
            }
            content_size = len(TEMPLATE.format_map(data).encode())
            row_size = _size(row)
            batch_size += row_size
            total_content += content_size
            if (
                _size(data) > MAX_DATA
                or content_size > MAX_CONTENT
                or row_size > MAX_RECORD
                or batch_size > MAX_BATCH
                or total_content > MAX_RENDERED
            ):
                raise _limit()
            rows.append(row)
    return rows


def process(raw, source):
    """Also verify the Core envelope (exclusive upper bound, even at midnight)."""
    rows = records(raw)
    turn = rows[0]["data"]["turn"]
    try:
        start = datetime.fromisoformat(turn["started_at"])
        end = datetime.fromisoformat(turn["ended_at"]) + timedelta(milliseconds=1)
        envelope = (
            datetime.fromisoformat(source["started_at"]),
            datetime.fromisoformat(source["ended_at"]),
        )
    except (ValueError, TypeError, OverflowError):
        raise _invalid() from None
    if envelope != (start, end):
        raise _invalid()
    return rows
