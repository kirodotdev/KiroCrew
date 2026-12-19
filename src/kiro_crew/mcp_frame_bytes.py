"""Each stdin frame's wire bytes, for the fabric's held-bytes bound: loaded only with the
switch on, by ``mcp_shared_wire``'s two reads, which size each frame as they read it
(the Windows pump and the early answers read before the dispatch loop exists)."""

from __future__ import annotations

from typing import Any, Callable

#: The key a frame's wire bytes ride under on its request and on a call's arguments. The
#: reader sets it after the parse, so a client that sends it is overwritten;
#: ``LoopFabric.wrap_call`` takes it off the arguments before the tool runs.
WIRE_BYTES = "\x00kirocrew-wire-bytes"


class _Counted:
    """A stdin whose ``buffer`` counts what ``_read_message`` reads (it reads no other)."""

    def __init__(self, stdin: Any) -> None:
        self.buffer, self.raw, self.n = self, stdin.buffer, 0

    def readline(self, *a: Any) -> bytes:
        return self._count(self.raw.readline(*a))

    def read(self, *a: Any) -> bytes:
        return self._count(self.raw.read(*a))

    def _count(self, data: bytes) -> bytes:
        self.n += len(data)
        return data


def read_sized(read: Callable[[Any], Any], stdin: Any) -> Any:
    """One frame from *read*, its wire bytes on it and on a ``tools/call``'s arguments."""
    counted = _Counted(stdin)
    msg = read(counted)
    if isinstance(msg, dict):
        msg[WIRE_BYTES] = counted.n
        params = msg.get("params")
        if msg.get("method") == "tools/call" and isinstance(params, dict):
            if params.get("arguments") is None:  # main reads both as a fresh {}
                params["arguments"] = {}
            if isinstance(params["arguments"], dict):
                params["arguments"][WIRE_BYTES] = counted.n
    return msg


def read_frame(stdin: Any) -> Any:
    """The next frame from *stdin*, sized: the wire's reader looked up per frame."""
    from kiro_crew import mcp_shared_wire  # the facade's patch of the reader lands there

    return read_sized(mcp_shared_wire._read_message, stdin)
