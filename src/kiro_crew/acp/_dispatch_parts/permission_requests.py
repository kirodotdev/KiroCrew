"""A ``session/request_permission``, read into ``EVENT_PERMISSION_REQUEST``.

The advertised option kinds and the least-destructive reject, the gate-extension
envelope, pi's MCP title respelling, provable MCP identity and approval, KAS consent,
and :func:`build_permission_event` over the provenance caches.

:mod:`kiro_crew.acp._dispatch` stays the import path and the patch surface; see
:mod:`kiro_crew.acp._dispatch_parts`.
"""

from __future__ import annotations

import json
import logging
import os
import posixpath
import re
import shlex
from collections.abc import Iterable
from typing import Any, NamedTuple, cast

from kiro_crew import session_directive
from kiro_crew.acp._dispatch_parts.surfaced_text import (
    UNSERIALISABLE_SIBLING_VALUE,
    _dumps_degraded,
    _loggable_request_id,
    _redact,
    extract_tool_purpose,
    redact_text,
)
from kiro_crew.acp._dispatch_parts.tool_call_identity import (
    _harness_identifier,
    _permission_tool_id,
    antigravity_call_is_unverifiable,
    antigravity_command_conflict,
    antigravity_gate_params,
    antigravity_unverifiable_params,
    is_shell_kind,
    meta_builtin_server_names,
)
from kiro_crew.acp._dispatch_parts.tool_call_provenance import scoped_tool_cache_key
from kiro_crew.acp.harness_tool_names import (
    CLAUDE_READ_ONLY_BUILTINS,
    GOOSE_READ_ONLY_BUILTINS,
    GOOSE_TOOL_IDS_BY_KIRO_TOOL,
    qualified_harness_tool_id,
)
from kiro_crew.acp.types import (
    EVENT_PERMISSION_REQUEST,
    OPTION_ALLOW_ALWAYS,
    OPTION_ALLOW_ONCE,
    RECORDED_ALWAYS_ONLY,
    AcpEvent,
    JsonRpcMessage,
)
from kiro_crew.acp_backends import (
    ACP_BACKEND_ANTIGRAVITY,
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_DEEPSEEK,
    ACP_BACKEND_GOOSE,
    ACP_BACKEND_PI,
    ACP_BACKEND_STRANDS,
)
from kiro_crew.mcp_gateway.tool_surface import mcp_identity_name, mcp_identity_unreadable
from kiro_crew.platform.guest_paths import GuestPathParams
from kiro_crew.platform.tool_names import KIRO_CLI_NAME_BY_KAS_TOOL
from kiro_crew.session_environment import WORKSPACE_DENY_ALIASES, WORKSPACE_TOOL_KINDS

# Logs under the facade's name, which operators and tests filter on.
logger = logging.getLogger("kiro_crew.acp._dispatch")

#: The workspace tool arguments that name a guest path (``cwd`` is ``run_command``'s).
_WORKSPACE_PATH_ARGUMENTS = ("path", "cwd")


def _anchored_in_workspace(params: dict | None, root: str) -> dict | None:
    """``params`` with each relative workspace path joined to the guest ``root``, as
    the guest tool server resolves it; an absolute one is left as stated."""
    if not params:
        return params
    anchored = dict(params)
    for key in _WORKSPACE_PATH_ARGUMENTS:
        value = anchored.get(key)
        if isinstance(value, str) and not posixpath.isabs(value):
            anchored[key] = posixpath.normpath(posixpath.join(root, value or "."))
    return anchored


def _workspace_call_arguments(
    params: dict | None, server: str, tool: str
) -> tuple[dict | None, bool]:
    """``(arguments the guest receives, readable)`` for a workspace call.

    A Tool Search deferred call's envelope
    (:func:`kiro_crew.session_directive.deferred_call_arguments`) is judged by its
    inner arguments, and only when ``tool_id`` names the very call the trusted
    identity resolved to. Any other input naming a ``tool_id`` is unreadable: no
    workspace tool takes that argument, so it can only be an envelope for some
    other call.
    """
    if not isinstance(params, dict) or "tool_id" not in params:
        return params, True
    inner = session_directive.deferred_call_arguments(params)
    if inner is not None and params["tool_id"] in session_directive.deferred_tool_ids(server, tool):
        return inner, True
    return params, False


def reject_option_id(params: dict) -> str | None:
    """The least-destructive reject optionId a permission request advertises.

    Used when auto-answering a ``session/request_permission`` for a session
    this client never registered (a backend-internal subagent), and by
    :meth:`AcpClient.reject_tool` for a user's explicit deny. Prefer the
    request's own ``reject_once``-kind option; fall back to a ``behavior``
    that names deny, then to a legacy id that names reject. ``None`` means
    the caller must answer with the ``cancelled`` outcome instead — kiro-cli
    maps that to cancelling the TURN, which auto-denies every later tool call
    in it without prompting, so recognition here is deliberately
    broad: any deny-shaped option beats the cancelled fallback. What it must
    never do is pick an ALLOW option, so every branch matches deny-naming
    values exactly rather than by substring.
    """
    raw = params.get("options")
    if not isinstance(raw, list):
        return None
    options = [o for o in raw if isinstance(o, dict)]
    for want_kind in ("reject_once", "reject_always"):
        for opt in options:
            opt_id = opt.get("optionId") or opt.get("id")
            if opt.get("kind") == want_kind and isinstance(opt_id, str) and opt_id:
                return opt_id
    # Adapters that speak `behavior` instead of `kind`: an exact deny/reject
    # behavior is unambiguous whatever the id is called. Same vocabulary as
    # build_permission_event's branch (_DENY_BEHAVIORS) by construction.
    # An option carrying a VALID spec `kind` is classified by that kind alone:
    # a contradictory {kind:"allow_once", behavior:"deny"} must never be
    # selected as a reject — answering with an allow optionId APPROVES the
    # tool, the exact inversion this function exists to prevent.
    for opt in options:
        opt_id = opt.get("optionId") or opt.get("id")
        if opt.get("kind") in _SPEC_OPTION_KINDS:
            continue
        behavior = opt.get("behavior")
        if (
            isinstance(behavior, str)
            and behavior.lower() in _DENY_BEHAVIORS
            and isinstance(opt_id, str)
            and opt_id
        ):
            return opt_id
    # Legacy payloads omit `kind` and `behavior` — match well-known deny ids
    # only (exact, lowercased), so an allow option can never be picked by
    # accident. Derived from _LEGACY_OPTION_KIND so this list and the event
    # builder's classification cannot drift apart. Same kind-wins precedence
    # as the behavior branch above.
    for opt in options:
        opt_id = opt.get("optionId") or opt.get("id")
        if opt.get("kind") in _SPEC_OPTION_KINDS:
            continue
        if isinstance(opt_id, str) and opt_id.lower() in _DENY_OPTION_IDS:
            return opt_id
    return None


def rejects_once(params: dict, option_id: str | None) -> bool:
    """Whether *option_id* is *params*' one-time Deny, the one answer KAS reads a reason on."""
    raw = params.get("options")
    return bool(option_id) and any(
        opt.get("kind") == "reject_once" and (opt.get("optionId") or opt.get("id")) == option_id
        for opt in (raw if isinstance(raw, list) else ())
        if isinstance(opt, dict)
    )


def asks_allow_always(option_id: str | None, event: AcpEvent | None, *, always: bool) -> bool:
    """Whether an approval answering with *option_id* asks for an allow-always.

    An id the frame offered is read by the kind it was offered as, before its
    spelling: a frame may offer its one-call allow under the id ``allow_always``,
    and choosing it is a one-call approval. Either reading of one call wins, so
    the canonical ``allow_once`` never asks for an allow-always, whatever the
    frame offered under that id. No id at all asks for what *always* says.
    """
    if option_id is None:
        return always
    offered = event.offered_allow if event is not None else {}
    if option_id in (offered.get("once"), OPTION_ALLOW_ONCE):
        return False
    return option_id in (offered.get("always"), OPTION_ALLOW_ALWAYS)


def offered_allow_id(resolved_id: str, event: AcpEvent | None, *, always: bool) -> str | None:
    """*resolved_id* when *event*'s frame offered it, else its id naming the same allow.

    The last step before an approval is written. A harness reads an id it never
    offered as a refusal (claude-agent-acp: "Permission option was not offered"),
    so a canonical allow literal that reached here because no allow id was
    recorded for the request is answered with the id the frame offered for that
    kind (``allow-once`` for ``allow_once``). The kinds are the builder's
    (``AcpEvent.offered_allow``): an option's explicit ``kind`` first, a
    well-known id only when it has none. Only the canonical literals are changed.

    The kind asked for is *always*, the caller's decision after any downgrade to
    a one-call answer, never the literal's spelling: an id already resolved by
    its kind may be spelled like the other literal (a one-call option offered
    under the id ``allow_always``), and reading the spelling would turn a
    one-call approval into an allow-always. An allow-always the frame did not
    offer is answered with its one-call allow, and a one-call allow is never
    answered with an allow-always.

    ``None`` when the frame offers no allow of the kind asked for and the
    literal names one of its options of another kind (an ``allow_once`` id
    offered as allow-always), which the caller refuses rather than answer. A
    frame that classified no allow leaves *resolved_id* as it was.
    """
    if event is None or resolved_id not in (OPTION_ALLOW_ONCE, OPTION_ALLOW_ALWAYS):
        return resolved_id
    offered = event.offered_allow
    if always and offered.get("always"):
        return offered["always"]
    if offered.get("once"):
        return offered["once"]
    if offered and resolved_id in {o.get("id") for o in event.options}:
        return None
    return resolved_id


# Legacy kiro permission options omit the spec-mandated `kind` field. Only
# synthesize a kind for these well-known literals — unknown ids stay empty so we
# don't fabricate intent the agent didn't express. Shared by both transports.
_LEGACY_OPTION_KIND: dict[str, str] = {
    OPTION_ALLOW_ONCE: "allow_once",
    "allow": "allow_once",
    OPTION_ALLOW_ALWAYS: "allow_always",
    "reject_once": "reject_once",
    "reject_always": "reject_always",
    # Deny-naming ids without a `kind`: recognising them is what keeps a user
    # denial on the per-tool reject path. Missing them drops reject_tool onto
    # the `cancelled` outcome, which kiro-cli treats as cancelling the TURN —
    # auto-denying every later tool call in it unprompted.
    "reject": "reject_once",
    "deny": "reject_once",
    "deny_once": "reject_once",
    "decline": "reject_once",
    "deny_always": "reject_always",
}

#: The four ACP-spec permission-option kinds. An option carrying one of these
#: is classified by its kind ALONE — later deny-recognition branches
#: (behavior, legacy id) must not override it, or a contradictory
#: {kind:"allow_once", behavior:"deny"} could be answered as a reject with an
#: ALLOW optionId, approving the tool the caller meant to deny.
_SPEC_OPTION_KINDS = frozenset({"allow_once", "allow_always", "reject_once", "reject_always"})

#: `behavior` values that mark an option as a deny, for adapters that speak
#: behavior instead of kind (behavior:"deny" appears as the selection RESULT in
#: claude-agent-acp; recognising it on an advertised option is defensive).
#: Exact-match only — an allow option must never be classified as a reject.
_DENY_BEHAVIORS = frozenset({"deny", "reject"})

#: Deny-naming option ids, DERIVED from the one table above so the auto-answer
#: path (`reject_option_id`) and the event builder (`build_permission_event`)
#: cannot drift on the vocabulary.
_DENY_OPTION_IDS: frozenset[str] = frozenset(
    k for k, v in _LEGACY_OPTION_KIND.items() if v in ("reject_once", "reject_always")
)


#: The marker key Kiro Crew's own gate extension puts in a harness confirm dialog.
#:
#: A harness with no permission gate of its own is gated by an extension Kiro Crew
#: loads into it (``agent_sdk.backends.Routing.VERIFIED_GATE_EXTENSION``). That
#: extension can only raise the harness's generic confirm dialog, which the adapter
#: forwards as a ``session/request_permission`` whose ``toolCall`` describes the
#: DIALOG -- ``kind: "other"``, a ``rawInput`` of ``{method, title, message}`` -- and
#: not the tool call behind it. So the extension writes the tool call into the
#: dialog's message as a JSON envelope under this marker, and the builder below
#: reads it back out. Keyed on the marker, not on a backend id: the envelope is a
#: wire contract between two pieces of Kiro Crew's own code, and any harness whose
#: gate is one of these extensions speaks it.
GATE_ENVELOPE_MARKER = "kiro-crew-gate"


_PI_SHELL_TOOLS = frozenset({"bash", "powershell"})


def gate_envelope(tool_call: dict[str, Any], nonce: str | None) -> dict[str, Any] | None:
    """The tool call a gate-extension confirm dialog is asking about, or ``None``.

    Returns ``{"toolCallId", "title", "kind", "input", "truncated"}`` when
    *tool_call* is the adapter's rendering of Kiro Crew's own dialog: ``rawInput.method``
    is ``confirm``, ``rawInput.message`` parses as a JSON object carrying
    :data:`GATE_ENVELOPE_MARKER`, its ``nonce`` is the one this session issued,
    and its ``tool`` is the dialog's own title. Anything else -- another
    extension's dialog, a native tool-call permission, a message that is not the
    envelope -- is ``None`` and the frame is read exactly as before.

    *nonce* is the per-session value the driver put in the harness child's
    environment for the extension to echo, and ``None`` means this session runs
    no gate extension at all. Both checks exist for the same reason: on every
    harness a permission frame's ``rawInput`` IS the model's tool arguments, so a
    marker alone would let a model on any backend call any tool with
    ``{method: "confirm", message: "<envelope>"}`` and have the gate judge the
    benign call it described while the real one ran. A session without a gate
    extension therefore never consults the envelope, and one with it accepts
    only the envelope its own extension could have written. The title check
    closes the smaller gap on the gated harness itself: another extension relaying
    model text into a dialog controls that text, not the tool the harness names.

    The ``tool`` and ``kind`` fields are authored by the extension from the
    harness's own event, so they carry the same provenance the harness's own
    ``tool_call`` frame would; ``input`` is the tool's arguments, model-influenced
    like every tool input, and is treated as such downstream.
    """
    if not isinstance(nonce, str) or not nonce:
        return None
    raw_input = tool_call.get("rawInput")
    if not isinstance(raw_input, dict) or raw_input.get("method") != "confirm":
        return None
    message = raw_input.get("message")
    if not isinstance(message, str) or GATE_ENVELOPE_MARKER not in message:
        return None
    try:
        body = json.loads(message)
    except ValueError:
        return None
    if not isinstance(body, dict) or body.get(GATE_ENVELOPE_MARKER) != 1:
        return None
    if body.get("nonce") != nonce:
        return None
    tool = body.get("tool")
    if not isinstance(tool, str) or not tool or raw_input.get("title") != tool:
        return None
    kind = body.get("kind")
    tool_call_id = body.get("toolCallId")
    owner = body.get("owner")
    return {
        "toolCallId": tool_call_id if isinstance(tool_call_id, str) and tool_call_id else "",
        "title": tool,
        "kind": kind if isinstance(kind, str) else "other",
        "input": body.get("input"),
        "truncated": body.get("truncated") is True,
        # Read only on the Strands harness (:func:`strands_envelope_identity`);
        # pi's extension writes none.
        "owner": owner if isinstance(owner, str) else "",
        # pi only: the Kiro Crew server and tool its extension registered for this
        # call (``crewMcpOwner``), read for the Connection approval and nothing else.
        "mcp": _envelope_mcp_owner(body.get("mcp")),
    }


def _pi_connection_identity(
    harness_backend: str, envelope: dict[str, Any] | None, handed_off: Iterable[str]
) -> tuple[str, str] | None:
    """A pi envelope's ``mcp`` owner, when it names a server Crew handed this session."""
    owner = envelope.get("mcp") if harness_backend == ACP_BACKEND_PI and envelope else None
    return owner if owner is not None and owner[0] in tuple(handed_off or ()) else None


def _envelope_mcp_owner(value: Any) -> tuple[str, str] | None:
    """``(server, tool)`` from a gate envelope's ``mcp`` field, or ``None``."""
    if not isinstance(value, dict):
        return None
    server, tool = value.get("server"), value.get("tool")
    if isinstance(server, str) and server and isinstance(tool, str) and tool:
        return server, tool
    return None


#: Strands built-in tool -> the ACP kind Crew judges it by. Keyed by the
#: built-in's own name, and read ONLY for a call the gate module proved is that
#: built-in (``owner: "builtin"``: the tool object ``strands_harness`` built for
#: that slot). Every Strands built-in has a row, so a built-in this table does not
#: know is a harness change, refused until it is classified here. ``web_search``
#: and ``web_fetch`` are ``fetch`` (they leave the host), never the ``search`` or
#: ``read`` kinds the read-only tiers take. ``programmatic_tool_caller`` runs
#: model-written code that calls other tools and ``subagent`` starts a child
#: agent: both ``other``, so no read-only tier proves them.
STRANDS_BUILTIN_TOOL_KINDS: dict[str, str] = {
    "shell": "execute",
    "read": "read",
    "write": "edit",
    "edit": "edit",
    "web_fetch": "fetch",
    "web_search": "fetch",
    "programmatic_tool_caller": "other",
    "subagent": "other",
}


class StrandsCallIdentity(NamedTuple):
    """What a Strands gate envelope proves about the call it asks for."""

    kind: str
    is_shell: bool
    #: The MCP server behind the call; "" for a built-in or a project's own tool.
    mcp_server_name: str
    #: The tool's name as Crew's rules bind it: the built-in's own name, the MCP
    #: server's tool, or "" for a project's own tool (its name proves nothing,
    #: so it gains no built-in alias and no read-only proof).
    tool_name: str
    #: ``strands#<builtin>`` / ``strands#@<server>/<tool>``, "" for a custom tool.
    harness_tool_id: str


def strands_envelope_identity(envelope: dict[str, Any]) -> StrandsCallIdentity | None:
    """Classify a Strands call from its envelope's ``owner`` and ``tool``, or ``None``.

    The owner is the gate module's reading of the tool OBJECT Strands resolved
    (``builtin``, ``custom`` or ``mcp:<server>``), never of the name the model
    chose, and it is the only thing the kind comes from. The CLI's own ``tool_call``
    card states a kind guessed from substrings of the name (``read`` in any name
    reads as a read), which Crew never reads for this harness.

    ``None`` -- an owner that is missing, unknown, an MCP owner with no readable
    server, a title that does not name that server's tool, a built-in this build
    has not classified -- means the call cannot be classified, and the caller
    refuses it. Nothing is guessed toward a looser kind.
    """
    owner = envelope.get("owner")
    title = envelope.get("title")
    if not isinstance(owner, str) or not isinstance(title, str) or not title:
        return None
    if owner == "builtin":
        kind = STRANDS_BUILTIN_TOOL_KINDS.get(title)
        if kind is None:
            return None
        return StrandsCallIdentity(
            kind, title == "shell", "", title, f"{ACP_BACKEND_STRANDS}#{title}"
        )
    if owner == "custom":
        return StrandsCallIdentity("other", False, "", "", "")
    if owner.startswith("mcp:"):
        server = mcp_identity_name(owner[len("mcp:") :])
        prefix = f"mcp__{server}__"
        if not server or not title.startswith(prefix):
            return None
        tool = mcp_identity_name(title[len(prefix) :])
        if not tool:
            return None
        return StrandsCallIdentity(
            "other", False, server, tool, f"{ACP_BACKEND_STRANDS}#@{server}/{tool}"
        )
    return None


#: Why a Strands Side Chat call that is not the proven built-in read is refused.
STRANDS_SIDE_READ_ONLY_REFUSAL = (
    "this side chat is read-only, and on Strands only the harness's own file read "
    "of an absolute path runs here"
)


def is_strands_side_read(
    identity: StrandsCallIdentity | None,
    envelope: dict[str, Any] | None,
    gated_params: object,
) -> bool:
    """Whether a Strands Side Chat call is the harness's own file read of an absolute path.

    True only when the gate module proved the call is the ``read`` built-in
    (``owner: "builtin"``: the tool object ``strands_harness`` built), its envelope
    arrived whole, and the path it names is absolute on this host and is the same
    path the deny tiers judge (*gated_params*, what the permission event carries).
    The built-in refuses a relative path and any ``..`` itself; the sensitive-path
    checks resolve a relative path against the gateway's own directory, so one is
    not accepted here either. Every other call -- the shell, a write, a fetch, a
    sub-agent, a project's own tool, an MCP tool -- is False.
    """
    if identity is None or envelope is None or envelope.get("truncated"):
        return False
    if identity.harness_tool_id != f"{ACP_BACKEND_STRANDS}#read" or identity.mcp_server_name:
        return False
    stated = envelope.get("input")
    path = stated.get("path") if isinstance(stated, dict) else None
    if not isinstance(path, str) or not os.path.isabs(path):
        return False
    return isinstance(gated_params, dict) and gated_params.get("path") == path


#: The server-name characters pi keeps in an MCP tool name; any other is ``_``.
_PI_MCP_NAME_UNSAFE = re.compile(r"[^A-Za-z0-9_]")


def pi_mcp_title(tool_name: str, mcp_servers: Iterable[str]) -> str:
    """A pi ``mcp__<server>__<tool>`` name in the server's own spelling.

    pi writes every server character outside ``[A-Za-z0-9_]`` as ``_``, so a Crew
    server ``kirocrew-core`` arrives as ``mcp__kirocrew_core__send_message``. Matched
    against the servers Crew handed the session (longest first, the first of equal
    length winning, as pi registers the first of two names it counts as one), the
    title becomes ``mcp__kirocrew-core__send_message`` -- what every other harness
    states -- so a governance or deny rule written as ``@kirocrew-core`` binds to it.
    A name no handed-off server prefixes is returned as it came.
    """
    if not tool_name.startswith("mcp__"):
        return tool_name
    rest = tool_name[len("mcp__") :]
    best = ""
    for server in mcp_servers:
        if not isinstance(server, str) or not server or len(server) <= len(best):
            continue
        prefix = f"{_PI_MCP_NAME_UNSAFE.sub('_', server)}__"
        if rest.startswith(prefix) and len(rest) > len(prefix):
            best = server
    if not best:
        return tool_name
    return f"mcp__{best}__{rest[len(_PI_MCP_NAME_UNSAFE.sub('_', best)) + 2 :]}"


def identified_mcp_call(event: AcpEvent) -> tuple[str, str] | None:
    """The ``(server, tool)`` a permission event PROVABLY refers to, or None.

    TWO trusted channels, and neither is the permission payload's own fields -- those
    are a different shape (``serverName`` and prose) and could be anything.

    The first is the params cached from the preceding ``tool_call`` frame
    (``raw_params_trusted``), whose ``server``/``tool`` keys are the adapter's own
    resolution of what will run -- codex-acp's ``createMcpRawInput``.

    The second is the ``_meta`` identity the frame carried, cached and inherited the same
    way (``mcp_identity_trusted``). It exists because rawInput is NOT a universal
    channel: goose's ``rawInput`` is the tool's own arguments and it states the identity in
    ``_meta.goose.toolCall`` instead, so a reader that only knew rawInput found no
    identity on a harness that had published one. Same trust class either way -- both are
    harness-resolved and unreachable by the model -- which is why the fallback is a
    second source and not a weaker one.
    """
    if event.raw_params_trusted:
        params = event.raw_tool_params if isinstance(event.raw_tool_params, dict) else {}
        server = params.get("server")
        tool = params.get("tool")
        if isinstance(server, str) and isinstance(tool, str) and server and tool:
            return server, tool
    if event.mcp_identity_trusted and event.mcp_server_name and event.tool_name:
        return event.mcp_server_name, event.tool_name
    return None


#: The audit reasons of the two identity-channel refusals, the same on both drivers.
REFUSAL_UNCLASSIFIED_CALL = "spec_disabled_tool_unclassified_call"
REFUSAL_FOREIGN_SERVER = "spec_disabled_tool_foreign_server"
#: The audit reason of the refusal of a request whose own arguments contradict the
#: cached ones for its ``toolCallId`` (``AcpEvent.tool_call_id_reused``).
REFUSAL_REUSED_CALL_ID = "tool_call_id_reused"


def log_reused_call_id(log: logging.Logger, event: AcpEvent, session_id: object) -> None:
    """Write the log line of that refusal under *log*, the same on both drivers."""
    log.warning(
        "refusing a permission request whose arguments contradict the ones cached for its "
        "toolCallId (req=%s tool_call_id=%s): the id is reused, so which call would run "
        "cannot be told [session=%s]",
        _loggable_request_id(event.request_id),
        _loggable_request_id(event.tool_call_id),
        _loggable_request_id(session_id),
    )


def unclassified_call_refused(event: AcpEvent, *, frame_unclassified: bool) -> bool:
    """Whether a permission request is refused as a call no channel classified.

    *frame_unclassified* is the driver's own evidence that this session saw the
    call's ``tool_call`` frame and it carried neither an ACP ``kind`` nor a harness
    identity. A call still identified by a trusted channel (:func:`identified_mcp_call`)
    is left to the MCP checks. The one decision both drivers make.
    """
    return frame_unclassified and identified_mcp_call(event) is None


def foreign_server_refused(event: AcpEvent, placed: frozenset[str] | set[str]) -> bool:
    """Whether a trusted identity names a server this session never placed.

    *placed* is the server names the session's own ``mcpServers`` array carried. The
    harness's own builtin extensions (:func:`meta_builtin_server_names`) are not
    foreign. Only a TRUSTED identity is judged; the permission payload's prose is
    never read. The one decision both drivers make.
    """
    if not (event.mcp_identity_trusted and event.mcp_server_name):
        return False
    return event.mcp_server_name not in set(placed) | meta_builtin_server_names()


def is_mcp_tool_approval(msg: JsonRpcMessage, event: AcpEvent | None = None) -> bool:
    """Whether a ``session/request_permission`` is an MCP tool-call approval.

    Two signals, because no single one is present on every harness.

    codex-acp marks the REQUEST with ``_meta.is_mcp_tool_approval``
    (``buildMcpPermissionRequest``), for the correlated and the standalone shape alike,
    and sets it on neither a shell nor an edit approval.

    A harness that sets no such marker can still have SAID what the call is: a trusted
    ``_meta`` identity naming a server means the harness resolved this call to an MCP
    server, which is the same claim. Read off *event* so it comes from the cached
    ``tool_call`` frame rather than the permission payload. Without this, a harness that
    publishes its identity but not codex's marker slipped past the
    unidentified-approval refusal entirely -- and on an auto-approve path with a deny set
    that meant a switched-off tool ran.

    A built-in or shell call answers False on both signals: goose leaves
    ``extensionName`` unset for its own tools, so no server is named and nothing here
    fires.
    """
    params = msg.params if isinstance(msg.params, dict) else {}
    meta = params.get("_meta")
    if isinstance(meta, dict) and meta.get("is_mcp_tool_approval") is True:
        return True
    return bool(event is not None and event.mcp_identity_trusted and event.mcp_server_name)


#: KAS toolId of a tool whose permission request is a consent question about a
#: call that runs no host command -> (the ``_meta.kiro.consent.capability`` KAS
#: stamps on that request, the Crew tool name the same tool goes by). A sub-agent
#: spawn is the case that needs it: its ``tool_call`` frame is taken for the
#: sub-agent roster and never reaches the shared parser, and its toolCallId is
#: synthetic (``invoke_subagent_<id>``), so every toolCallId-keyed cache misses.
#: The child's own tool calls raise their own permission requests, so this
#: classification waives nothing about them.
_KAS_NON_COMMAND_TOOLS: dict[str, tuple[str, str]] = {
    "invoke_sub_agent": ("subagent", "use_subagent"),
}


#: The server name KAS's remote tool wrapper stamps on ``mcpTool.identity`` for
#: the built-ins it serves remotely, and the prefix it puts on their tool ids.
#: KAS serves ``web_search`` this way: the tool_call frame names no server (a
#: built-in), while the permission request carries
#: ``{serverName: "remote", toolName: "web_search"}`` with toolId
#: ``remote_web_search``.
_KAS_REMOTE_WRAPPER_SERVER = "remote"
_KAS_REMOTE_WRAPPER_ID_PREFIX = "remote_"


def _is_kas_remote_builtin(
    id_server: str, id_tool: str, tool_id: object, cached_server: str
) -> bool:
    """Whether a permission frame's identity is KAS's remote wrapper naming a built-in.

    Only the exact shape KAS emits for a built-in it serves remotely: the
    preceding tool_call named no server, the identity server is the wrapper's,
    the toolId is the wrapper prefix plus the identity's tool name, and that
    toolId is a built-in Crew already maps to a kiro-cli name
    (:data:`KIRO_CLI_NAME_BY_KAS_TOOL`). Such a frame is not two frames
    disagreeing about which MCP server served the call: no MCP server did, and
    the call is judged as the built-in its toolId names. The wrapper server is
    never adopted, so no server-keyed grant can fire for it.
    """
    return (
        not cached_server
        and id_server == _KAS_REMOTE_WRAPPER_SERVER
        and bool(id_tool)
        and isinstance(tool_id, str)
        and tool_id == f"{_KAS_REMOTE_WRAPPER_ID_PREFIX}{id_tool}"
        and tool_id in KIRO_CLI_NAME_BY_KAS_TOOL
    )


def kas_consent_tool(params: object) -> tuple[str, str]:
    """The Crew tool and target a KAS permission request's own ``_meta.kiro`` names.

    Returns ``(crew_tool_name, target)``, or ``("", "")``. ``_meta`` is written by
    the KAS engine, not the model -- the same channel Crew already trusts for MCP
    identity on ``tool_call`` frames. A non-empty answer means "not a shell call,
    this is the tool, and this is the agent it starts", and is given only when
    every field agrees: the toolId is on :data:`_KAS_NON_COMMAND_TOOLS`, the
    consent capability is the one KAS assigns that toolId, ``consent.resource``
    names the target, and no ``command`` rides along (KAS sets that field only for
    a shell call). Anything else -- an unknown toolId, a missing or different
    capability, a ``shell`` capability, no target, a command -- returns
    ``("", "")`` and leaves the request unclassified: ``kirocrew chat`` refuses it,
    and a sub-agent ``toolId`` still meets ``capabilities.spawn`` at the gate
    (``hooks.names_subagent_tool``), where an ``agents`` scope that refuses some
    agent refuses it too, since the gate reads no target from it.

    The name returned is Crew's (``use_subagent``), not KAS's, because it is the
    name a deny rule or a ``tools`` ceiling is written against. The target is what
    ``capabilities.spawn``'s ``agents`` scope is judged on, so a spawn with no
    stated target is not classified here; the gate judges it as naming no agent.
    """
    if not isinstance(params, dict):
        return "", ""
    meta = params.get("_meta")
    kiro = meta.get("kiro") if isinstance(meta, dict) else None
    if not isinstance(kiro, dict) or "command" in kiro:
        return "", ""
    tool_id = kiro.get("toolId")
    known = _KAS_NON_COMMAND_TOOLS.get(tool_id) if isinstance(tool_id, str) else None
    if known is None:
        return "", ""
    capability, crew_name = known
    consent = kiro.get("consent")
    if not isinstance(consent, dict) or consent.get("capability") != capability:
        return "", ""
    target = consent.get("resource")
    if not isinstance(target, str) or not target.strip():
        return "", ""
    return crew_name, target.strip()


#: The ``_meta.kiro.consent.scope`` values KAS gives a rule the organisation set
#: (its ``alwaysAllowUnavailableReason`` reads them as ``managed_rule``).
_KAS_MANAGED_SCOPES = frozenset({"organization", "administration"})


def kas_managed_ask(params: object) -> bool:
    """Whether a KAS permission request's ``_meta.kiro.consent`` names an organisation's ``ask``.

    KAS stamps ``matchedRule`` (with its ``effect``) and ``scope`` on the consent block
    only for an explicit ``ask`` rule (``buildConsentRequest``). True only when the
    rule's effect is ``ask`` and its scope is one the organisation sets; any other or
    missing shape is False, and the policy fetch's record still applies
    (``web_ask_rule``).
    """
    if not isinstance(params, dict):
        return False
    meta = params.get("_meta")
    kiro = meta.get("kiro") if isinstance(meta, dict) else None
    consent = kiro.get("consent") if isinstance(kiro, dict) else None
    if not isinstance(consent, dict):
        return False
    rule = consent.get("matchedRule")
    return (
        isinstance(rule, dict)
        and rule.get("effect") == "ask"
        and isinstance(consent.get("scope"), str)
        and consent["scope"] in _KAS_MANAGED_SCOPES
    )


#: The ``mcpServer.source`` claude-agent-acp stamps on a server the client handed it
#: on the ``session/new`` array. A user, project or plugin server of the harness's own
#: config carries another source, so a name Crew placed cannot be claimed by one.
CLAUDE_CREW_PLACED_MCP_SOURCE = "dynamic"


def claude_mcp_identity(
    tool_call: object, stated_tool_name: str, placed_servers: Iterable[str]
) -> tuple[str, str]:
    """The ``(server, tool)`` claude-agent-acp names for an MCP call Crew placed.

    claude-agent-acp writes ``_meta.claudeCode`` on the permission request's
    ``toolCall``: ``toolName`` (``mcp__<server>__<tool>``) and ``mcpServer``
    ``{name, source}``. Both are the adapter's, not the model's, the trust class of
    ``_meta.kiro``. A pair is returned only when every check holds, and ``("", "")``
    otherwise, so the call keeps the empty identity it had before:

    * ``source`` is :data:`CLAUDE_CREW_PLACED_MCP_SOURCE`, so the server came off the
      array Crew built and not the user's ``~/.claude`` config;
    * the server is one of *placed_servers*, the names Crew put on that array;
    * ``toolName`` is exactly ``mcp__<server>__<tool>`` for that server, and equals
      *stated_tool_name*, the name the preceding ``tool_call`` frame stamped;
    * both halves pass :func:`mcp_identity_name`, the bound Crew's MCP surface admits.

    The title is never read: it is the model-influenced half of the frame.
    """
    meta = tool_call.get("_meta") if isinstance(tool_call, dict) else None
    claude = meta.get("claudeCode") if isinstance(meta, dict) else None
    if not isinstance(claude, dict):
        return "", ""
    server_block = claude.get("mcpServer")
    if not isinstance(server_block, dict):
        return "", ""
    if server_block.get("source") != CLAUDE_CREW_PLACED_MCP_SOURCE:
        return "", ""
    server = mcp_identity_name(server_block.get("name"))
    if not server or server not in set(placed_servers):
        return "", ""
    tool_name = claude.get("toolName")
    prefix = f"mcp__{server}__"
    if (
        not isinstance(tool_name, str)
        or tool_name != stated_tool_name
        or not tool_name.startswith(prefix)
    ):
        return "", ""
    tool = mcp_identity_name(tool_name[len(prefix) :])
    if not tool:
        return "", ""
    return server, tool


def bridged_title_identity(
    backend: str, stated_tool_name: str, placed_servers: Iterable[str], bridged: Iterable[str]
) -> tuple[str, str]:
    """The ``(server, tool)`` a dsh MCP call names, for a bridged server only.

    dsh has no identity channel: it states the tool under the public name it
    registered and dispatches by, on the ``tool_call`` frame for that call id. The name is split at a server prefix
    only when exactly one placed server's prefix fits, and only a Crew-owned
    Connection's server is named. A wrong split cannot widen anything: the gateway
    proxy forwards a call only when its own bridge, tool and arguments match.
    """
    if not (backend == ACP_BACKEND_DEEPSEEK and stated_tool_name):
        return "", ""

    def prefix_of(server: str) -> str:
        # ``publicToolName``'s clean case; a rewritten name carries a hash and fits none.
        return f"mcp__{server}__"

    fits = [
        s
        for s in set(placed_servers) | set(bridged)
        if s
        and stated_tool_name.startswith(prefix_of(s))
        and len(stated_tool_name) > len(prefix_of(s))
    ]
    if len(fits) != 1 or fits[0] not in set(bridged):
        return "", ""
    tool = mcp_identity_name(stated_tool_name[len(prefix_of(fits[0])) :])
    return (fits[0], tool) if tool else ("", "")


def _args_name_another_call(own: object, cached: object) -> bool:
    """Whether a request's own arguments contradict the ones the cache holds.

    Equal arguments are one call, and so are two dicts that agree on every key they
    share: a harness streams its arguments in pieces, and some (copilot, mimocode)
    seed the cache with a rewritten form of them (``path`` for ``fileName``), so a
    key the other side lacks is no evidence of another call. Nor is a ``command``
    that is the cached one as a single shell-quoted word: codex-acp strips the
    ``bash -lc`` off the approval's command but leaves a script that needed mixed
    quoting quoted, and that word is the very script ``bash -lc`` runs. On Windows
    it leaves the PowerShell that runs the script on the approval's command, and a
    frame it read as several actions caches the ``zsh -c`` line (:func:`_is_cached_command`).
    shortcut: a reused id whose arguments share no key with the cached ones is not
    caught here, nor is a non-string value (a seeded path list); closing those needs
    a gateway-minted call id.
    """
    if own == cached:
        return False
    if not (isinstance(own, dict) and isinstance(cached, dict)):
        return True
    return any(
        isinstance(v, str)
        and isinstance(cached.get(k), str)
        and cached[k] != v
        and not (k == "command" and _is_cached_command(v, cached[k]))
        for k, v in own.items()
    )


#: The flags codex puts between the PowerShell it starts and ``-Command``.
_POWERSHELL_WRAPPER_FLAGS = frozenset({"-nologo", "-noprofile"})
#: The shells and flags codex runs a POSIX script as (``shell.rs`` ``derive_exec_args``).
_POSIX_SHELLS = frozenset({"sh", "bash", "zsh"})
_POSIX_SCRIPT_FLAGS = frozenset({"-c", "-lc"})


def _posix_wrapped_script(command: str) -> str | None:
    """The script of a whole ``zsh -c "<script>"`` line (shell, flag, script), else ``None``."""
    words = _shell_words(command)
    if not words or len(words) != 3 or words[1] not in _POSIX_SCRIPT_FLAGS:
        return None
    shell, name = words[0], words[0].rsplit("/", 1)[-1]
    return words[2] if name in _POSIX_SHELLS and (shell == name or shell[0] == "/") else None


#: The shells an exec frame's line may name for its script to be judged alone: by
#: name (codex resolves it on its own ``PATH``) or at a system path. ``exec_command``
#: takes a ``shell`` argument from the model, so any other path is a program the
#: model chose, and the line stays as sent. zsh is not one: the read-only classifier
#: reads bash, and zsh runs code from words bash reads as plain (``=(...)``, a
#: glob's ``e[...]`` qualifier).
_UNWRAPPED_SHELL_NAMES = ("sh", "bash")
#: The system folders such a shell may be named at, from the root. These are names
#: an adapter states on the wire, never paths this process opens.
_UNWRAPPED_SHELL_DIRS = frozenset({"bin", "usr/bin", "usr/local/bin", "opt/homebrew/bin"})


def _is_unwrapped_shell(shell: str) -> bool:
    """Whether *shell* is a ``sh`` or ``bash`` by name or in a system folder."""
    if shell in _UNWRAPPED_SHELL_NAMES:
        return True
    folder, _, name = shell.rpartition("/")
    return (
        name in _UNWRAPPED_SHELL_NAMES and folder[:1] == "/" and folder[1:] in _UNWRAPPED_SHELL_DIRS
    )


def _unwrapped_script(command: str) -> str | None:
    """The script of *command* when it is exactly one shell wrapper, quoted plainly, else ``None``.

    The wrapper's words must be the whole line, one space apart, the shell one of
    :func:`_is_unwrapped_shell`, and the script's word must be written either as one
    single-quoted string with no quote inside (POSIX single quotes take nothing
    literally but the closing quote) or as ``shlex.quote`` writes it. Any other
    spelling (double quotes, escapes, extra arguments, trailing text, a second
    wrapper level read as one) is ``None``, so the line is judged as it stands. A
    line too long for the command checks to scan is not split here, on the shared
    reader, either: it stays as sent and is refused where those checks run.
    """
    from kiro_crew.security.paths import MAX_SCANNABLE_COMMAND_CHARS

    if len(command) > MAX_SCANNABLE_COMMAND_CHARS:
        return None
    parts = command.split(" ", 2)
    if len(parts) != 3 or not _is_unwrapped_shell(parts[0]):
        return None
    shell, flag = parts[0], parts[1]
    script = _posix_wrapped_script(command)
    if script is None or not script.strip():
        return None
    plain = f"'{script}'" if "'" not in script else None
    for spelled in (plain, shlex.quote(script)):
        if spelled is not None and command == f"{shell} {flag} {spelled}":
            return script
    return None


#: The first codex-acp release measured stating the whole shell line on an exec
#: frame. Before it the command is the model's own request, so a ``bash -lc`` there
#: is a shell the model asked for and is not unwrapped.
CODEX_SHELL_LINE_MIN_VERSION = (2, 16, 1)


def codex_states_shell_line(agent_version: object) -> bool:
    """Whether a codex-acp reporting *agent_version* states the whole shell line.

    Only a plain release (``major.minor.patch``, nothing after it) at or above
    :data:`CODEX_SHELL_LINE_MIN_VERSION` counts: a prerelease, a suffix or an
    unread version keeps every line as the adapter sent it.
    """
    if not isinstance(agent_version, str):
        return False
    match = re.fullmatch(r"(\d{1,9})\.(\d{1,9})\.(\d{1,9})", agent_version)
    if match is None:
        return False
    return tuple(int(g) for g in match.groups()) >= CODEX_SHELL_LINE_MIN_VERSION


def unwrap_codex_shell_line(data: dict[str, Any]) -> None:
    """Put back the script on a codex exec frame whose command is the whole shell line.

    codex-acp 2.16.1 states an ``exec_command``'s ``rawInput.command``, and the
    ``tool_call``'s first ``title``, as the line codex runs
    (``/usr/bin/bash -lc '<script>'``) where 2.15.0 stated the script. Every
    approval rule reads that command, and the wrapped line matches no read-only
    command, glob, Always-allow pattern or Trust allow. In place,
    on a ``session/update`` tool call and on a ``session/request_permission``'s
    ``toolCall``: the command becomes the script (:func:`_unwrapped_script`), and a
    title that was the same line becomes the script too. The script is then judged
    whole, as a bare command is. Any frame or line that is not exactly that shape
    is left as it arrived.
    """
    params = data.get("params")
    if not isinstance(params, dict):
        return
    method = data.get("method")
    if method == "session/update":
        call = params.get("update")
        if not isinstance(call, dict) or call.get("sessionUpdate") not in (
            "tool_call",
            "tool_call_update",
        ):
            return
    elif method == "session/request_permission":
        call = params.get("toolCall")
    else:
        return
    if not isinstance(call, dict) or call.get("kind", "execute") != "execute":
        return
    raw_input = call.get("rawInput")
    if not isinstance(raw_input, dict):
        return
    command = raw_input.get("command")
    if not isinstance(command, str):
        return
    script = _unwrapped_script(command)
    if script is None:
        return
    call["rawInput"] = {**raw_input, "command": script}
    if call.get("title") == command:
        call["title"] = script


def _is_cached_command(own: str, cached: str) -> bool:
    """Whether an approval's ``command`` is the *cached* script in the shell that runs it.

    Three spellings, all the harness's own: the script as one shell-quoted word; on
    Windows the PowerShell codex starts for it, ``"<...>\\powershell.exe"
    -Command "<script>"`` (measured on codex-acp 2.12.1, which strips ``bash -lc``
    but not this); and, cached, the ``zsh -c "<script>"`` line codex ran, kept by a
    tool_call frame codex-acp read as several actions while the approval's copy is
    stripped of the shell (``CommandReporter.ts``, ``CommandUtils.ts``). Both sides are
    split by :func:`_shell_words`, which reads every line shlex 1.3.0 writes exactly, the
    adjacent-chunk form included. The last word, or that script, must be the cached
    script itself, so a reused id that names another script is still refused.
    """
    script = _posix_wrapped_script(cached)
    if script is not None and (own == script or _shell_words(own) == [script]):
        return True
    return _approved_script(own) == cached


def _approved_script(own: str) -> str | None:
    """The script in an approval's ``command`` that is it as one shell-quoted word, or the
    PowerShell that runs it (the first two spellings of :func:`_is_cached_command`)."""
    words = _shell_words(own)
    if not words:
        return None
    if len(words) == 1:
        return words[0]
    shell = words[0].replace("\\", "/").rsplit("/", 1)[-1].lower()
    runs = (
        shell.removesuffix(".exe") in ("powershell", "pwsh")
        and words[-2].lower() == "-command"
        and all(flag.lower() in _POWERSHELL_WRAPPER_FLAGS for flag in words[1:-2])
    )
    return words[-1] if runs else None


def _shell_words(line: str) -> list[str] | None:
    """*line* split into shell words, or ``None`` when its quoting does not close."""
    try:
        return shlex.split(line)
    except ValueError:
        return None


def build_permission_event(
    msg: JsonRpcMessage,
    *,
    tool_input_cache: dict[str, str] | None = None,
    tool_input_redacted_cache: dict[str, bool] | None = None,
    shell_cache: dict[str, bool] | None = None,
    raw_params_cache: dict[str, dict] | None = None,
    mcp_server_name_cache: dict[str, str] | None = None,
    tool_name_cache: dict[str, str] | None = None,
    cache_scope: str = "",
    diff_path_cache: dict[str, str] | None = None,
    tool_kind_cache: dict[str, str] | None = None,
    identity_unreadable_cache: dict[str, bool] | None = None,
    gate_envelope_nonce: str | None = None,
    kas_consent_meta: bool = False,
    harness_tool_name_cache: dict[str, str] | None = None,
    harness_backend: str = "",
    harness_mcp_servers: tuple[str, ...] = (),
    bridged_mcp_servers: tuple[str, ...] = (),
    side_read_only: bool = False,
    deepseek_read_only_issue: str = "the harness composition was not read back",
    remote_workspace_server: str = "",
    remote_workspace_root: str = "",
) -> tuple[AcpEvent | None, dict[str, str] | None]:
    """Build an ``EVENT_PERMISSION_REQUEST`` from a ``session/request_permission``.

    ``gate_envelope_nonce`` is set only by a caller whose session runs Kiro Crew's
    gate extension (``Routing.VERIFIED_GATE_EXTENSION``); see :func:`gate_envelope`
    for what it unlocks and why the default consults nothing.

    ``kas_consent_meta`` is set only by a caller whose session runs on KAS. It lets a
    shell-cache MISS be resolved to "not a shell call" from the request's own
    ``_meta.kiro`` block (see :func:`kas_consent_tool`), and to carry that tool's
    Crew name as ``tool_name`` so deny and governance rules bind to it; it never sets
    ``is_shell`` True and never overrides a cache hit. Every other backend leaves it
    False, so its payloads are read exactly as before.

    ``harness_tool_name_cache`` (caller-owned ``toolCallId -> harness_tool_name``)
    and ``harness_backend`` give a backend that states no ``_meta.kiro.toolId`` a
    ``harness_tool_id`` anyway: the tool name its preceding ``tool_call`` frame
    stated, qualified by the backend (``goose#shell``). Only a backend with a name
    table (:mod:`kiro_crew.acp.harness_tool_names`) gets one. On a claude or goose
    Side Chat session (``side_read_only``) the same cache also gives
    ``harness_builtin_tool``: the kiro-cli read built-in the call stands
    for (:data:`~kiro_crew.acp.harness_tool_names.CLAUDE_READ_ONLY_BUILTINS`,
    :data:`~kiro_crew.acp.harness_tool_names.GOOSE_READ_ONLY_BUILTINS`). Every
    other session's event is built exactly as before.
    ``harness_mcp_servers`` are the server names
    Crew placed on the session, so an opencode MCP tool's fused name is split and a
    claude MCP call names its server (:func:`claude_mcp_identity`).
    ``bridged_mcp_servers`` are the placed servers that are Crew-owned Connections;
    a dsh call names one only through :func:`bridged_title_identity`.

    Single source of truth shared by ``AcpClient`` and ``AcpSessionHandle`` so
    the two transports cannot drift on the kiro/claude permission payload shape:
    kiro nests the tool info under ``params["toolCall"]`` (not a flat
    ``params["title"]``), so reading the flat field leaves ``title`` /
    ``is_shell`` empty and trips the host trust-mode gate.

    Returns ``(event, recorded_options)`` where ``recorded_options`` is the
    ``{"once","always","reject"}`` optionId map the caller stores on the request
    id so ``approve_tool`` / ``reject_tool`` can echo the exact ids the agent
    advertised (``None`` when no allow/reject option was advertised).

    ``tool_input_cache`` (caller-owned ``toolCallId -> redacted input``) is
    consulted to recover the full tool input the preceding ``tool_call``
    notification carried; ``shell_cache`` (caller-owned ``toolCallId -> is_shell``)
    is the ONLY trusted source for the shell signal (deny-by-default — the
    permission payload's own ``kind`` is agent-influenced and must not waive the
    tool-name length cap).
    """
    if not isinstance(msg.id, (str, int, float)) or isinstance(msg.id, bool):
        logger.debug(
            "Ignoring permission request with unsupported id type: %s",
            type(msg.id).__name__,
        )
        return None, None
    # A float id is kept exactly as the frame sent it, so the answer echoes it.
    request_id = cast("str | int", msg.id)
    from kiro_crew.acp.kas_approve_for_me import auto_approval_by, flagged_reason

    params = msg.params or {}
    tool_call = params.get("toolCall", {})
    tool_call = tool_call if isinstance(tool_call, dict) else {}
    # A gate-extension dialog describes the DIALOG; the tool call it asks about is
    # in its envelope. Substitute that description for the frame's own so the rest
    # of this builder reads the real tool name, kind, id and arguments. The
    # envelope's id is the harness's own toolCallId for the call, so the caches
    # below are consulted under the same key the preceding ``tool_call`` frame wrote.
    envelope = gate_envelope(tool_call, gate_envelope_nonce)
    # On Strands every tool call asks through Kiro Crew's gate module, so every
    # permission frame of that harness must be its envelope, and the call is
    # classified from the envelope's owner and tool alone. A frame that is not the
    # envelope (no session nonce, another hook's interrupt, a malformed body) or
    # whose owner cannot be read is refused below as an unreadable identity.
    strands_identity: StrandsCallIdentity | None = None
    if harness_backend == ACP_BACKEND_STRANDS and envelope is not None:
        strands_identity = strands_envelope_identity(envelope)
    if envelope is not None:
        # pi spells a Crew server's tools in its own alphabet; the title is put back
        # in the server's spelling so title-derived rules (governance, deny) bind.
        if harness_backend == ACP_BACKEND_PI:
            envelope["title"] = pi_mcp_title(envelope["title"], harness_mcp_servers)
        tool_call = {
            "toolCallId": envelope["toolCallId"] or tool_call.get("toolCallId", ""),
            "title": envelope["title"],
            "kind": strands_identity.kind if strands_identity is not None else envelope["kind"],
            "input": envelope["input"],
        }
    raw_title = tool_call.get("title", "unknown")
    title = _redact(raw_title if isinstance(raw_title, str) else "")
    # The ACP toolCall carries a `kind` ("execute" for Bash, "read"/"edit"/…).
    # The gate keys two tiers on it (the read-only proof as an ALLOW-list, the
    # write-plane routing for edit/delete); the is_shell length-cap exemption
    # resolves from shell_cache below, never this field. Filled from the
    # tool_call cache below when this frame omits it (KAS). A non-string value
    # is read as absent: the field is an unvalidated frame value from the
    # harness subprocess, and a list or number reaching the kind-keyed set
    # membership downstream would raise rather than classify.
    _frame_kind = tool_call.get("kind", "")
    tool_kind = _frame_kind if isinstance(_frame_kind, str) else ""

    # ACP spec uses optionId/name + kind ("allow_once"|"allow_always"|
    # "reject_once"|"reject_always"); kiro-cli uses id/label with id
    # values "allow_once"/"allow_always". Accept both shapes and remember the
    # actual optionIds keyed by kind so approve/reject can echo the exact id.
    options: list[dict[str, str]] = []
    engine_options: list[dict[str, str | None]] = []
    kind_to_id: dict[str, str] = {}
    raw_options = params.get("options", [])
    for o in raw_options if isinstance(raw_options, list) else []:
        if not isinstance(o, dict):
            continue
        opt_id = o.get("optionId") or o.get("id") or ""
        opt_label = o.get("name") or o.get("label") or ""
        opt_kind = o.get("kind") or ""
        # A truthy non-string id would crash opt_id.lower() below (and
        # non-string label/kind would leak into the typed options list).
        if not isinstance(opt_id, str) or not opt_id:
            continue
        if not isinstance(opt_label, str):
            opt_label = ""
        if not isinstance(opt_kind, str):
            opt_kind = ""
        options.append({"id": opt_id, "label": opt_label})
        offered: dict[str, str | None] = {
            "id": opt_id,
            "kind": opt_kind or None,
            "label": opt_label or None,
        }
        engine_options.append(offered)
        if not opt_kind:
            opt_kind = _LEGACY_OPTION_KIND.get(opt_id.lower(), "")
        if not opt_kind:
            # Adapters that speak `behavior` instead of `kind`: an exact deny
            # behavior classifies the option as a per-tool reject whatever the
            # id is called, keeping a user denial off the turn-cancelling
            # `cancelled` fallback.
            behavior = o.get("behavior")
            if isinstance(behavior, str) and behavior.lower() in _DENY_BEHAVIORS:
                opt_kind = "reject_once"
        if opt_kind:
            kind_to_id.setdefault(opt_kind, opt_id)
            if offered["kind"] is None:
                offered["read_as"] = opt_kind
    if not options:
        options = [
            {"id": OPTION_ALLOW_ONCE, "label": "Allow once"},
            {"id": OPTION_ALLOW_ALWAYS, "label": "Allow always"},
        ]
        kind_to_id = {"allow_once": OPTION_ALLOW_ONCE, "allow_always": OPTION_ALLOW_ALWAYS}

    # Record optionIds the agent advertised so approve_tool / reject_tool can
    # echo the exact ids. Record when EITHER an allow option (for approve) OR a
    # reject option (for a clean reject) was advertised. claude-agent-acp offers
    # a {kind:"reject_once", optionId:"reject"} whose selection yields
    # behavior:"deny" — far better than a "cancelled" outcome, which the adapter
    # turns into a cryptic "Tool use aborted". A payload advertising no
    # deny-shaped option at all leaves reject_tool on the "cancelled" fallback,
    # which kiro-cli maps to cancelling the TURN — auto-denying every later
    # tool call in it; that is why recognition above is deliberately
    # broad and why both fallback sites log a warning.
    any_allow = kind_to_id.get("allow_once") or kind_to_id.get("allow_always")
    any_reject = kind_to_id.get("reject_once") or kind_to_id.get("reject_always")
    recorded: dict[str, str] | None = None
    if request_id != "" and (any_allow is not None or any_reject is not None):
        recorded = {}
        if any_allow is not None:
            recorded["once"] = kind_to_id.get("allow_once") or any_allow
            recorded["always"] = kind_to_id.get("allow_always") or any_allow
            if "allow_once" not in kind_to_id:
                recorded[RECORDED_ALWAYS_ONLY] = "1"
        if any_reject is not None:
            recorded["reject"] = any_reject

    # Resolve full tool input — the preceding tool_call notification carries the
    # complete params cached by toolCallId; the permission message only has a
    # truncated human-readable title.
    raw_tool_call_id = tool_call.get("toolCallId", "")
    tool_call_id = raw_tool_call_id if isinstance(raw_tool_call_id, str) else ""
    # ORIGIN-BOUND cache key. toolCallIds are backend/LLM-authored: without
    # scoping, a child session could replay a consumed parent toolCallId and
    # inherit the parent's trusted provenance (params/shell/MCP identity) for
    # a DIFFERENT operation. Scoping by the emitting frame's sessionId means
    # provenance is only readable by the origin that wrote it, while
    # same-origin repeat frames (re-ask after reject_once, mode-change
    # re-prompt) still find their entry.
    _ck = scoped_tool_cache_key(cache_scope, tool_call_id)
    # The id is the model's, so a cached entry is evidence about the call that wrote
    # it, not about this request. A request that states its OWN arguments and they
    # are not the cached ones names a different call under a reused id, and neither
    # side can be shown to be the call the harness will run. The event is marked
    # ``tool_call_id_reused`` and every answering site refuses it before a card or a
    # rule sees it; it is built from its own arguments with every cache a miss, so no
    # trust from the earlier call reaches even the refusal's record. Not for a gate
    # envelope, whose arguments are the harness's own.
    _tool_call_id_reused = False
    if envelope is None and tool_call_id and raw_params_cache is not None:
        _own_args = next(
            (v for v in (tool_call.get(k) for k in ("rawInput", "input", "params")) if v),
            None,
        )
        _cached_args = raw_params_cache.get(_ck)
        if (
            _own_args is not None
            and _cached_args is not None
            and _args_name_another_call(_own_args, _cached_args)
        ):
            _tool_call_id_reused = True
            tool_call = {**tool_call, "input": _own_args}
            raw_params_cache = shell_cache = tool_input_cache = tool_input_redacted_cache = None
            mcp_server_name_cache = tool_name_cache = diff_path_cache = tool_kind_cache = None
            identity_unreadable_cache = harness_tool_name_cache = None
    # A permission frame that names no ``kind`` takes the one its preceding
    # ``tool_call`` frame carried, under the same origin-scoped id. KAS sends
    # ``toolCall: {toolCallId, status, title}`` here and puts ``kind`` on the
    # tool_call only, so every KAS call otherwise reached the gate's kind-keyed
    # tiers as ``""`` -- and the write-plane routing that makes a KAS
    # ``delete_file`` of a write-protected config refusable never fired on the
    # one harness that has ``delete_file``. The cache holds ONLY write-plane
    # kinds (``edit``/``delete``; the writer in ``_build_tool_call_event``
    # retains nothing else), so this carries exactly that routing and never a
    # ``search`` -- which KAS stamps on ``grep_search``/``file_search``/
    # ``list_directory`` and which would veto the host read-only proof -- nor a
    # ``read`` that would widen the interactive allow-list on a field the
    # frame never stated. Fallback ONLY: a kind the frame does state is never
    # overridden. The cache is passed by ``AcpSessionHandle`` on the KAS
    # backend ONLY (``ACP_BACKENDS_PERMISSION_KIND_FROM_TOOL_CALL``); ``None``
    # here means "not this harness", and the kiro-cli path is unchanged.
    if not tool_kind and tool_call_id and tool_kind_cache is not None:
        tool_kind = tool_kind_cache.get(_ck, "") or ""
    tool_input = ""
    tool_input_redacted = False
    if tool_call_id and tool_input_cache is not None and _ck in tool_input_cache:
        # Retain the rendered input for same-call permission re-prompts.  A
        # non-shell rawInput may legally be a string/list rather than a dict;
        # consuming this cache made the repeat look argument-free and promoted
        # it to durable mcp__server__tool trust.  Per-turn clear() remains the
        # lifecycle boundary, matching the provenance caches below.
        tool_input = tool_input_cache.get(_ck, "")
        # A cache written by an older/minimal caller may not have the matching
        # provenance map (or may be missing just this key).  The rendered input
        # is still safe to show, but its completeness is unknown: fail closed
        # for durable trust rather than treating unknown provenance as proof
        # that no bytes were redacted.  Ordinary allow-once remains available.
        tool_input_redacted = (
            tool_input_redacted_cache.get(_ck, True)
            if tool_input_redacted_cache is not None
            else True
        )
    if not tool_input:
        raw_input = tool_call.get("input") or tool_call.get("params")
        if raw_input:
            tool_input = (
                _dumps_degraded(raw_input, indent=2)
                if isinstance(raw_input, (dict, list))
                else str(raw_input)
            )
            # SECURITY: the primary path (tool_input_cache) is already redacted
            # by the tool_call parser; on a cache miss this fallback reads raw
            # LLM-influenced input that surfaces on the dashboard permission UI,
            # so scrub exfil URLs + credentials before it leaves this function.
            safe_tool_input = redact_text(tool_input)
            tool_input_redacted = safe_tool_input != tool_input
            tool_input = safe_tool_input

    # Resolve the canonical shell signal. SECURITY (deny-by-default): the ONLY
    # trusted source is the value cached from the preceding tool_call (keyed by
    # toolCallId). We deliberately do NOT fall back to the permission payload's
    # own `kind` — that field is agent/LLM-influenced, and trusting it to waive
    # the tool-name length cap on the very name being validated would let a
    # malicious agent set kind="execute" to bypass the check. On a cache miss
    # is_shell stays False and the length cap is enforced. Use .get() (not
    # .pop()): a later tool_call_update refinement reads this same cache, so
    # popping here would make it wrongly report is_shell=False.
    cached_shell = shell_cache.get(_ck) if (shell_cache is not None and tool_call_id) else None
    if harness_backend == ACP_BACKEND_STRANDS:
        # The Strands CLI's ``tool_call`` card states a kind guessed from the tool
        # name's substrings, so the shell verdict cached from it is not read. The
        # envelope's owner decides: only the harness's own ``shell`` built-in is a
        # command. An unclassified call resolves nothing (and is refused).
        cached_shell = strands_identity.is_shell if strands_identity is not None else None
    elif harness_backend == ACP_BACKEND_PI and envelope is not None:
        cached_shell = is_shell_kind(envelope["kind"]) or envelope["title"] in _PI_SHELL_TOOLS
    elif cached_shell is None and envelope is not None:
        # The envelope's kind is the gate extension's own rendering of the
        # harness's tool name -- Kiro Crew's code reading the harness's event, the
        # same provenance the cached ``tool_call`` kind has. It is NOT the frame's
        # own agent-influenced ``kind``, which the deny-by-default rule above is
        # about; that field described the dialog and was discarded.
        cached_shell = is_shell_kind(envelope["kind"])
    _kas_tool, _spawn_target = "", ""
    if cached_shell is None and kas_consent_meta:
        # A KAS sub-agent spawn's tool_call frame never reaches the caches; its
        # request's engine-written ``_meta.kiro`` is the classification instead.
        # Resolves to False only: a request it cannot read stays unclassified.
        _kas_tool, _spawn_target = kas_consent_tool(params)
        if _kas_tool:
            cached_shell = False
    is_shell = bool(cached_shell)
    if cached_shell is None and tool_input:
        logger.info(
            "Permission event resolved tool_input but missed is_shell cache "
            "(req=%s tool_call_id=%s)",
            _loggable_request_id(request_id),
            _loggable_request_id(tool_call_id),
        )

    # Resolve the STRUCTURED raw params for governance enforcement. The keystone
    # sensitive-path + write-protected-config checks (hooks.on_tool_call) read
    # event.raw_tool_params (a dict) — NOT the display title — so it must be set
    # or a title that hides the path (e.g. a generic "Editing" title over an SSH
    # key / security_policy.json) would slip past the arg-derived gate on this
    # shared path. Primary source: the raw dict the preceding tool_call cached by
    # toolCallId; fallback: an inline dict on the permission frame itself.
    _resolved_raw_params: dict | None = None
    _raw_params_trusted = False
    _stated_commands: tuple[str, ...] = ()
    _stated_input = ""
    if tool_call_id and raw_params_cache is not None:
        # .get() (not .pop()), matching the sibling shell/MCP/tool-name caches:
        # a second permission frame for the same toolCallId (re-ask after
        # reject_once, re-prompt after a mode change) must still find the
        # params — popping made provenance single-use and downgraded the
        # repeat frame to low fidelity. The per-turn dispatch .clear()
        # handles cleanup.
        _resolved_raw_params = raw_params_cache.get(_ck)
        _raw_params_trusted = _resolved_raw_params is not None
    if _resolved_raw_params is None:
        # Imported at the one call, so the dispatch facade re-binds no name for them.
        from kiro_crew.acp.codex_child_reads import titled_as_started_read
        from kiro_crew.acp_backends import ACP_BACKEND_CODEX
        from kiro_crew.security.paths import MAX_SCANNABLE_COMMAND_CHARS

        _inline = tool_call.get("input") or tool_call.get("params")
        if not _inline and harness_backend == ACP_BACKEND_CODEX and not is_shell:
            # codex-acp names a command it parsed as one read, search or listing by that
            # ("Read file 'a'") and gives no arguments with the call; only its approval
            # states the command. It is kept beside the call and never becomes its
            # arguments, so nothing but a rule that refuses reads it.
            _stated = tool_call.get("rawInput")
            _line = _stated.get("command") if isinstance(_stated, dict) else None
            if isinstance(_line, str) and len(_line) > MAX_SCANNABLE_COMMAND_CHARS:
                # The gate refuses it for its length; reading it here would hold the loop.
                _stated_commands = (_line,)
            elif isinstance(_line, str) and _line:
                # As the frame of any other command has it: the script, without its quoting.
                # The line around it, a PowerShell by name, is a text the rules read too.
                _script = _approved_script(_line) or _line
                _stated_commands = tuple(dict.fromkeys((_script, _line)))
                # A yes runs the PowerShell too, by a path the agent chose: the card shows it.
                _shown = _script if _shell_words(_line) == [_script] else _line
                _text = _dumps_degraded({**_stated, "command": _shown}, indent=2)
                # No card for a call whose first frame was not seen, or that no card can show,
                # or for a request that asks for more than the read (a host, a permission).
                if (
                    cached_shell is False
                    and titled_as_started_read(tool_call)
                    and _text != UNSERIALISABLE_SIBLING_VALUE
                    and redact_text(_text) == _text
                ):
                    _stated_input = _text
        if isinstance(_inline, dict):
            _resolved_raw_params = _inline
            # Trusted when they came out of the gate envelope, and only then: the
            # extension read them off the harness's own tool_call event, which is
            # the same source the cache above is filled from. An inline dict on an
            # ordinary permission frame stays untrusted, as before. A TRUNCATED
            # envelope keeps its params -- the keys the path checks read survive
            # the cut -- but earns no durable trust, since a value was not seen
            # whole.
            _raw_params_trusted = envelope is not None and not envelope["truncated"]
    # A harness whose tools spell an argument the gates read under another name
    # (MiMo's ``notebook_path``, ``patch_text``) gains the canonical spelling here,
    # beside its own, so the path and patch checks judge it. Table-driven by
    # backend: a backend with no row gets its params back untouched. Imported at
    # the one call, so the dispatch facade re-binds no per-backend table that only
    # this line reads.
    from kiro_crew.acp.harness_tool_names import canonical_tool_params

    _resolved_raw_params = canonical_tool_params(harness_backend, _resolved_raw_params)

    # Trusted MCP server + tool identity recovered from the preceding tool_call
    # (identity is never read off the permission payload). .get() (not .pop()) mirrors the
    # is_shell cache: a later tool_call_update for the same id re-reads it; the
    # per-turn dispatch .clear() handles cleanup. Empty on a miss (fail-closed
    # for the app-own-server auto-approve). The tool name lets the app-own-server
    # auto-approve govern the canonical mcp__<server>__<tool> on the permission
    # path.
    _cached_server = (
        mcp_server_name_cache.get(_ck)
        if (mcp_server_name_cache is not None and tool_call_id)
        else None
    )
    _cached_tool = (
        tool_name_cache.get(_ck) if (tool_name_cache is not None and tool_call_id) else None
    )
    _mcp_server_name = _cached_server or ""
    # Antigravity names its command and file targets with keys the gate does not
    # read; this adds the names it does (a copy, so the cached params stay as sent).
    # Not for an MCP call, whose arguments are the tool's own.
    _antigravity_stated_tool = (
        harness_tool_name_cache.get(_ck, "")
        if harness_tool_name_cache is not None and tool_call_id
        else ""
    )
    _antigravity_unverifiable = (
        harness_backend == ACP_BACKEND_ANTIGRAVITY
        and not _cached_server
        and antigravity_call_is_unverifiable(_resolved_raw_params, _antigravity_stated_tool)
    )
    if _antigravity_unverifiable:
        # A call no command or path rule can judge (``run_workflow``'s Python, or
        # ``invoke_subagent``'s sub-agents, whose own calls may never ask) is judged
        # as a shell call with no command the gate can verify, which the
        # unverifiable-shell tier refuses on every approval policy. The arguments
        # that could supply a command are dropped, so none stands in for the call.
        is_shell = _antigravity_unverifiable
        _resolved_raw_params = antigravity_unverifiable_params(_resolved_raw_params)
        tool_input = redact_text(_dumps_degraded(_resolved_raw_params, indent=2))
        tool_input_redacted = True
    elif harness_backend == ACP_BACKEND_ANTIGRAVITY and not _cached_server:
        _stated_params = _resolved_raw_params
        _resolved_raw_params = antigravity_gate_params(_resolved_raw_params, shell=is_shell)
        if is_shell and tool_input:
            try:
                _rendered = json.loads(tool_input)
            except (ValueError, TypeError):
                _rendered = None
            # shell_command reads the rendered input when the params name no command,
            # so a conflict must not survive there either.
            if antigravity_command_conflict(_stated_params) or antigravity_command_conflict(
                _rendered
            ):
                _safe = (
                    _resolved_raw_params
                    if isinstance(_resolved_raw_params, dict)
                    else antigravity_gate_params(_rendered, shell=is_shell)
                )
                tool_input = redact_text(_dumps_degraded(_safe, indent=2))
                # A spelling was dropped, so the shown input is not the whole call.
                tool_input_redacted = True

    # The Crew name of a KAS consent-classified tool, so the deny floor and the
    # governance ceiling are asked about it and not about its title alone. It
    # does NOT set ``_mcp_identity_trusted`` below: that flag records a cache hit.
    _tool_name = _cached_tool or _kas_tool
    # KAS stamps the running tool's identity on the permission request itself and
    # NO ``toolName`` on its preceding tool_call -- that frame carries a display
    # title ("Read File") and ``toolOrigin`` only (captured live, kiro-cli 2.24.0).
    # Two frame fields, both harness-authored (the model cannot reach ``_meta``),
    # the same trust class as ``toolName``:
    #
    # * ``_meta.kiro.mcpTool.identity.{serverName, toolName}`` -- an MCP-served
    #   call's canonical pair. Read FIRST. The server half never FILLS the
    #   cached server: a KAS MCP tool_call names its server as
    #   ``_meta.kiro.serverName`` (the second ``kiro`` channel), so a request
    #   about that call agrees with the cache, and agreement is a no-op. A
    #   server the preceding tool_call did NOT name -- the cache holds "" for a
    #   built-in, or a different server -- is a disagreement between two
    #   harness-authored frames about one call. It must not be adopted: the
    #   trust flag below records the CACHE hit, and a built-in's tool_call wrote
    #   a hit with an empty server, so a server taken from the request would
    #   inherit that trust and reach the server-keyed grants (the app-own MCP
    #   auto-approve) for a call that is not that server's. On the KAS wire the
    #   disagreement is refused as an unreadable identity (the same KAS-only
    #   refusal mode as an oversized half, H13); a first-class harness, which
    #   never had the fill, ignores the half as it always did.
    # * ``_meta.kiro.toolId`` -- the built-in's id (``read_file``,
    #   ``run_command``), or ``mcp_<server>_<tool>`` for an MCP tool.
    #
    # The frame id becomes ``tool_name`` and so reaches every reader keyed on it.
    # ``mcp_identity_trusted`` stays derived from the cache hits below, and a KAS
    # built-in's tool_call writes a hit with EMPTY names, so the flag is True
    # with no server: the id therefore feeds (1) the deny tier and governance,
    # (2) the host read-only proof in ``hooks._is_host_read_only_builtin`` --
    # deliberately, so a KAS ``read_file`` is free under ``--approval reads``
    # exactly where ``fs_read`` is, and only ids on that read-only allowlist can
    # gain from it -- and (3) ``is_document_writing_tool``'s field scoping when
    # the id is a write tool's. Same trust class as ``toolName`` (harness-authored
    # ``_meta``); what it cannot do is name a SERVER, so every server-keyed grant
    # (the spawn rung, the identified-MCP-call reader) still sees none and does
    # not fire.
    #
    # Read only when the preceding tool_call WROTE the identity cache (a KAS
    # built-in's tool_call writes a hit with an empty name, which the frame id
    # then fills). A request no tool_call preceded -- a sub-agent spawn, whose
    # synthetic toolCallId misses every cache -- is classified by
    # ``kas_consent_tool`` above and by nothing else: its identity is the Crew
    # name rules are written against, given only when every consent field
    # agrees, and a raw spawn-family id or a disagreeing block must not name
    # the request by a spelling no rule carries.
    # Every value taken from the frame is bounded at the point it is retained,
    # each by the bound of what it names: the built-in ``toolId`` by
    # ``_harness_identifier`` (the KAS identifier bound ``_permission_tool_id``
    # applies), the ``mcpTool.identity`` server/tool pair by ``mcp_identity_name``
    # -- exactly what Crew's own MCP tool surface admits, so a name the surface
    # listed (up to 512 characters, any spelling) always has an identity for a
    # per-tool deny to bind to, and an oversized one reads as absent.
    # The preceding tool_call frame's verdict on its own identity halves,
    # carried under the same scoped key as the identity caches: True only when
    # that frame presented a half the bound refused.
    _mcp_identity_unreadable = bool(
        identity_unreadable_cache is not None
        and tool_call_id
        and identity_unreadable_cache.get(_ck, False)
    )
    # Which check set the mark, the first that fired, so the refusal names it.
    _unreadable_reason = "tool_call_identity" if _mcp_identity_unreadable else ""
    _frame_meta = params.get("_meta") if _cached_tool is not None else None
    _frame_kiro = _frame_meta.get("kiro") if isinstance(_frame_meta, dict) else None
    if isinstance(_frame_kiro, dict):
        _mcp_tool = _frame_kiro.get("mcpTool")
        _identity = _mcp_tool.get("identity") if isinstance(_mcp_tool, dict) else None
        if isinstance(_identity, dict):
            _id_server = mcp_identity_name(_identity.get("serverName"))
            _id_tool = mcp_identity_name(_identity.get("toolName"))
            # A half that is PRESENT but over the bound names a tool Crew cannot
            # retain; the request is refused on that, never judged under the
            # cached name or the toolId as if the frame had named nothing. Only
            # for a harness handed the store (KAS, H13): the mark is what the
            # handle refuses on, and no other harness has that refusal mode.
            _refused_half = next(
                (
                    half
                    for half in (_identity.get("serverName"), _identity.get("toolName"))
                    if mcp_identity_unreadable(half)
                ),
                None,
            )
            if identity_unreadable_cache is not None and _refused_half is not None:
                _mcp_identity_unreadable = True
                _unreadable_reason = _unreadable_reason or (
                    "request_identity_over_bound"
                    if isinstance(_refused_half, str)
                    else "request_identity_not_string"
                )
            if (
                _id_server
                and _id_server != _mcp_server_name
                and not _is_kas_remote_builtin(
                    _id_server, _id_tool, _frame_kiro.get("toolId"), _mcp_server_name
                )
            ):
                # Never adopted (see the design note above): refused on the
                # harness handed the store, ignored elsewhere. KAS's remote
                # wrapper naming a built-in is exempt: it is not a second MCP
                # server, and the call is judged by its toolId below.
                if identity_unreadable_cache is not None:
                    _mcp_identity_unreadable = True
                    _unreadable_reason = _unreadable_reason or "server_mismatch"
            if _id_server and _id_server == _mcp_server_name and not _tool_name and _id_tool:
                _tool_name = _id_tool
        if not _tool_name:
            _tool_name = _harness_identifier(_frame_kiro.get("toolId"))
    # Explicit identity-provenance flag (mirrors _raw_params_trusted): True iff
    # BOTH cache reads above actually HIT — a written entry may legitimately be
    # "" for a non-MCP tool, so the hit is distinguished from a miss by the
    # None default, never by the value. Deliberately derived from the reads
    # themselves, not from cache availability or non-emptiness: a future
    # inline fallback populating the identity fields from the permission
    # payload would leave this False and fail closed in
    # AcpEvent.child_mcp_identity_trusted.
    _mcp_identity_trusted = _cached_server is not None and _cached_tool is not None
    # claude-agent-acp's tool_call frame names an MCP tool only in its fused
    # ``toolName``, so the cache above holds empty names for it; the permission
    # request adds the server. The pair is adopted only on top of that cache hit,
    # and only for a server Crew placed (``claude_mcp_identity``).
    if (
        harness_backend == ACP_BACKEND_CLAUDE
        and envelope is None
        and _mcp_identity_trusted
        and not _mcp_server_name
        and not _tool_name
        and harness_tool_name_cache is not None
    ):
        _mcp_server_name, _tool_name = claude_mcp_identity(
            tool_call, harness_tool_name_cache.get(_ck, ""), harness_mcp_servers
        )
    # dsh names a Connection's call only by its title: that names the
    # call for the proxy's approval alone, never as a trusted MCP identity.
    _connection_identity: tuple[str, str] | None = None
    if (
        bridged_mcp_servers
        and envelope is None
        and _mcp_identity_trusted
        and not _mcp_server_name
        and not _tool_name
        and harness_tool_name_cache is not None
    ):
        _pair = bridged_title_identity(
            harness_backend,
            harness_tool_name_cache.get(_ck, ""),
            harness_mcp_servers,
            bridged_mcp_servers,
        )
        _connection_identity = _pair if all(_pair) else None
        if _connection_identity and title in ("", "unknown"):
            # dsh's ask names only the call id. The title the gate judges is the
            # one the deny tiers and governance read as ``@server/tool`` and the
            # grant tiers never trust, so a ceiling denying the server still binds
            # before any approval is minted.
            title = _redact(f"mcp__{_connection_identity[0]}__{_connection_identity[1]}")
    if harness_backend == ACP_BACKEND_STRANDS:
        # The Strands card carries no identity channel, so the caches above hold
        # empty names. The envelope is the identity: Kiro Crew's gate module read
        # it off the tool object Strands resolved, under this session's nonce, the
        # same trust class as a harness's own ``_meta``. It is set whether or not
        # the card arrived first, so a per-tool deny binds either way.
        if strands_identity is not None:
            _mcp_server_name = strands_identity.mcp_server_name
            _tool_name = strands_identity.tool_name
            _mcp_identity_trusted = True
        else:
            _mcp_server_name, _tool_name, _mcp_identity_trusted = "", "", False
            _mcp_identity_unreadable = True
            _unreadable_reason = _unreadable_reason or "strands_identity_unclassified"

    # The path the preceding tool_call's diff CONTENT BLOCK named, cached by the
    # same scoped toolCallId as the params. An edit backend may stream trusted
    # ``rawInput`` with no path key at all and name the target only in the
    # ``{"type": "diff", "path": ...}`` block; without this the permission
    # event's target set is empty and the edit gate (llm_helpers.
    # _edit_target_denial) would have nothing to judge. Same .get() lifecycle
    # as the sibling caches; "" on a miss, which that gate treats as "no
    # proven target" and denies.
    _diff_path = (
        (diff_path_cache.get(_ck) or "") if (diff_path_cache is not None and tool_call_id) else ""
    )

    # The engine's own id for the tool it asks about (KAS writes it into
    # ``_meta.kiro.toolId``). Not read under a gate envelope: the frame's _meta
    # then describes the dialog, not the call the envelope names.
    _harness_tool_id = _permission_tool_id(params) if envelope is None else ""
    if harness_backend == ACP_BACKEND_STRANDS:
        # Only from the envelope's owner: a project's own tool named ``shell``
        # must not meet an ``execute_bash`` matcher as the built-in shell.
        _harness_tool_id = strands_identity.harness_tool_id if strands_identity else ""
    # goose, opencode, claude and codex state no such id; the tool name their
    # tool_call frame stated stands in for it, qualified so it is read through
    # that backend's table.
    elif not _harness_tool_id and harness_tool_name_cache is not None and tool_call_id:
        _harness_tool_id = qualified_harness_tool_id(
            harness_backend,
            harness_tool_name_cache.get(_ck, ""),
            harness_mcp_servers,
            tool_kind=tool_kind,
            mcp_server=_cached_server or "",
            mcp_tool=_cached_tool or "",
        )
    # The kiro-cli built-in a claude read tool stands for comes only from the name
    # its preceding tool_call frame stamped (an MCP call's server and tool are read
    # above, by ``claude_mcp_identity``). Only a Side Chat session gets it: the
    # name is what the READ_ONLY gate accepts as a read, and in any other session
    # it would also bind kiro-cli-named deny and governance rules to claude calls.
    _harness_builtin_tool = ""
    if (
        side_read_only
        and harness_backend == ACP_BACKEND_CLAUDE
        and harness_tool_name_cache is not None
        and tool_call_id
    ):
        _harness_builtin_tool = CLAUDE_READ_ONLY_BUILTINS.get(
            harness_tool_name_cache.get(_ck, ""), ""
        )
        # claude states ``search`` for Grep and Glob (captured live, 0.115.0),
        # a kind the READ_ONLY gate does not take. The stamped name proves the
        # call is that search, so the kind is read as ``read`` for those two
        # alone; every other kind is kept as stated.
        if _harness_builtin_tool in ("grep", "glob") and tool_kind == "search":
            tool_kind = "read"
    # goose states its tool on the tool_call frame as an (extension, tool) pair.
    # The pair is read as goose wrote it: the extension from the trusted identity
    # cache and the tool name before any prefix is stripped, so a server named
    # ``developer`` serving ``tree`` (stated ``developer__tree``) is not the
    # builtin. A matched pair is the harness's own extension, not an MCP server,
    # so it carries no server -- as the builtin shell pair already does -- and the
    # READ_ONLY gate proves it from ``harness_builtin_tool``. Side Chat only.
    elif (
        side_read_only
        and harness_backend == ACP_BACKEND_GOOSE
        and harness_tool_name_cache is not None
        and tool_call_id
        and _mcp_identity_trusted
    ):
        _harness_builtin_tool = GOOSE_READ_ONLY_BUILTINS.get(
            (_mcp_server_name, harness_tool_name_cache.get(_ck, "")), ""
        )
        if _harness_builtin_tool:
            _mcp_server_name = ""
            # goose states no ACP kind for its own tools, and its permission
            # request fills the gap with ``other`` (captured live). The proven
            # pair is the read, so that placeholder is read as ``read``; any kind
            # goose does state is kept, and a non-read one still refuses the call.
            if tool_kind in ("", "other"):
                tool_kind = "read"
    # goose's own file writes (``write``, ``edit``) state no ACP kind either, and
    # the identity channel reports their ``developer`` pair with no server, as it
    # does the shell (``tool_call_identity``). The trusted name is the write, so
    # ``other`` is read as ``edit`` and every write-plane row judges the target.
    if (
        harness_backend == ACP_BACKEND_GOOSE
        and _mcp_identity_trusted
        and not _mcp_server_name
        and tool_kind in ("", "other")
        and harness_tool_name_cache is not None
        and tool_call_id
        and harness_tool_name_cache.get(_ck, "") in GOOSE_TOOL_IDS_BY_KIRO_TOOL["fs_write"]
    ):
        tool_kind = "edit"

    # A remote workspace's tools stand in for the engine built-ins Crew unmounted
    # for that session, so they are read as those built-ins, as the claude and
    # goose names are above: the built-in's kind, the shell signal and command for
    # ``run_command`` (titled with the command, as KAS titles its own shell), and
    # the replaced built-in's name, so a deny written for it binds. Only on a runtime
    # that attached the workspace server (``remote_workspace_server``) in a known
    # guest workdir (``remote_workspace_root``), only for a trusted identity, and the
    # server stays named, so nothing reads as local. A relative path argument is
    # anchored at that workdir, where the guest resolves it, so a filesystem rule
    # reads the guest's path and not one under this gateway's working directory.
    if (
        remote_workspace_server
        and posixpath.isabs(remote_workspace_root)
        and _mcp_identity_trusted
        and _mcp_server_name == remote_workspace_server
        and _tool_name in WORKSPACE_TOOL_KINDS
    ):
        tool_kind = WORKSPACE_TOOL_KINDS[_tool_name]
        _harness_builtin_tool = WORKSPACE_DENY_ALIASES[_tool_name][0]
        _resolved_raw_params, _readable = _workspace_call_arguments(
            _resolved_raw_params, _mcp_server_name, _tool_name
        )
        # An envelope for another call: refused before any consumer judges it.
        _mcp_identity_unreadable = _mcp_identity_unreadable or not _readable
        if not _readable:
            _unreadable_reason = _unreadable_reason or "workspace_arguments_unreadable"
        _resolved_raw_params = _anchored_in_workspace(_resolved_raw_params, remote_workspace_root)
        # Tagged by TYPE, which no model input can forge: governance then matches
        # these targets as the guest's POSIX paths, not as this gateway's. A call
        # with no arguments is tagged too, so a diff block's path is still a guest's.
        if _resolved_raw_params is None or isinstance(_resolved_raw_params, dict):
            _resolved_raw_params = GuestPathParams(_resolved_raw_params, root=remote_workspace_root)
        _command = _resolved_raw_params.get("command") if _resolved_raw_params else None
        _runs_shell = tool_kind == "execute"
        is_shell = is_shell or _runs_shell
        if _runs_shell and isinstance(_command, str) and _command:
            title = _redact(_command)
    elif (
        remote_workspace_server
        and posixpath.isabs(remote_workspace_root)
        and (not _mcp_identity_trusted or _mcp_server_name == remote_workspace_server)
        and (_resolved_raw_params is None or isinstance(_resolved_raw_params, dict))
    ):
        # A remote session's call the branch above could not place: an identity
        # this client did not establish, or a workspace-server tool it does not
        # know. Its targets may be the guest's or this gateway's, so they are judged
        # under both readings and must pass every rule under each.
        _resolved_raw_params = GuestPathParams(
            _resolved_raw_params, root=remote_workspace_root, also_local=True
        )
    elif isinstance(_resolved_raw_params, GuestPathParams):
        # Only the branch above may tag a call: it is reached from the runtime's own
        # remote-workspace binding, never from anything the model or guest sent. A
        # tagged object arriving any other way is stripped, so a local call is
        # always matched as this gateway's paths.
        _resolved_raw_params = dict(_resolved_raw_params)

    # Strands asks about every call through Crew's gate module, and the envelope's
    # owner is the proof of which tool runs. On a Side Chat session the harness's
    # own file read of an absolute path is named as kiro-cli's ``fs_read``, which
    # the READ_ONLY gate takes as a read; every other call carries the refusal, so
    # the shell, writes, fetches, sub-agents and a project's own tools never run
    # there, a read-only shell command included. Side Chat only.
    _side_read_only_refusal = ""
    if side_read_only and harness_backend == ACP_BACKEND_STRANDS:
        if is_strands_side_read(strands_identity, envelope, _resolved_raw_params):
            _harness_builtin_tool = "fs_read"
        else:
            _side_read_only_refusal = STRANDS_SIDE_READ_ONLY_REFUSAL

    # dsh's permission frame names only the toolCallId, so which dsh tool a
    # request is for comes only from the name its preceding tool_call frame
    # stated. The gate reads it on a READ_ONLY turn alone, and only once the
    # launch proved stock dsh registers the read tools (``deepseek_read_only_issue``
    # empty); until then the event carries the issue and the name stays unread.
    _deepseek_tool_name = ""
    _deepseek_read_only_issue = ""
    if harness_backend == ACP_BACKEND_DEEPSEEK:
        _deepseek_read_only_issue = deepseek_read_only_issue
        if not deepseek_read_only_issue and harness_tool_name_cache is not None and tool_call_id:
            _deepseek_tool_name = harness_tool_name_cache.get(_ck, "")

    # The agent's stated reason for the call, shown beside the approval. The
    # same agent-authored display text a tool_call frame carries, read the same
    # way: from the params the preceding tool_call cached, else the frame's own.
    _purpose = extract_tool_purpose(_resolved_raw_params) or extract_tool_purpose(
        tool_call.get("rawInput")
    )
    if _purpose:
        _purpose = _redact(_purpose)

    # codex-acp's read/search command frames carry no params; its approval request
    # states the command. Picked out here as an untrusted candidate only; the
    # session handle rebuilds a child's request from it as that child's unknown
    # command (``codex_child_reads.rebuild_as_unknown_command``).
    # Imported at the one call, so the dispatch facade re-binds no name for it.
    from kiro_crew.acp.codex_child_reads import codex_read_command_candidate

    _codex_read_command = codex_read_command_candidate(
        harness_backend=harness_backend,
        tool_call=tool_call,
        cached_shell=cached_shell,
        cached_params=_resolved_raw_params,
        harness_tool_name=(
            harness_tool_name_cache.get(_ck, "")
            if harness_tool_name_cache is not None and tool_call_id
            else ""
        ),
        mcp_server_name=_mcp_server_name,
        envelope_present=envelope is not None,
        tool_call_id_reused=_tool_call_id_reused,
    )

    if _mcp_server_name or _tool_call_id_reused:
        _stated_commands, _stated_input = (), ""
    event = AcpEvent(
        kind=EVENT_PERMISSION_REQUEST,
        request_id=request_id,
        title=title,
        tool_kind=tool_kind,
        raw_params_trusted=_raw_params_trusted,
        tool_call_id_reused=_tool_call_id_reused,
        codex_read_command=_codex_read_command,
        stated_commands=_stated_commands,
        stated_input=_stated_input,
        connection_mcp_identity=_pi_connection_identity(
            harness_backend, envelope, harness_mcp_servers
        )
        or _connection_identity,
        shell_classified=cached_shell is not None,
        options=options,
        engine_options=engine_options or None,
        offered_allow={
            slot: kind_to_id[kind]
            for slot, kind in (("once", "allow_once"), ("always", "allow_always"))
            if kind in kind_to_id
        },
        tool_input=tool_input,
        tool_input_redacted=tool_input_redacted,
        tool_call_id=tool_call_id,
        raw_tool_params=_resolved_raw_params,
        is_shell=is_shell,
        mcp_server_name=_mcp_server_name,
        tool_name=_tool_name,
        mcp_identity_trusted=_mcp_identity_trusted,
        mcp_identity_unreadable=_mcp_identity_unreadable,
        mcp_identity_unreadable_reason=_unreadable_reason,
        # The unreadable-identity store is handed to this parser only for a
        # member of ``ACP_BACKENDS_PERMISSION_KIND_FROM_TOOL_CALL`` (KAS; the
        # handle's ``_identity_unreadable_cache_for_wire`` and the client gate
        # it on that set), so it is also the one signal that a bare built-in
        # ``tool_name`` here is a KAS id the gate may read under its kiro-cli
        # policy name. Every other harness is handed ``None`` and gets no fold.
        kas_builtin_ids=identity_unreadable_cache is not None,
        diff_path=_diff_path,
        spawn_target=_spawn_target,
        harness_tool_id=_harness_tool_id,
        # Read beside the tool id, from the same engine-written block, and only on
        # KAS (the store above is handed to no other harness).
        kas_managed_ask=bool(
            identity_unreadable_cache is not None and envelope is None and kas_managed_ask(params)
        ),
        harness_builtin_tool=_harness_builtin_tool,
        deepseek_tool_name=_deepseek_tool_name,
        deepseek_read_only_issue=_deepseek_read_only_issue,
        side_read_only_refusal=_side_read_only_refusal,
        tool_purpose=_purpose,
        # KAS reads a reason only on its one-time Deny, which ``reject_tool``
        # answers with when one was offered (``recorded["reject"]``).
        takes_rejection_reason=bool(
            kas_consent_meta
            and recorded is not None
            and kind_to_id.get("reject_once")
            and recorded.get("reject") == kind_to_id.get("reject_once")
        ),
        # The engine's own verdict, read only off a KAS request; Crew's checks decide.
        kas_auto_approval=auto_approval_by(params) if kas_consent_meta else "",
        kas_flagged=flagged_reason(params) if kas_consent_meta else "",
    )
    return event, recorded
