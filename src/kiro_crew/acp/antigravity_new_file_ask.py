"""Carry an allowed Google Antigravity new-file ask to the step that writes the file.

Antigravity 1.4.4 asks about a new file under one tool-call id and writes it under
another. The ask is a ``tool_call`` titled ``Run create_file?`` with its 32-hex id,
then ``session/request_permission`` for that id; once Crew allows it, the write runs
as a NEW ``tool_call`` titled ``Running edit_file`` under ``<sessionId>:<n>``, which
completes, and only then is the asked id swept ``failed``. Captured live in
``test/fixtures/acp_frames/antigravity/new-file-live.jsonl``. An edit of an
existing file asks and runs under one id, so it never reaches this module.

The completed-unasked tripwire (``client_permissions._tripwire_pi_gate``) trusts a
completed call only by its own id, so without this every allowed new file ended the
session. Here one allowed ask vouches for at most one step, read from the frames
alone (the text-only reader runs the tripwire before any name is cached):

* :func:`note_prompt` records ``prompt id -> path`` at the permission frame, for a
  ``Run create_file?`` ask with no MCP marker and exactly one location;
* :func:`bind_step` binds ``step id -> prompt id`` at the step's ``in_progress``
  ``Running edit_file`` frame, to the OLDEST recorded prompt on the same exact path
  that is still asked, not denied, answered (no request outstanding) and unbound;
* :func:`settle_step` consumes the prompt at the bound step's terminal frame,
  ``completed`` or ``failed``, and vouches for a ``completed`` step only when its
  prompt is, at that moment, still asked, not denied and not outstanding. A step
  it vouches for at a ``failed`` frame (a step error) leaves the tripwire a per-id
  record that covers that step's one later ``completed``.

Anything else binds nothing, and the step trips as any unasked call does. Reached on
the Antigravity backend only, whose spawn arms the tripwire.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from kiro_crew.agent_sdk.backends import ACP_BACKEND_ANTIGRAVITY

if TYPE_CHECKING:  # pragma: no cover
    from kiro_crew.acp.client import AcpClient

#: The title of the permission frame that asks about a new file, and of the step
#: that writes it once allowed (agy 1.4.4 ``server.py``: ``Run {name}?`` for an ask,
#: ``Running {name}`` for an execution step; the two names differ for a new file).
NEW_FILE_PROMPT_TITLE = "Run create_file?"
NEW_FILE_STEP_TITLE = "Running edit_file"


def _armed(client: AcpClient) -> bool:
    return getattr(client, "backend", None) == ACP_BACKEND_ANTIGRAVITY


def _names_mcp(frame: dict[str, Any]) -> bool:
    """Whether the frame carries an MCP marker Antigravity 1.4.4 stamps in ``_meta``."""
    meta = frame.get("_meta")
    return isinstance(meta, dict) and ("mcp" in meta or "is_mcp_tool_call" in meta)


def _single_path(frame: dict[str, Any]) -> str:
    """The one ``locations[].path`` the frame states, or "" unless there is exactly one."""
    locations = frame.get("locations")
    if not isinstance(locations, list) or len(locations) != 1:
        return ""
    location = locations[0]
    path = location.get("path") if isinstance(location, dict) else None
    return path if isinstance(path, str) else ""


def note_prompt(client: AcpClient, tool_call: dict[str, Any], tool_call_id: str) -> None:
    """Record an asked new-file prompt's path; called where the ask is recorded."""
    if not _armed(client) or tool_call.get("title") != NEW_FILE_PROMPT_TITLE:
        return
    path = _single_path(tool_call)
    if path and not _names_mcp(tool_call):
        client._antigravity_new_file_prompts[tool_call_id] = path


def bind_step(client: AcpClient, update: dict[str, Any]) -> None:
    """Bind a new-file step at its execution frame to the oldest matching answered ask."""
    if not _armed(client):
        return
    if update.get("status") != "in_progress" or update.get("title") != NEW_FILE_STEP_TITLE:
        return
    step_id = update.get("toolCallId")
    bound = client._antigravity_new_file_steps
    if not isinstance(step_id, str) or not step_id or step_id in bound:
        return
    if step_id in client._pi_gate_asked_ids or _names_mcp(update):
        return
    path = _single_path(update)
    if not path:
        return
    outstanding = set(client._pi_gate_request_tool.values())
    taken = set(bound.values())
    for prompt_id, prompt_path in client._antigravity_new_file_prompts.items():
        if (
            prompt_path == path
            and prompt_id in client._pi_gate_asked_ids
            and prompt_id not in client._pi_gate_denied_ids
            and prompt_id not in outstanding
            and prompt_id not in taken
        ):
            bound[step_id] = prompt_id
            return


def settle_step(client: AcpClient, tool_call_id: str) -> bool:
    """At a terminal frame: consume what *tool_call_id* holds; True vouches for its step.

    A prompt's own terminal frame drops its record. A bound step's consumes its
    prompt whichever way the step ended, so a prompt binds once, ever; the step is
    vouched for only when the prompt is still asked, not denied and not outstanding.
    """
    if not _armed(client):
        return False
    client._antigravity_new_file_prompts.pop(tool_call_id, None)
    prompt_id = client._antigravity_new_file_steps.pop(tool_call_id, None)
    if prompt_id is None:
        return False
    vouched = (
        prompt_id in client._pi_gate_asked_ids
        and prompt_id not in client._pi_gate_denied_ids
        and prompt_id not in client._pi_gate_request_tool.values()
    )
    client._pi_gate_asked_ids.discard(prompt_id)
    client._antigravity_new_file_prompts.pop(prompt_id, None)
    return vouched
