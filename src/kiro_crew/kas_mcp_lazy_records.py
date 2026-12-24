"""What the lazy MCP launcher keeps of its server's answers: their keys, bounds and equality.

Standard library only: :mod:`kiro_crew.kas_mcp_lazy` runs as a file with ``-I -S`` and
loads this one by its path. gatewayd's per-chat record keeps the same shape through that
module's names (``mcp_gateway.per_chat_record``).
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

#: What a launcher keeps of its server's list answers, in memory and in its file: how
#: many (KAS asks four lists; paging adds one per page), a key's length, and the JSON
#: bytes of one answer and of all of them. The values of
#: ``mcp_gateway.per_chat_record``, which this file cannot import (a test pins them).
#: An answer past one of them is relayed and not kept, so it is never asked again.
MAX_LISTS = 32
MAX_LIST_KEY_BYTES = 4 << 10
MAX_ANSWER_BYTES, MAX_RECORD_BYTES = 1 << 20, 2 << 20


def _key(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _list_key(method: str, params: Any) -> str:
    """The recorded-answer key of a list request: its method and params, without ``_meta``."""
    if isinstance(params, dict):
        params = {k: v for k, v in params.items() if k != "_meta"}
    return method + "\0" + _key(params)


def list_key(method: str, params: Any) -> str:
    """The key a handshake or list answer is recorded under (:func:`_list_key`)."""
    return _list_key(method, params)


def _same_json(a: Any, b: Any) -> bool:
    """JSON equality: ``1``, ``true`` and ``1.0`` differ, as they do to a client."""
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def with_handshake(data: dict[str, Any], init_key: str, result: Any) -> tuple[dict[str, Any], bool]:
    """*data* with the handshake answer *result*, and whether it was already the record.

    A new handshake answer may come with other lists, so it keeps none of the old.
    """
    entry = {"key": init_key, "result": result}
    if _same_json(data.get("init"), entry):
        return data, True
    return {"init": entry, "lists": {}}, False


def with_list(data: dict[str, Any], list_key: str, result: Any) -> bool:
    """Record the list answer *result* in *data*; whether that changed it."""
    lists = data.setdefault("lists", {})
    if not isinstance(lists, dict) or _same_json(lists.get(list_key), result):
        return False
    lists[list_key] = result
    return True


def digest(value: Any) -> str:
    """*value* as its JSON's digest: what tells a changed handshake answer, of any size."""
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _json_size(value: Any) -> int:
    return len(json.dumps(value, separators=(",", ":")))


def within_bounds(lists: dict[str, Any], list_key: str, result: Any) -> bool:
    """Whether *lists* may hold *result* under *list_key* (:data:`MAX_LISTS` and the rest).

    A new key is refused when the table is full and nothing is dropped for it: the first
    page of each list, which every session asks for, is there before any later page.
    """
    others = {k: v for k, v in lists.items() if k != list_key}
    size = len(list_key) + _json_size(result)
    return (
        len(others) < MAX_LISTS
        and len(list_key) <= MAX_LIST_KEY_BYTES
        and size <= MAX_ANSWER_BYTES
        and size + sum(len(k) + _json_size(v) for k, v in others.items()) <= MAX_RECORD_BYTES
    )


def _names_unknown_tool(msg: dict[str, Any]) -> bool:
    """Whether a server's answer says the called tool does not exist."""
    error = msg.get("error")
    if isinstance(error, dict) and "unknown tool" in str(error.get("message", "")).lower():
        return True
    result = msg.get("result")
    if isinstance(result, dict) and result.get("isError") is True:
        for part in result.get("content") or ():
            if isinstance(part, dict) and "unknown tool" in str(part.get("text", "")).lower():
                return True
    return False
