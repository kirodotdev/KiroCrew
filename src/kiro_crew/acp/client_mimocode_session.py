"""The MiMo Code session contract ``MimocodeAcpClient`` keeps.

MiMo Code, with no sign-in, no Xiaomi key and no ``model`` in its config, opens a
session on Xiaomi's hosted model and sends the first prompt there with no credential.
This module holds the session's answer: it refuses that session before its first
prompt (``acp/no_model_provider.py``). A turn that still reaches a model call MiMo Code
cannot make (a picked Xiaomi model with no sign-in gets 401) is answered ``end_turn``
with no content and zero usage, and MiMo Code puts nothing of the error on the wire;
:func:`raise_if_empty_turn` fails that turn instead of showing an empty reply.

Each function here whose first parameter is ``self`` is a ``MimocodeAcpClient`` method:
the class binds it by name, so it reads the session's own state on the instance, and a
patch of the method on the class or on an instance reaches every caller.

Instance fields written: none.

Instance fields read: ``_resolved_model_id``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from kiro_crew.acp._dispatch import parse_prompt_token_usage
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
