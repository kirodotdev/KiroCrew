"""Tell Google Antigravity's own "trust this folder's hooks?" question from a tool call.

When a session's folder carries a hooks file (``.agents/hooks.json`` and its
spellings) that Antigravity has not been told to trust, Antigravity 1.5.2 asks
before the first tool call of a turn whether to trust the folder's authors to run
those hooks (``acp_server/hooks.py`` ``load_hooks_config_async``). The question
arrives as an ordinary ``session/request_permission`` whose one-call allow option
is ``trust`` and whose refusal is ``deny``. A ``trust`` answer is stored for the
folder in Antigravity's own trust file, so the hooks run in every later session
there with no further question.

Antigravity writes the options of a request, not the model, and an ordinary tool
request offers its one-call allow as ``allow`` (captured in
``test/fixtures/acp_frames/antigravity/``). So the ``trust`` option, with no
allow-always beside it and no MCP marker, is what names the question; a title
that merely reads like it does not. A request named here is for a person only
(``person_ask``): no approval mode answers it, and a surface with nobody to ask
answers ``deny``.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.acp_backends import ACP_BACKEND_ANTIGRAVITY

#: The optionId Antigravity offers as the one-call allow of its hooks-trust question.
TRUST_OPTION_ID = "trust"


def _names_mcp(tool_call: Any) -> bool:
    meta = tool_call.get("_meta") if isinstance(tool_call, dict) else None
    return isinstance(meta, dict) and ("mcp" in meta or "is_mcp_tool_call" in meta)


def is_hooks_trust_ask(harness_backend: str, params: object) -> bool:
    """Whether *params* (a ``session/request_permission``'s) is Antigravity's hooks-trust question."""
    is_antigravity = harness_backend == ACP_BACKEND_ANTIGRAVITY
    if not is_antigravity or not isinstance(params, dict):
        return False
    if _names_mcp(params.get("toolCall")):
        return False
    options = params.get("options")
    if not isinstance(options, list):
        return False
    kinds = {
        opt.get("optionId"): opt.get("kind")
        for opt in options
        if isinstance(opt, dict) and isinstance(opt.get("optionId"), str)
    }
    return kinds.get(TRUST_OPTION_ID) == "allow_once" and "allow_always" not in kinds.values()
