"""MiMo Code's agent-config mirror (``mimo acp``).

The wire face only: the ``session/new`` ``mcpServers`` array is this backend's whole
MCP channel. Measured on 0.1.15 or read off its source:

* The element ``acp/session_mcp.py::acp_server_element`` emits is ACCEPTED: the child
  is spawned and a ``tools/call`` on it completes after a permission request
  (``test/fixtures/acp_frames/mimocode/mcp-stdio-mount-live.jsonl``), under the fused
  ``<server>_<tool>`` title.
* ``type: "stdio"`` is REMOVED by :func:`_mimocode_local_element`: the ACP layer sends
  an element down its remote branch on the mere PRESENCE of ``type``
  (``acp/agent.ts:1144-1163``), and that branch reads ``headers``. ACP v1 makes stdio
  the untagged member, so the tag carries no information.
* The array is keyed by server name before it is mounted, the later element winning
  (``acp/agent.ts:1144``), so :func:`place_mimocode_array` builds it the same way.
* A switched-off tool is a ``deny`` rule under the fused id after the seed's
  ``"*": "ask"``: the denied tool was absent from the model's tool list while its
  sibling asked, and ``mimo debug config`` printed the rule in force.

Crew writes no other MiMo Code config (``_mimocode_routing_config``: ``tool_gate``
plus one ``deny`` per switched-off MCP tool). MCP servers do not travel there:
``MIMOCODE_CONFIG_CONTENT`` MERGES with project and user config, while the array is
mounted apart, one ``mcp.add`` per element on every ``session/new``, load, fork and
resume (``acp/agent.ts:1165-1180``), so a server in both would have two sources.
"""

from __future__ import annotations

import logging
from collections.abc import Collection
from typing import Any, Mapping

from kiro_crew import mcp_discovery_managed
from kiro_crew.acp.harness_tool_names import MAX_HARNESS_TOOL_NAME_LEN, mimocode_spelling
from kiro_crew.acp.mcp_session_report import sanitize_sink_text
from kiro_crew.acp.session_mcp import (
    CONTROL_PLANE_SERVERS,
    SessionMcpProjection,
    session_mcp_projection,
)
from kiro_crew.acp_backends import ACP_BACKEND_MIMOCODE, ACP_BACKENDS_MATE_WORKER_KIT
from kiro_crew.mcp_gateway import STUB_MODULE
from kiro_crew.mcp_gateway.hashing import expand_stub_flags
from kiro_crew.providers.mirrors.base import (
    RESOURCES_NO_READER,
    AgentConfigMirror,
    Concern,
    Disposition,
    Ruling,
    SessionProjection,
)
from kiro_crew.providers.mirrors.identity import (
    control_plane_identity_env,
    identity_bound_crew_servers,
    with_env,
    withheld_servers,
)

logger = logging.getLogger(__name__)

_D = Disposition


def _logged(name: object) -> str:
    """A server name from the agent spec or a stub, redacted and bounded for a log line."""
    return sanitize_sink_text(str(name), MAX_HARNESS_TOOL_NAME_LEN)


def _mimocode_local_element(element: dict[str, Any]) -> dict[str, Any]:
    """*element* in the shape MiMo Code's ACP layer reads as a LOCAL server.

    MiMo Code 0.1.15 picks the kind by key presence alone: an element WITH a
    ``type`` key becomes ``{type: "remote", url, headers}``, one without it
    ``{type: "local", command, environment}`` (``acp/agent.ts:1144-1163``). Crew's
    stdio elements arrive tagged ``type: "stdio"`` (both halves) and would be read
    as remote, so the tag is dropped here; an ``http`` or ``sse`` element keeps its
    tag, which is what sends it down the remote branch. Returns a copy when it
    changes anything.
    """
    if element.get("type") != "stdio":
        return element
    return {key: value for key, value in element.items() if key != "type"}


def mimocode_elements(
    elements: list[dict[str, Any]],
    *,
    session_key: str = "",
    channel_id: str = "",
    session_token: str = "",
) -> list[dict[str, Any]]:
    """Apply this harness's identity rule to an already-translated array.

    **The identity env goes on Crew's OWN CONTROL PLANE only.**
    ``KIROCREW_SESSION_KEY`` authenticates a session-directive claim, so it rides
    only elements Crew derived (``kirocrew-core``, ``kirocrew-cron``, REPLACED from
    ``managed_mcp_spec_entry``); a spec-described element's command is the spec's,
    so the credential would let a hand-edited line drive the session. This harness's
    children inherit the ambient env minus its own two credential variables
    (``util/credential-env.ts``), so a dropped rule would hand them the gateway's
    key, the WRONG one, rather than none.

    The stdio ``type`` tag is removed for the reason the module docstring gives;
    ``http`` and ``sse`` keep theirs. The harness registers the server name as given
    (``acp/agent.ts:1169-1170``), so no name folding. Pure and in-memory.
    """
    identity = (
        control_plane_identity_env(
            session_key, channel_id, label="mimocode", session_token=session_token
        )
        if session_key or channel_id or session_token
        else {}
    )
    out: list[dict[str, Any]] = []
    for element in elements:
        if not isinstance(element, dict):
            continue
        # The shared translator emits the tag for claude, which needs it; this
        # harness discards it, and depending on that discarding is what the
        # docstring above declines to do.
        element = _mimocode_local_element(dict(element))
        if identity and str(element.get("name") or "") in CONTROL_PLANE_SERVERS:
            element = with_env(element, identity)
        out.append(element)
    return out


#: MiMo Code's two permission groups, ``EDIT_TOOLS`` and ``READ_TOOLS`` in 0.1.15's
#: ``permission/index.ts:699-700``. Its ``disabled()`` (``:702-722``) decides each of
#: these tools by the LAST rule naming EITHER the tool itself OR its group, so an
#: ``edit`` rule placed after ``"write": "deny"`` re-enables ``write``. This is
#: MiMo Code's own rule: it adds ``multiedit`` and ``view_image``, and it keeps the
#: tool's own name in play, where OpenCode swaps the name for the group's.
MIMOCODE_PERMISSION_GROUPS: Mapping[str, tuple[str, ...]] = {
    "edit": ("edit", "write", "apply_patch", "multiedit"),
    "read": ("read", "view_image"),
}

#: The grouped tools an MCP tool's fused id can collide with. A fused id always
#: holds the ``_`` joining its halves, so of the six grouped tools only
#: ``apply_patch`` and ``view_image`` are reachable (server ``apply``, tool
#: ``patch``). A deny Crew seeds under such an id holds by its own name, but any
#: later ``edit`` or ``read`` rule decides it too -- an agent's own permission is
#: appended after the seed -- and that rule names no MCP tool at all. So no rule of
#: Crew's is trusted for these ids, and the server is withheld whole instead.
_GROUP_REACHABLE_TOOL_IDS = frozenset(
    tool for tools in MIMOCODE_PERMISSION_GROUPS.values() for tool in tools if "_" in tool
)


def mimocode_tool_id(server: str, tool: str) -> str:
    """The id this harness gives *tool* on *server*, which its permission rules key on.

    ``sanitize(server) + "_" + sanitize(tool)`` (0.1.15 ``mcp/index.ts:1175``), each
    half in the harness's UTF-16 spelling (:func:`mimocode_spelling`). The id holds no
    ``*`` or ``?``, so a deny built from it stays a literal key in the harness's rule
    matcher. Two pairs can fuse to one id (``a_b``/``c``, ``a``/``b_c``); a deny for one
    then denies both, which can only switch off more than the spec asked.
    """
    return f"{mimocode_spelling(server)}_{mimocode_spelling(tool)}"


def mimocode_deny_rules(disabled_tools: Collection[tuple[str, str]]) -> tuple[str, ...]:
    """The tool ids Crew seeds as ``deny`` for *disabled_tools*, sorted and unique.

    An id that collides with one of MiMo Code's grouped tools is left out, because a
    group rule can outrank it (see :data:`_GROUP_REACHABLE_TOOL_IDS`). Free of I/O.
    """
    ids = {mimocode_tool_id(server, tool) for server, tool in disabled_tools}
    return tuple(sorted(ids - _GROUP_REACHABLE_TOOL_IDS))


def _withhold_reason(
    name: object, withheld: frozenset[str], unhonoured: frozenset[str], *, stub: bool
) -> str:
    """Why the element named *name* stays out of the array, as a log clause; ``""`` to keep it."""
    if name not in withheld:
        return ""
    if stub:
        return "the projection withheld the server it wraps, and a stub re-adds it unrestricted"
    if name in unhonoured:
        return (
            "one of its tools is switched off and this session cannot put that per-tool "
            "rule in force (see the earlier warning for why), so mounting it would make "
            "the tool reachable. This session runs without that server"
            + (
                "; with kirocrew-core withheld it cannot report back to its channel"
                if name in CONTROL_PLANE_SERVERS
                else ""
            )
        )
    return (
        "it is one of Crew's own servers, and an element the agent spec describes "
        "cannot carry this session's identity"
    )


def _stub_registered_servers(args: Any) -> list[str] | None:
    """Every ``--server`` value a broker-stub argv names, or ``None`` if it is not one.

    ``None`` when the argv is not a list of strings, its flag envelope cannot be read,
    or it does not run :data:`~kiro_crew.mcp_gateway.STUB_MODULE`: an element that is
    not the gateway's stub is not vouched for by the gateway.
    """
    if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
        return None
    try:
        argv = expand_stub_flags(args)
    except ValueError:
        return None
    if not any(
        token == "-m" and i + 1 < len(argv) and argv[i + 1] == STUB_MODULE
        for i, token in enumerate(argv)
    ):
        return None
    servers: list[str] = []
    for i, token in enumerate(argv):
        if token == "--server":
            if i + 1 >= len(argv):
                return None
            servers.append(argv[i + 1])
        elif token.startswith("--server="):
            servers.append(token.partition("=")[2])
    return servers


def is_session_bound_crew_stub(stub: Mapping[str, Any], session_token: str) -> bool:
    """Whether *stub* is the gateway's broker stub for one of Crew's servers, for THIS session.

    Crew's identity-bound servers are withheld from this array because an element the
    spec describes cannot carry this session's identity. The broker stub is the form
    that still works: the gateway rewriter authored its launch, the stub token the
    broker checks on every call names the session, and gatewayd hands the server that
    caller per call. Only that exact shape is admitted:

    * the name is an identity-bound Crew server
      (:func:`~kiro_crew.providers.mirrors.identity.identity_bound_crew_servers`) that
      consumes the caller gatewayd injects (``managed_server_is_session_bound`` is
      False for it);
    * it is stdio (tagged or untagged), its argv runs the broker stub module, and it
      registers under exactly one ``--server``, that same name;
    * its ``env`` is what the gateway wrote for this session, as
      :func:`kiro_crew.mcp_gateway.session_servers.stub_env_binds` reads it: the
      :data:`~kiro_crew.mcp_gateway.claim.STUB_SESSION_TOKEN_ENV` pair carrying
      *session_token*, which must be nonempty, followed only by ``PER_CHAT_ENV=1``
      for a per-chat-confined session.

    The env rule is the gateway's own, so it has the one owner that writes the env
    (``attach_stub_session_token``) and cannot drift from it. The name, transport and
    argv checks (:func:`_stub_registered_servers`) are codex's
    (``providers/mirrors/codex.py``), kept as this mirror's own copy so a change to one
    harness's admission cannot move the other's. Fails closed: anything unreadable
    answers ``False``. Grants and restrictions are the caller's.
    """
    server = stub.get("name")
    if not session_token or not isinstance(server, str):
        return False
    if server not in identity_bound_crew_servers() or (
        mcp_discovery_managed.managed_server_is_session_bound(server)
    ):
        return False
    if str(stub.get("type") or "stdio") != "stdio":
        return False
    command = stub.get("command")
    if not isinstance(command, str) or not command:
        return False
    if _stub_registered_servers(stub.get("args")) != [server]:
        return False
    from kiro_crew.mcp_gateway.session_servers import stub_env_binds

    return stub_env_binds(stub.get("env"), session_token)


def place_mimocode_array(
    projection: SessionMcpProjection,
    *,
    unhonoured: frozenset[str],
    stub_elements: Collection[Mapping[str, Any]] = (),
    session_key: str = "",
    channel_id: str = "",
    session_token: str = "",
) -> list[dict[str, Any]]:
    """The ``mcpServers`` array as MiMo Code will mount it: one element per name.

    Keyed by server name with the later element winning, as the harness keys it
    (module docstring), so the array Crew reports is the set MiMo Code mounts.

    Two halves go in, in order: the spec-translated elements, then the shared
    gateway's broker stubs. A stub carries the SAME name as the spec entry it
    rewrites, so a stub for a withheld name would mount the unrestricted server
    under it; the withhold rule therefore covers both halves. *unhonoured* names the
    narrowed servers whose per-tool rule is not in force, withheld whole; Crew's
    identity-bound servers are withheld from the spec-described half
    (:func:`~kiro_crew.providers.mirrors.identity.withheld_servers`). Their broker stubs
    are the exception: one in the exact gateway shape bound to *session_token*
    (:func:`is_session_bound_crew_stub`) is mounted as given, with no identity env
    added, because the stub token is the credential the broker checks. A stub is also
    held to the spec's ``tools`` allowlist from the same parse. A narrowed server
    that is NOT withheld mounts fine as a stub: the per-tool rule keys on the server
    name, which the stub shares.
    """
    withheld = withheld_servers(frozenset()) | unhonoured
    translated = [
        element
        for element in projection.servers
        if not _logged_withhold(element.get("name"), withheld, unhonoured, stub=False)
    ]
    by_name: dict[str, dict[str, Any]] = {}
    for element in mimocode_elements(
        translated, session_key=session_key, channel_id=channel_id, session_token=session_token
    ):
        by_name[str(element.get("name") or "")] = element
    for stub in stub_elements:
        if not isinstance(stub, Mapping):
            continue
        name = stub.get("name")
        # A broker stub for one of Crew's own servers is admitted in its exact
        # gateway shape bound to this session's token, unless a switched-off tool on
        # it has no deny rule in force; the allowlist below still applies.
        admitted = name not in unhonoured and is_session_bound_crew_stub(stub, session_token)
        if not admitted and _logged_withhold(name, withheld, unhonoured, stub=True):
            continue
        if not projection.allowlist.grants(str(name)):
            logger.info(
                "mimocode session MCP: not mounting pooled stub %r -- the agent spec's "
                "`tools` does not reference it, and the allowlist that filtered the "
                "translated half applies to a stub of the same name",
                _logged(name),
            )
            continue
        by_name[str(name or "")] = _mimocode_local_element(dict(stub))
    return list(by_name.values())


def _logged_withhold(
    name: object, withheld: frozenset[str], unhonoured: frozenset[str], *, stub: bool
) -> bool:
    """Whether *name* is withheld, logging why when it is."""
    reason = _withhold_reason(name, withheld, unhonoured, stub=stub)
    if reason:
        logger.warning(
            "mimocode session MCP: withholding %s %r -- %s",
            "pooled stub" if stub else "server",
            _logged(name),
            reason,
        )
    return bool(reason)


def mimocode_projection(
    agent: str | None,
    *,
    stub_server_names: Collection[str] = (),
    stub_elements: Collection[Mapping[str, Any]] = (),
    work_dir: object = None,
    session_key: str = "",
    channel_id: str = "",
    session_token: str = "",
    denies_in_force: Collection[str] | None = None,
    session_control_mounted: bool | None = None,
) -> SessionProjection:
    """The whole MiMo Code array -- spec translation AND pooled stubs -- plus its deny rules.

    :meth:`~MimoCodeMirror.session_projection` as a function, testable without the
    class.

    A narrowed server stays MOUNTED: each switched-off tool is a ``deny`` under its
    fused id (:func:`mimocode_deny_rules`), returned as ``harness_deny_rules`` for the
    client to seed after ``"*": "ask"``; keyed on the server name, a pooled stub
    shares it. *denies_in_force* is the set the read-back found IN FORCE, or ``None``
    before any are seeded; a narrowed server whose id is not in it is withheld whole
    (an id colliding with a group, :data:`_GROUP_REACHABLE_TOOL_IDS`, or a rule
    outranked by a lower source that keeps its earlier key position,
    ``config/permission.ts:26-31``). ``denied_tools`` stays EMPTY: this harness sends
    only a fused title, never the ``(server, tool)`` pair a client-side refusal needs.

    *session_control_mounted* is whether this start mounts session control, so a
    crewmate worker's conducting kit follows that mount (``None`` reads the switch).
    A Bot's own chat gets its app servers here because this backend is in
    ``ACP_BACKENDS_MATE_WORKER_KIT``, the set the allocation reads to decide that the
    chat is owed no "harness without app tools" notice.
    Blocking (parses the agent spec once).
    """
    projection = session_mcp_projection(
        agent,
        stub_server_names=stub_server_names,
        work_dir=work_dir,  # type: ignore[arg-type]
        # A crewmate's worker reads its own spec by its session's record, and its
        # conducting kit follows what the runtime decided this start mounts.
        session_key=session_key,
        session_control_mounted=session_control_mounted,
        bot_app_tools_carried=ACP_BACKEND_MIMOCODE in ACP_BACKENDS_MATE_WORKER_KIT,
    )
    rules = mimocode_deny_rules(projection.disabled_tools)
    in_force = frozenset(rules if denies_in_force is None else denies_in_force)
    unhonoured = frozenset(
        server
        for server, tool in projection.disabled_tools
        if mimocode_tool_id(server, tool) not in in_force
    )
    for server in sorted(unhonoured):
        logger.warning(
            "mimocode session MCP: a switched-off tool on %r has no deny rule in force on "
            "this session -- either its tool id collides with MiMo Code's edit or read "
            "group, or a lower MiMo Code config source names that tool and outranks Crew's "
            "seed. Remove that tool's key from your MiMo Code config to restore per-tool "
            "deny for it",
            _logged(server),
        )
    out = place_mimocode_array(
        projection,
        unhonoured=unhonoured,
        stub_elements=stub_elements,
        session_key=session_key,
        channel_id=channel_id,
        session_token=session_token,
    )
    return SessionProjection(
        params={"mcpServers": out},
        disabled_servers=projection.disabled_servers,
        # Only the names actually withheld for a restriction: every other narrowed
        # server is mounted, with its rule in force.
        restricted_servers=unhonoured,
        unhonoured_servers=unhonoured,
        harness_deny_rules=rules,
        derived_spec_snapshot=projection.derived_spec_snapshot,
        zero_tools=projection.zero_tools,
        agent_spec=projection.agent_spec,
    )


class MimoCodeMirror(AgentConfigMirror):
    """Projects the agent spec onto ``mimo acp``."""

    backend = ACP_BACKEND_MIMOCODE

    def rulings(self) -> Mapping[Concern, Ruling]:
        return {
            Concern.MCP_SERVERS: Ruling(
                _D.DELIVERED,
                "the session/new + session/load mcpServers array, translated by "
                "acp.session_mcp.session_mcp_servers with NO new translator and "
                "then narrowed by this module two ways. Measured on 0.1.15: the "
                "element Crew emits is accepted, the child is spawned, its tools are "
                "listed and a call on one completes after a permission request "
                "(test/fixtures/acp_frames/mimocode/mcp-stdio-mount-live.jsonl). The "
                "narrowing: "
                "(1) a third-party server whose spec narrows it per tool stays "
                "mounted with a per-tool deny rule, and is withheld whole only when "
                "that rule is not in force -- see DENIED_TOOLS; "
                "(2) Crew's own control plane carries KIROCREW_SESSION_KEY (plus "
                "CHANNEL_ID, BOUND_PORT and any KIROCREW_HOME override) on the "
                "element, and ONLY kirocrew-core and kirocrew-cron do, because "
                "those are the two entries the translation replaces from the "
                "managed source so no part of a hand-editable spec reaches a child "
                "holding that credential. Here the carriage is about SCOPE rather "
                "than about survival: this harness's MCP children inherit the "
                "ambient environment, so without the element a control-plane child "
                "would pick up the gateway's key instead of this session's. Every "
                "OTHER managed Crew server is withheld rather than mounted "
                "credential-less, since it would answer not_bound to every call, "
                "and that set is DERIVED as the managed servers minus the control "
                "plane (providers.mirrors.identity.identity_bound_crew_servers). "
                "Their gateway broker stubs are the exception: a stub in the exact "
                "shape the rewriter authors, bound to this session's stub token, is "
                "mounted as given (is_session_bound_crew_stub, codex's rule), since "
                "gatewayd hands the server its caller per call; it keeps the spec's "
                "allowlist and per-tool deny. "
                "The array and the withhold set come from ONE parse of the spec "
                "(session_mcp_projection), so a narrowing that lands between two "
                "reads of a user-writable file cannot leave a narrowed server "
                "mounted un-narrowed. NO transport filter, unlike codex: the harness "
                "maps any element carrying `type` onto its own `remote` kind "
                "(acp/agent.ts:1144-1163 on 0.1.15), and a remote server is tried "
                "over streamable HTTP first and SSE after (mcp/index.ts:565-580), so "
                "http and sse are both taken. Two elements with one name mount only "
                "the later (acp/agent.ts:1144), and the array is built keyed by name "
                "the same way (place_mimocode_array). Unlike claude the array "
                "is NOT conditional on Crew owning a permission file: this harness's "
                "routing "
                "is Routing.VERIFIED_SEEDED_SETTINGS -- a mechanism in "
                "tool_gate.ENFORCED_ROUTINGS -- seeded on MIMOCODE_CONFIG_CONTENT "
                "and READ BACK from the harness's own config resolution before the "
                "first prompt, so a session that cannot establish the asking "
                "posture is refused rather than run",
            ),
            Concern.TOOL_ALLOWLIST: Ruling(
                _D.TRANSLATED,
                "`tools` is not sent; it is applied during translation as the "
                "allowlist deciding which servers enter the array -- the "
                "translated half AND the pooled broker stubs, from the same parse "
                "-- so a server the spec declares but never references is not "
                "mounted here either, which is kiro-cli parity. A missing or "
                "non-list `tools` is an EMPTY allowlist, not 'no filter', for the "
                "same reason. It carries the same residual claude and codex have: "
                "an `@server/tool` grant narrows to one tool on kiro-cli but "
                "mounts the whole server here, because the tool set is not "
                "knowable without connecting",
            ),
            Concern.DENIED_TOOLS: Ruling(
                _D.TRANSLATED,
                "into a per-tool `deny` rule in the harness's own `permission` "
                "config, which Crew already seeds on MIMOCODE_CONFIG_CONTENT for the "
                'permission routing: `{"*": "ask", "<server>_<tool>": "deny"}`, the '
                "tool id spelled the way the harness names an MCP "
                "tool (mimocode_tool_id). Measured on 0.1.15, the rule "
                "removes that one tool from the model's tool list, while the server's "
                "other tools stay listed and still ask per call -- so a narrowed "
                "server stays MOUNTED, Crew's own control plane included, and "
                "per_tool_deny is settings-file. The rule is held to the harness's "
                "resolved config, not to the seed: the harness lets the LAST matching "
                "rule win, and a lower source that already names the same tool keeps "
                "its earlier place behind the seed's `*`, which turns the deny into an "
                "ask. The routing read-back evaluates every rule with MiMo Code's own "
                "disabled() (permission/index.ts:702-722), and a server whose rule did "
                "not come out in force is withheld whole, with a warning naming the "
                "cause. An id that collides with MiMo Code's edit or read group "
                "(_GROUP_REACHABLE_TOOL_IDS: apply_patch, view_image) is withheld the "
                "same way, since a later group rule also decides it. denied_tools stays EMPTY: "
                "the harness sends only a fused `<server>_<tool>` title on a call, so "
                "the client has no structured pair to refuse by",
            ),
            Concern.AUTO_APPROVE: Ruling(
                _D.WITHHELD,
                "this harness's nearest equivalent is its own `permission` setting, "
                "and Crew already writes the one value the host gate needs there "
                "(ask) and verifies it by reading the harness's resolved config "
                "back. Translating autoApprove would pre-approve the call INSIDE "
                "the harness, which then never sends session/request_permission -- "
                "skipping Crew's permission gate, its governance ceiling and its "
                "SEL audit. This is the harness whose asking is the reason it is "
                "offered at all, so every MCP call must reach the host gate",
            ),
            Concern.MODEL: Ruling(
                _D.DELIVERED,
                "not through this mirror: mimocode is in "
                "ACP_BACKENDS_MODEL_VIA_CONFIG_OPTION, so the resolved model is "
                "pushed with session/set_config_option after session/new, and in "
                "ACP_BACKENDS_MODEL_SELECT_UNCHECKED, so only a value the advertised "
                "select carries is written: the harness stores any value and then "
                "fails every prompt on one it cannot resolve. Named "
                "here rather than left out so a reader does not read this mirror's "
                "silence as the model being dropped",
            ),
            Concern.MODEL_ALLOWLIST: Ruling(
                _D.WITHHELD,
                "the direction is reversed on this backend, as on codex: the harness "
                "advertises its own model list as a session/new configOptions "
                "select and that advertised list is the only source of ids "
                "set_config_option accepts, so Crew CAPTURES the advertised set "
                "(ACP_BACKENDS_ADVERTISED_MODEL_SELECTION) instead of sending one. "
                "Projecting the spec's availableModels here would offer ids the "
                "harness refuses",
            ),
            Concern.PERMISSION_MODE: Ruling(
                _D.WITHHELD,
                "the harness has a `permission` setting and Crew writes it -- but it "
                "writes the FIXED value tool_gate demands (ask), not the mode the "
                "spec asked for, and then reads the harness's own resolved config "
                "back to check no higher-precedence source overrode it. Honouring "
                "a spec-requested mode would let an agent file widen a MiMo Code "
                "session past the one boundary that makes this harness offerable. "
                "A deliberate override, not a dropped setting",
            ),
            Concern.PROMPT: Ruling(
                _D.WITHHELD,
                "not a mirror concern on any backend: the prompt reaches every "
                "harness as ordinary prompt text in the [AGENT SYSTEM PROMPT] "
                "context block, which is backend-agnostic and already works",
            ),
            Concern.RESOURCES: Ruling(
                _D.WITHHELD,
                RESOURCES_NO_READER,
            ),
            Concern.HOOKS: Ruling(
                _D.NO_CHANNEL,
                "the session/new element set has no hooks field, so the harness never "
                "sees the spec's hooks block; Crew's turn loop fires its postToolUse, "
                "userPromptSubmit, agentSpawn and stop hooks instead "
                "(agent_sdk/spec_hooks.py, ACP_BACKENDS_CREW_FIRES_SPEC_OBSERVER_HOOKS). "
                "A call that asks is named through MiMo Code's row in "
                "acp/harness_tool_names.py (MIMOCODE_TOOL_IDS_BY_KIRO_TOOL) from its "
                "tool_call title, so bash is execute_bash and notebook_edit fs_write; a "
                "call that never asks is matched by its title alone. preToolUse is "
                "withheld: this backend is not in ACP_BACKENDS_CREW_FIRES_SPEC_HOOKS, "
                "because its memory, history and task tools, and an edit under its "
                "memory directory, never consult its permission service, and question "
                "and plan_exit ask through its question service instead "
                "(tool/question.ts:47-51, tool/plan.ts:42-57 on 0.1.15), which its ACP "
                "layer never forwards. A gating hook fired from the permission request "
                "would silently miss all of them, so a new session whose spec has one "
                "gets a notice. Crew's OWN hooks (hooks.py, fired on ACP tool events) "
                "are unaffected",
                channel="a hooks field on the mimo acp session/new element set, or a "
                "permission request on every native tool call (memory, history, task, "
                "question, plan_exit) so a Crew-fired preToolUse hook could gate each of "
                "them -- neither exists on 0.1.15",
            ),
            Concern.TOOLS_SETTINGS: Ruling(
                _D.WITHHELD,
                "the session/new element set has no toolsSettings field and Crew feeds this "
                "backend's permission requests no spec allowlist, so the field is reported as a "
                "projection gap rather than claimed. Its subagent.availableAgents is the "
                "exception: Crew's spawn gate reads it from the parent's spec on every backend "
                "(subagent_parts/agent_policy.py). A new chat session whose spec sets it gets "
                "one notice naming what of it goes unapplied",
            ),
        }

    def session_params(
        self,
        agent: str | None,
        *,
        stub_server_names: Collection[str] = (),
        work_dir: object = None,
        session_key: str = "",
        channel_id: str = "",
        session_token: str = "",
        **kwargs: object,
    ) -> dict[str, object]:
        """The wire face: the ``mcpServers`` array for this MiMo Code session.

        ``permission_surface_owned`` (in ``kwargs``) is IGNORED: it guards claude's
        permission file, and this harness's routing is READ BACK. ``session_key`` and
        ``channel_id`` scope the control plane, or MCP children would hold the
        GATEWAY's key. ``work_dir`` is required: a project-only agent would otherwise
        read as "no spec" and lose its ``tools`` allowlist. ``stub_elements`` are the
        gateway's broker stubs, placed here so one withhold rule covers both halves
        (:func:`mimocode_projection`), and ``session_control_mounted`` (a bool, else
        ``None``) is handed to :meth:`session_projection` as given. Blocking (reads the
        agent spec); the spawn path warms it and the shared ``session/new`` site reads
        the cache (H13).
        """
        stubs = kwargs.get("stub_elements") or ()
        mounted = kwargs.get("session_control_mounted")
        return self.session_projection(
            agent,
            stub_server_names=stub_server_names,
            stub_elements=stubs if isinstance(stubs, (list, tuple)) else (),
            work_dir=work_dir,
            session_key=session_key,
            channel_id=channel_id,
            session_token=session_token,
            # The wire face follows the same mount answer, so the two faces agree.
            session_control_mounted=mounted if isinstance(mounted, bool) else None,
        ).params

    def session_projection(
        self,
        agent: str | None,
        *,
        stub_server_names: Collection[str] = (),
        stub_elements: Collection[Mapping[str, Any]] = (),
        work_dir: object = None,
        session_key: str = "",
        channel_id: str = "",
        session_token: str = "",
        session_control_mounted: bool | None = None,
        **kwargs: object,
    ) -> SessionProjection:
        """The structured face: :func:`mimocode_projection`.

        ``session_control_mounted`` is the runtime's answer for whether this start
        mounts session control, which the runtime fills on ``session/new`` and
        ``session/load``. ``harness_denies_in_force`` arrives in ``kwargs``: the rule
        ids the client's read-back found in force, or ``None`` before any were seeded.
        Every other keyword in ``kwargs`` is ignored, as :meth:`session_params`
        documents (``permission_surface_owned`` arrives there)."""
        in_force = kwargs.get("harness_denies_in_force")
        return mimocode_projection(
            agent,
            stub_server_names=stub_server_names,
            stub_elements=stub_elements,
            work_dir=work_dir,
            session_key=session_key,
            channel_id=channel_id,
            session_token=session_token,
            session_control_mounted=session_control_mounted,
            denies_in_force=(
                frozenset(str(rule) for rule in in_force)
                if isinstance(in_force, (set, frozenset, list, tuple))
                else None
            ),
        )
