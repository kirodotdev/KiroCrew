"""Which harness sessions report a brokered sub-agent reply, with the runtime fabric on.

With the runtime fabric on, ``kirocrew-core`` is a shared stub for every chat, so each
``spawn_sub_agents`` reply is a relayed one and its mark needs the harness's own report of
that reply (``kiro_crew.spawn_call_receipts``). Main takes that report from kiro-cli alone,
which is enough there because main shares no ``kirocrew-core`` by default. Here a chat on
any other harness would be woken once more by each child its own call already returned.

The report is a ``completed`` tool result of the parent's own session whose text is the
reply. Only the digest is matched, not the tool's name, which half the harnesses leave off
the frame: the reply names each child by its random run id, so a result holds that text
only once the harness received the whole reply. KAS cuts a reply of 30,000 characters or
more on the wire, so the digest of a long reply is taken in the form KAS sends
(``kiro_crew.spawn_reply_cut_fabric``). A reply the broker spilled or a stub's error frame
has another text, confirms nothing, and the completions are delivered.

On kiro-cli main's parser notes ``spawn_sub_agents`` calls alone. A ``spawn_status`` read
marks here too, so its reply is noted here; without that no report could confirm it.

Imported only with the fabric on.
"""

from __future__ import annotations

from typing import Any

from kiro_crew import spawn_call_receipts
from kiro_crew.acp._dispatch_parts.tool_result_events import _mcp_result_text
from kiro_crew.acp_backends import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_CODEX,
    ACP_BACKEND_COPILOT,
    ACP_BACKEND_DEEPSEEK,
    ACP_BACKEND_GOOSE,
    ACP_BACKEND_KAS,
    ACP_BACKEND_MIMOCODE,
    ACP_BACKEND_OPENCODE,
    ACP_BACKEND_PI,
    ACP_BACKEND_STRANDS,
    ACP_BACKENDS_SPAWN_CALL_RECEIPTS,
)

#: The harnesses whose captured ``completed`` frames carry an MCP result's text
#: (``test/fixtures/acp_frames/<harness>/``), beside kiro-cli
#: (:data:`ACP_BACKENDS_SPAWN_CALL_RECEIPTS`), whose ``spawn_sub_agents`` calls the shared
#: parser notes and whose ``spawn_status`` reads :func:`note_result` does. Those captures
#: are short. KAS cuts a long result and is matched in that form; whether another harness
#: cuts one is not known, and a reply it cut its own way would confirm nothing.
#: Antigravity is not one: its terminal frame carries the call's title, not its result.
REPORTING_BACKENDS: frozenset[str] = frozenset(
    {
        ACP_BACKEND_CLAUDE,
        ACP_BACKEND_CODEX,
        ACP_BACKEND_COPILOT,
        ACP_BACKEND_DEEPSEEK,
        ACP_BACKEND_GOOSE,
        ACP_BACKEND_KAS,
        ACP_BACKEND_MIMOCODE,
        ACP_BACKEND_OPENCODE,
        ACP_BACKEND_PI,
        ACP_BACKEND_STRANDS,
    }
)

#: Where a harness puts the result's text inside a ``rawOutput`` object: KAS, then
#: opencode and MiMo Code, then the MCP result itself (pi, and codex under ``result``).
_TEXT_KEYS = ("response", "output", "content")


def reports_replies(provider: Any, scope: Any) -> bool:
    """Whether the parent's harness reports, under its session *scope*, the reply a
    relayed mark waits for: kiro-cli as on main, or a member of
    :data:`REPORTING_BACKENDS`."""
    from kiro_crew.agent_sdk.capabilities import capabilities_of

    if not isinstance(scope, str) or not scope:
        return False
    if capabilities_of(provider).reports_spawn_call_receipts is True:
        return True
    return capabilities_of(provider).backend in REPORTING_BACKENDS


def _joined(blocks: Any) -> str | None:
    """The text of MCP content *blocks* (or ACP's, which nest each under ``content``)."""
    if not isinstance(blocks, list) or not blocks:
        return None
    texts: list[str] = []
    for block in blocks:
        if isinstance(block, dict) and isinstance(block.get("content"), dict):
            block = block["content"]
        text = block.get("text") if isinstance(block, dict) else None
        if not isinstance(text, str):
            return None
        texts.append(text)
    return "\n".join(texts)


def result_text(update: dict[str, Any]) -> str | None:
    """The text of the MCP result a terminal frame carries, or None.

    kiro-cli's ``rawOutput.items[].Json`` is read as main's parser reads it. Elsewhere
    ``rawOutput`` first, since ``content`` is the harness's display copy; a harness that
    sends no ``rawOutput`` (goose, deepseek, strands) carries it in ``content`` alone.
    """
    text = _mcp_result_text(update)
    if text is not None:
        return text
    raw = update.get("rawOutput")
    if isinstance(raw, dict) and isinstance(raw.get("result"), dict):
        raw = raw["result"]
    if isinstance(raw, dict):
        for key in _TEXT_KEYS:
            value = raw.get(key)
            text = value if isinstance(value, str) else _joined(value)
            if text is not None:
                return text
    text = _joined(raw)
    return text if text is not None else _joined(update.get("content"))


def run_tag(agent_id: str) -> str:
    """What a shared ``spawn_status`` reply ends with, so its digest names one run."""
    return f"\n\n[sub-agent run {agent_id}]"


def _is_tagged_read(text: str) -> bool:
    """Whether *text* is a ``spawn_status`` read under its :func:`run_tag`."""
    return text.endswith("]") and "\n\n[sub-agent run " in text[-200:]


def _names_a_run(text: str) -> bool:
    """Whether *text* has the shape of a reply a relayed mark can wait for: a
    ``spawn_sub_agents`` record, or a tagged ``spawn_status`` read."""
    return ('"id": "' in text and '"status": "' in text) or _is_tagged_read(text)


def note_result(session: str, backend: str, update: dict[str, Any]) -> None:
    """Note a ``completed`` result of *session* that names the run it returns.

    The shape test only keeps every other tool's results out of the capped set of
    reports; the digest is what confirms a mark. kiro-cli's ``spawn_sub_agents`` results
    are main's parser's to note, so only a tagged read is taken from it.
    """
    if backend in ACP_BACKENDS_SPAWN_CALL_RECEIPTS:
        can_wait = _is_tagged_read
    elif backend in REPORTING_BACKENDS:
        can_wait = _names_a_run
    else:
        return
    call = update.get("toolCallId")
    if update.get("status") != "completed" or not isinstance(call, str):
        return
    text = result_text(update)
    if text is not None and can_wait(text):
        spawn_call_receipts.note_terminal(session, call, text)
