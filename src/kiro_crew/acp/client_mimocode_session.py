"""The MiMo Code session contract ``MimocodeAcpClient`` keeps.

MiMo Code, with no sign-in, no Xiaomi key and no ``model`` in its config, opens a
session on Xiaomi's hosted model and sends the first prompt there with no credential.
This module holds the session's answer: it refuses that session before its first
prompt (``acp/no_model_provider.py``). A turn that still reaches a model call MiMo Code
cannot make (a picked Xiaomi model with no sign-in gets 401) is answered ``end_turn``
with no content and zero usage, and MiMo Code puts nothing of the error on the wire;
:func:`raise_if_empty_turn` fails that turn instead of showing an empty reply.
It also holds the shell and Side Chat read permission deferrals the prompt loop of every
``AcpClient`` calls for this harness; their match of the running update and their re-queue
live in ``acp/mimocode_running_input.py``, which reads no client state.

Each function here whose first parameter is ``self`` is a method of the class it names
(``MimocodeAcpClient``, or ``AcpClient`` for the deferral). The class binds it by name,
so it reads the session's own state on the instance, and a patch of the method on the
class or on an instance reaches every caller.

Instance fields written: none.

Instance fields read: ``_buffer``, ``_resolved_model_id``, ``_side_read_only``,
``_tool_call_harness_tool_name``, ``_tool_call_is_shell``, ``_tool_call_params``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from kiro_crew.acp._dispatch import parse_prompt_token_usage
from kiro_crew.acp.client_timeouts import _MIMOCODE_PERMISSION_REFINEMENT_TIMEOUT
from kiro_crew.acp.harness_tool_names import MIMOCODE_READ_ONLY_BUILTINS
from kiro_crew.acp.mimocode_running_input import (
    _MIMOCODE_COMMANDLESS_SHELL_ASKS,
    _put_running_input_first,
)
from kiro_crew.acp.no_model_provider import (
    MIMOCODE_HOSTED_PREFIX,
    AcpNoModelProvider,
    is_mimocode_hosted_fallback,
    mimocode_empty_turn_message,
    mimocode_hosted_fallback_message,
)
from kiro_crew.acp.transport_errors import AcpError
from kiro_crew.acp.types import (
    METHOD_SESSION_UPDATE,
    UPDATE_AGENT_MESSAGE_CHUNK,
    UPDATE_AGENT_THOUGHT_CHUNK,
    UPDATE_PLAN,
    UPDATE_TOOL_CALL,
    UPDATE_TOOL_CALL_UPDATE,
    JsonRpcMessage,
)
from kiro_crew.acp.types_stop import STOP_REASON_END_TURN
from kiro_crew.security import redact_credentials, redact_exfiltration_urls

if TYPE_CHECKING:
    from kiro_crew.acp.client import AcpClient, MimocodeAcpClient


# The ``AcpClient`` hooks ``MimocodeAcpClient`` fills.

#: What the unasked-call tripwire tells the person on a MiMo Code session: the two
#: ways MiMo Code itself can answer an approval without Kiro Crew's gate.
MIMOCODE_UNASKED_CALL_TRIPWIRE_REMEDY = (
    "Start a new chat. Something answered or switched off the harness's "
    "approvals mid-session -- for MiMo Code, a request to its own loopback "
    "permission route, or an approval it stored earlier -- so its tool calls "
    "no longer reach Kiro Crew's gate."
)


def _refuse_harness_default_model(self: MimocodeAcpClient) -> None:
    """The refusal of a session left on Xiaomi's hosted model with no sign-in.

    Before the first prompt; see :func:`is_mimocode_hosted_fallback` for the test. The
    credential fact is the read-back's presence check, never the file's contents.
    """
    current = self._resolved_model_id or ""
    read_back = self._harness_read_back()
    if not is_mimocode_hosted_fallback(
        current,
        self._advertised_model_ids(),
        read_back.config_model,
        read_back.hosted_credential,
    ):
        return
    shown, _ = redact_exfiltration_urls(current)
    shown, _ = redact_credentials(shown)
    raise AcpNoModelProvider(mimocode_hosted_fallback_message(shown))


async def _defer_mimocode_shell_permission(
    self: AcpClient, msg: JsonRpcMessage, remaining: float
) -> bool:
    """Let MiMo Code's running shell update reach the cache before its permission.

    On MiMo Code a shell permission NEVER carries the command: the categories in
    :data:`_MIMOCODE_COMMANDLESS_SHELL_ASKS` ask with empty metadata, so the only
    trusted source of the command is the part's running update, and the two are
    published on separate bus events with no order between them. 0.1.15 delivered
    them adjacent but in either order (``test/fixtures/acp_frames/mimocode/
    session-live.jsonl``: update first on the first turn, request first on the
    second). So when a command-less shell request arrives first, the next frame is
    read, and if it is that update both are re-queued update first.

    Keyed on MiMo Code's own request shape, not only on the tool being a shell: a
    request of another category, or one for a call whose command is already
    cached, goes straight to the dispatcher. ``external_directory`` and ``bash``
    can both ask for one call; the first one reorders, and the second finds the
    command cached. The request's own ``rawInput`` never fills the trusted cache.
    """
    params = msg.params if isinstance(msg.params, dict) else {}
    tool_call = params.get("toolCall")
    tool_call = tool_call if isinstance(tool_call, dict) else {}
    call_id = tool_call.get("toolCallId")
    if tool_call.get("title") not in _MIMOCODE_COMMANDLESS_SHELL_ASKS:
        return False
    if not isinstance(call_id, str) or self._tool_call_is_shell.get(call_id) is not True:
        return False
    cached = self._tool_call_params.get(call_id, {})
    if isinstance(cached, dict) and cached.get("command"):
        return False
    following = await self._read_message(
        timeout=min(_MIMOCODE_PERMISSION_REFINEMENT_TIMEOUT, remaining)
    )
    return following is not None and _put_running_input_first(
        self._buffer, msg, following, call_id, "command"
    )


async def _defer_mimocode_side_read_permission(
    self: AcpClient, msg: JsonRpcMessage, remaining: float
) -> bool:
    """Let a MiMo Code Side Chat read's running update reach the cache first.

    A side read is allowed only on its target as the harness parsed it, and the
    trusted source of that is the part's running update: the call's first
    ``tool_call`` frame states ``rawInput: {}``, and the permission's own
    ``rawInput`` is the request's metadata, which never fills the trusted cache.
    0.1.15 sent the update before the ``read`` request and after the ``grep`` and
    ``glob`` ones (``test/fixtures/acp_frames/mimocode/side-read-only-live.jsonl``),
    so a request that arrives first is held for one frame, as a shell one is.

    Side Chat only, and only for a call the tool_call frame named as one of
    :data:`~kiro_crew.acp.harness_tool_names.MIMOCODE_READ_ONLY_BUILTINS`.
    """
    if not getattr(self, "_side_read_only", False):
        return False
    params = msg.params if isinstance(msg.params, dict) else {}
    tool_call = params.get("toolCall")
    tool_call = tool_call if isinstance(tool_call, dict) else {}
    call_id = tool_call.get("toolCallId")
    if not isinstance(call_id, str):
        return False
    names = getattr(self, "_tool_call_harness_tool_name", None) or {}
    entry = MIMOCODE_READ_ONLY_BUILTINS.get(names.get(call_id, ""))
    if entry is None:
        return False
    cached = self._tool_call_params.get(call_id, {})
    if isinstance(cached, dict) and cached.get(entry[1]):
        return False
    following = await self._read_message(
        timeout=min(_MIMOCODE_PERMISSION_REFINEMENT_TIMEOUT, remaining)
    )
    return following is not None and _put_running_input_first(
        self._buffer, msg, following, call_id, entry[1]
    )


#: The ``session/update`` kinds that show MiMo Code answered a turn. A ``usage_update``
#: is not one: a signed-out failed call sends one, with ``used`` 0.
_TURN_CONTENT_UPDATES = frozenset(
    {
        UPDATE_AGENT_MESSAGE_CHUNK,
        UPDATE_AGENT_THOUGHT_CHUNK,
        UPDATE_TOOL_CALL,
        UPDATE_TOOL_CALL_UPDATE,
        UPDATE_PLAN,
    }
)


def is_turn_content(msg: JsonRpcMessage) -> bool:
    """Whether *msg* is a ``session/update`` that carries part of a turn's answer."""
    if msg.method != METHOD_SESSION_UPDATE or not isinstance(msg.params, dict):
        return False
    update = msg.params.get("update")
    return isinstance(update, dict) and update.get("sessionUpdate") in _TURN_CONTENT_UPDATES


def _reports_zero_usage(result: dict[str, Any]) -> bool:
    """Whether the prompt answer carries a ``usage`` whose every count is zero.

    A missing ``usage`` is not zero: MiMo Code answers a prompt it drops on a busy
    session with no usage at all (``backends_turns.ACP_BACKENDS_STEER_CONCURRENT_PROMPT``).
    """
    usage = result.get("usage")
    if not isinstance(usage, dict):
        return False
    counts = parse_prompt_token_usage(result)
    total = usage.get("totalTokens")
    if counts is None and total is None:
        return False
    return not any(counts or ()) and not total


def raise_if_empty_turn(client: AcpClient, msg: JsonRpcMessage) -> None:
    """Fail the turn whose prompt answer *msg* is ``end_turn`` with zero usage.

    Not a bound method: ``_prompt_loop`` calls it with a MiMo Code *client*. Called by
    the read loop only on the prompt's answer and only when no
    :func:`is_turn_content` frame came before it, so a turn that answered (text, a tool
    call, even one Crew refused) is never failed for its zero count. Not retried: the
    same call gets the same answer. ``sign_in_needed`` is set when the session is on a
    Xiaomi hosted model and the read-back found no sign-in.
    """
    result = msg.result
    if not isinstance(result, dict) or result.get("stopReason") != STOP_REASON_END_TURN:
        return
    if not _reports_zero_usage(result):
        return
    current = client._resolved_model_id or client._model or ""
    signed_out = current.startswith(MIMOCODE_HOSTED_PREFIX) and not (
        client._harness_read_back().hosted_credential
    )
    shown, _ = redact_exfiltration_urls(current)
    shown, _ = redact_credentials(shown)
    error = AcpError(
        mimocode_empty_turn_message(shown, signed_out), transient=False, user_worded=True
    )
    error.sign_in_needed = signed_out
    raise error
