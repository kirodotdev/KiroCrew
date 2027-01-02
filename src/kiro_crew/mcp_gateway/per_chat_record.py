"""The handshake and list answers of a per-chat server while no copy of it runs.

The lazy launcher's record shape and merge rules (:mod:`kiro_crew.kas_mcp_lazy`), held in
this gatewayd process's memory only (:data:`_HELD`): its directory is writable from
inside the agent sandbox, so no file there is ever read. gatewayd fills it from a copy
it started and answers a chat's ``initialize`` and list requests from it until the
chat's first call starts one (``mcp_gateway.http_front``). It also keeps the list
requests a copy answered "method not found" (:data:`UNSUPPORTED`).

The key is gatewayd's own: a digest of the server name, the launch identity the
hazard ledger uses (``hazards.launch_identity``), the folder the copy runs in and its
sandbox tier, because gatewayd holds the launch it runs and not the declaration a
launcher was handed, and a server's lists can depend on its folder and on what its
sandbox lets it see; the digest of the engine's ``agent.env`` map, secret values too;
and the declaring agent. A new launch (a command, env, credential, agent, binary,
folder or sandbox change)
starts a new record, and a new gatewayd process starts with none.

Callers run these off the event loop.
"""

from __future__ import annotations

import copy
import functools
import hashlib
import json
import threading
from typing import Any, Callable, TypeVar

from kiro_crew import kas_mcp_lazy

_T = TypeVar("_T")

#: gatewayd's worker threads write one record for many chats; its read, merge and
#: write run one at a time, so no update is lost.
_WRITE_LOCK = threading.Lock()
#: The most list answers (and "method not found" lists) one record keeps, oldest
#: dropped first. KAS asks four lists with params ``{}``; paging adds one per page.
MAX_LISTS = 32
#: The most records held, oldest written dropped first: one per per-chat server and
#: launch identity, about a dozen on a host, so a dropped one only costs a copy start.
MAX_RECORDS = 256
#: A key is the chat's own params (ASCII JSON, a cursor or the client's capabilities) and
#: the front takes 64 MiB bodies: the answer to a longer one is relayed, not recorded.
MAX_LIST_KEY_BYTES = 4 << 10
MAX_HANDSHAKE_KEY_BYTES = 64 << 10
#: ``(record_dir(), key)`` -> the record, as this process's own copies answered.
#: ``record_dir()`` is under the data home, which the test floor pins per test.
_HELD: dict[tuple[str, str], dict[str, Any]] = {}  # process-cache-ok: keyed by record_dir()
#: Answers' JSON bytes: one answer (a real tools list is a few hundred KB), one record,
#: all records. Each record's size is counted once, when it is written.
MAX_ANSWER_BYTES, MAX_RECORD_BYTES, MAX_HELD_BYTES = 1 << 20, 2 << 20, 64 << 20
_SIZES: dict[tuple[str, str], int] = {}  # process-cache-ok: keyed by record_dir(), as _HELD
_DUMPS = functools.partial(json.dumps, separators=(",", ":"), default=str)


def _read(directory: str, key: str) -> dict[str, Any]:
    return copy.deepcopy(_HELD.get((directory, key), {}))


def _write(directory: str, key: str, data: dict[str, Any]) -> None:
    """Hold *data* as the newest record, each part and the whole within its cap."""
    lists, unsupported = data.get("lists"), data.get(UNSUPPORTED)
    while isinstance(lists, dict) and len(lists) > MAX_LISTS:
        del lists[next(iter(lists))]
    if isinstance(unsupported, list):
        del unsupported[:-MAX_LISTS]
    _HELD.pop((directory, key), None)
    _SIZES.pop((directory, key), None)
    size = len(_DUMPS(data.get("init"))) + len(_DUMPS(unsupported))
    if size > MAX_ANSWER_BYTES:  # no record: the copy answers each chat itself
        return
    lists = lists if isinstance(lists, dict) else {}
    sizes = {name: len(name) + len(_DUMPS(v)) for name, v in lists.items()}
    for name in [n for n, s in sizes.items() if s > MAX_ANSWER_BYTES]:
        del lists[name], sizes[name]
    while sizes and size + sum(sizes.values()) > MAX_RECORD_BYTES:
        del lists[(name := next(iter(sizes)))], sizes[name]
    _HELD[(directory, key)] = data
    _SIZES[(directory, key)] = size + sum(sizes.values())
    while len(_HELD) > MAX_RECORDS or sum(_SIZES.values()) > MAX_HELD_BYTES:
        del _SIZES[(oldest := next(iter(_HELD)))], _HELD[oldest]


def _serialized(fn: Callable[..., _T]) -> Callable[..., _T]:
    @functools.wraps(fn)
    def run(*args: Any, **kwargs: Any) -> _T:
        with _WRITE_LOCK:
            return fn(*args, **kwargs)

    return run


def record_dir() -> str:
    from kiro_crew.agent_sdk.kas_mcp_sessions import cache_dir

    return str(cache_dir())


def record_key(
    server_name: str, launch_identity: str, work_dir: str = "", sandbox: str = ""
) -> str:
    """The record's key for one launch of *server_name* in *work_dir* under *sandbox*
    (hex, as the launcher requires)."""
    blob = json.dumps(
        ["gatewayd", server_name, launch_identity, work_dir, sandbox], separators=(",", ":")
    )
    return hashlib.sha256(blob.encode("utf-8", "replace")).hexdigest()


def recorded_handshake(key: str, method: str, params: Any) -> Any | None:
    """The recorded answer to this handshake request, or ``None`` when there is none."""
    init = _read(record_dir(), key).get("init")
    if not isinstance(init, dict) or "result" not in init:
        return None
    if init.get("key") != kas_mcp_lazy.list_key(method, params):
        return None
    return init["result"]


def recorded_list(key: str, method: str, params: Any) -> Any | None:
    """The recorded answer to this list request, or ``None``."""
    lists = _read(record_dir(), key).get("lists")
    if not isinstance(lists, dict):
        return None
    return lists.get(kas_mcp_lazy.list_key(method, params))


@_serialized
def note_handshake(key: str, method: str, params: Any, result: Any) -> None:
    """Record a copy's handshake answer, as the launcher does."""
    directory = record_dir()
    data = _read(directory, key)
    init_key = kas_mcp_lazy.list_key(method, params)
    if len(init_key) > MAX_HANDSHAKE_KEY_BYTES:
        return
    data, same = kas_mcp_lazy.with_handshake(data, init_key, result)
    if not same:
        _write(directory, key, data)


@_serialized
def note_list(key: str, method: str, params: Any, result: Any) -> bool:
    """Record a copy's list answer; whether it differs from the record."""
    directory = record_dir()
    data = _read(directory, key)
    list_key = kas_mcp_lazy.list_key(method, params)
    if len(list_key) > MAX_LIST_KEY_BYTES:
        return False
    unsupported = _unsupported(data)
    was_unsupported = list_key in unsupported
    if was_unsupported:
        unsupported.remove(list_key)
    if not kas_mcp_lazy.with_list(data, list_key, result) and not was_unsupported:
        return False
    _write(directory, key, data)
    return True


def _unsupported(data: dict[str, Any]) -> list[str]:
    value = data.get(UNSUPPORTED)
    if not isinstance(value, list):
        value = data[UNSUPPORTED] = []
    return value


#: The record's entry for the list requests the server answered "method not found":
#: a fact of its code and launch, as a list answer is. The launcher reads no such
#: entry, and a new handshake answer drops it with the lists (``with_handshake``).
UNSUPPORTED = "unsupported"
#: JSON-RPC "method not found": the one error answer a record keeps.
METHOD_NOT_FOUND = -32601


def recorded_unsupported(key: str, method: str, params: Any) -> bool:
    """Whether the server answered this list request "method not found"."""
    value = _read(record_dir(), key).get(UNSUPPORTED)
    return isinstance(value, list) and kas_mcp_lazy.list_key(method, params) in value


@_serialized
def note_unsupported(key: str, method: str, params: Any) -> bool:
    """Record that a copy answered this list request "method not found"; whether new."""
    directory = record_dir()
    data = _read(directory, key)
    list_key = kas_mcp_lazy.list_key(method, params)
    if len(list_key) > MAX_LIST_KEY_BYTES:
        return False
    unsupported = _unsupported(data)
    lists = data.get("lists")
    had_list = isinstance(lists, dict) and lists.pop(list_key, None) is not None
    if list_key in unsupported and not had_list:
        return False
    if list_key not in unsupported:
        unsupported.append(list_key)
    _write(directory, key, data)
    return True
