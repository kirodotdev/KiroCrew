"""The remote end of the MCP relay (:mod:`kiro_crew.acp.mcp_relay_run`).

A module of its own, so a relay in front of a stdio server never loads the HTTP client.
"""

from __future__ import annotations

import threading
from typing import Any

from kiro_crew.acp.mcp_relay_run import Gate, encoded, messages_of
from kiro_crew.kas_http_bridge import Bridge

#: How soon a send that is still waiting notices that the gate gave up.
_GIVEN_UP_POLL_SECS = 0.1


class RelayBridge(Bridge):
    """The bridge to a remote server, with the relay's gate asked about each message.

    It tries streamable HTTP first and falls back to the older ``sse`` transport, as
    :class:`~kiro_crew.kas_http_bridge.Bridge` does.
    """

    def __init__(self, url: str, headers: dict[str, str], *, gate: Gate, **kwargs: Any) -> None:
        super().__init__(url, headers, **kwargs)
        self._gate = gate

    def send(self, line: bytes) -> None:
        messages = messages_of(line)
        if messages is None:
            super().send(line)  # which says that the line is not JSON
            return
        for msg in messages:
            if self._gate.from_harness(msg):
                self._send_one(encoded(msg))

    def _send_one(self, line: bytes) -> None:
        """Send *line*; return at once when the gate gives up on the server meanwhile.

        ``initialize`` and the notification after it are sent on the thread that reads the
        harness, so a server that leaves either unanswered would keep the next message
        from being read, and so from being answered in the server's place.
        """
        if not self._gate.starting:
            super().send(line)
            return
        worker = threading.Thread(target=super().send, args=(line,), daemon=True)
        worker.start()
        while worker.is_alive() and not self._gate.standing_in:
            worker.join(_GIVEN_UP_POLL_SECS)
            if worker.is_alive():
                self._gate.give_up_if_late()

    def _emit(self, msg: Any) -> Any:
        answered, passed = [], []
        for item in msg if isinstance(msg, list) else [msg]:
            out = self._gate.from_server(item)
            if out is not None:
                passed.append(out)
            elif isinstance(item, dict) and "method" not in item and "id" in item:
                answered.append(item["id"])
        return [*answered, *(super()._emit(passed) if passed else [])]

    def _fail(self, ids: list[Any], reason: str) -> None:
        if not self._gate.failed(reason, ids):
            super()._fail(ids, reason)
