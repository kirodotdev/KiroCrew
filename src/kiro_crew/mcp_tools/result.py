"""The ``submit_result`` tool: hand a ``json_schema`` turn's result to the gateway.

A thin call. The handler judges nothing: it sends the arguments, for the strictly
verified calling session, to ``/api/crew-api/turn-result``. The gateway checks them
against the schema the turn's request sent and keeps them as the turn's answer, or says
what is wrong, which this answers to the agent so it can call again
(``dashboard.crew_api_structured_output``).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Final

from kiro_crew import mcp_core
from kiro_crew.mcp_tools.catalog.result import RESULT_TOOL, schemas  # noqa: F401

#: The gateway route the arguments go to.
ROUTE: Final = "/api/crew-api/turn-result"

#: How long the tool waits for the gateway's answer. The gateway ends its checks well before
#: this (``crew_api_structured_output.CHECK_SECS``), so the agent hears what became of them.
WAIT_SECS: Final = 30.0


def submit_result(name: str, args: dict[str, Any]) -> str:
    sk, err = mcp_core.require_strict_session_key(
        "Error: this session's identity could not be verified, so the result was not "
        "handed over."
    )
    if err:
        return err
    d = mcp_core._post(ROUTE, {"arguments": args}, session_key=sk, timeout=WAIT_SECS)
    if not isinstance(d, dict) or d.get("transport_error") or d.get("server_fault"):
        # The gateway may have kept it. A turn that ends without a result is asked once more.
        return (
            "Error: the gateway gave no clear answer, so the result may have been taken. "
            f"Do not call {RESULT_TOOL} again in this turn. End your turn now."
        )
    if d.get("ok") is True and d.get("superseded"):
        return (
            "A later call already handed a result to the app, and that one is kept. "
            f"Do not call {RESULT_TOOL} again. End your turn now."
        )
    if d.get("ok") is True:
        return "The result was handed to the app. End your turn now."
    if d.get("not_sent") or d.get("refused"):
        return (
            f"Error: the result was not handed over: {d.get('error') or 'no gateway'}. "
            f"Call {RESULT_TOOL} again."
        )
    reason = d.get("error") or "the gateway refused it"
    return f"Error: the result was not accepted: {reason}"


HANDLERS: dict[str, Callable[[str, dict[str, Any]], str]] = {
    RESULT_TOOL: submit_result,
}
