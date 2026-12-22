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


def submit_result(name: str, args: dict[str, Any]) -> str:
    sk, err = mcp_core.require_strict_session_key(
        "Error: this session's identity could not be verified, so the result was not "
        "handed over."
    )
    if err:
        return err
    d = mcp_core._post(ROUTE, {"arguments": args}, session_key=sk)
    if not isinstance(d, dict):
        return "Error: the gateway did not answer, so the result was not handed over."
    if d.get("ok") is True:
        return "The result was handed to the app. End your turn now."
    reason = d.get("error") or "the gateway refused it"
    return f"Error: the result was not accepted: {reason}"


HANDLERS: dict[str, Callable[[str, dict[str, Any]], str]] = {
    RESULT_TOOL: submit_result,
}
