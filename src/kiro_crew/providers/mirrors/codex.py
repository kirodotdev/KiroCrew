"""Codex's agent-config mirror (``codex-acp``).

The wire face only. ``codex-acp`` loads its own ``~/.codex/config.toml`` and Kiro
Crew never writes there (create-or-decline: that file is the operator's), so the
``session/new`` / ``session/load`` ``mcpServers`` array is the ONLY channel Crew
has onto a codex session. An empty array is therefore not a neutral default but
the whole defect ``providers/mirrors/README.md`` exists for: codex is in
``BASELINE_SELECTABLE_BACKENDS``, so a public build would serve a harness with no
``spawn_run``, no ``cron_add`` and no ``send_message`` — working in every visible
respect, with every Crew tool silently absent.

The translation is claude's (:func:`kiro_crew.acp.session_mcp.session_mcp_servers`):
the agent spec is the single source of truth, the ``tools`` allowlist decides
which servers enter the array, and the registry ceiling and control-plane
re-derivation apply unchanged. What is codex-specific is what this module adds on
top, and both rules were MEASURED against a real ``codex-acp`` rather than
inferred (``test/test_codex_session_mcp.py::test_real_codex_acp_accepts_the_crew_stdio_element``):

1. **One element the adapter will not take costs the whole session, and
   which elements those are is measured.** ``codex-acp`` advertises
   ``agentCapabilities.mcpCapabilities`` as ``{"acp": false, "http": true,
   "sse": false}`` (1.11.0 through 2.3.0; 2.12.1, 2.13.0, 2.15.0 and 2.16.1 answer ``"acp": true``). An
   ``sse`` element that parses as its transport -- one carrying the
   schema-required ``headers`` array, which is the shape Crew's translation
   emits -- is refused (``Codex doesn't support MCP SSE transport protocol``,
   ``-32600`` up to 2.3.0 and ``-32602`` on 2.12.1), and the refusal fails the
   WHOLE ``session/new``: every server in the array lost over one entry. Since
   2.3.0 the adapter validates the array against the ACP schema, so an element
   that parses as no variant -- the same ``sse`` element without ``headers``,
   a meaningless ``{"type": "nonsense-type"}`` control, a stdio element with no
   ``command`` -- fails the whole ``session/new`` too, with ``-32602``. Up to
   2.2.2 those were accepted with an ordinary ``sessionId`` and silently never
   wired. That makes :func:`drop_unadvertised_transports` load-bearing: it
   keeps one unsupported entry from costing the session. It reads the
   advertisement from THIS session's ``initialize`` rather than from a
   constant, so a version that gains or loses a transport needs no edit here.
   Stdio is exempt because ACP states every agent MUST support it.
2. **The child MCP process inherits almost nothing**, so Crew's control plane
   carries its identity on the element -- and only elements Crew builds from its
   managed launch do (the control plane, and a granted dashboard or work ledger),
   because an element the spec describes is one whose command, args and env the
   spec chose.
   ``codex-rs``'s stdio launcher runs ``Command::env_clear()`` and then re-adds an
   ALLOWLIST
   (``rmcp-client/src/stdio_server_launcher.rs``, ``utils.rs::DEFAULT_ENV_VARS``:
   ``HOME``, ``LOGNAME``, ``PATH``, ``SHELL``, ``USER``, ``LANG``, ``LC_ALL``,
   ``TERM``, ``TMPDIR``, ``TZ``, plus the custom-CA keys) on top of the entry's
   own ``env`` map. So ``KIROCREW_SESSION_KEY`` does NOT reach the child by
   process inheritance the way it does under claude-agent-acp: it has to ride the
   element, or Crew's own control plane comes up unable to name the session it
   belongs to.

The SCOPE of that first rule is as load-bearing as the rule, because a fatal
reading of it argues for projecting nothing at all. What IS fatal is named: an
element of an unadvertised transport, or one that parses as no ACP variant. The
shared translator never emits the second kind (it skips an entry with neither a
``command`` nor a ``url``), and :func:`drop_unadvertised_transports` drops the
first. So the projection narrows the array rather than withholding it, and the
narrowing has to be exact: an entry it lets through that the adapter refuses
costs the session outright.
"""

from __future__ import annotations

import functools
import logging
import re
from collections.abc import Collection, Iterable
from typing import Any, Mapping

from kiro_crew.acp import session_mcp
from kiro_crew.acp.mcp_session_report import WITHHELD_TOOL_LIMIT
from kiro_crew.acp.session_mcp import CONTROL_PLANE_SERVERS, session_mcp_projection
from kiro_crew.acp_backends import (
    ACP_BACKEND_CODEX,
    ACP_BACKENDS_DEFAULT_CREW_SERVERS_IN_ARRAY,
    ACP_BACKENDS_MATE_WORKER_KIT,
)
from kiro_crew.mcp_cleanup import KIROCREW_BIN_MCP_SERVERS
from kiro_crew.mcp_gateway import STUB_MODULE
from kiro_crew.mcp_gateway.hashing import expand_stub_flags
from kiro_crew.members import MEMBER_DISPATCH_SERVER
from kiro_crew.providers.mirrors.base import (
    RESOURCES_NO_READER,
    TOOLS_SETTINGS_GATE_CHANNEL,
    AgentConfigMirror,
    Concern,
    Disposition,
    Ruling,
    SessionProjection,
)
from kiro_crew.providers.mirrors.identity import (
    control_plane_identity_env,
    control_plane_instance_env,
    identity_bound_crew_servers,
    with_env,
    withheld_servers,
)

logger = logging.getLogger(__name__)

_D = Disposition

#: The transport every ACP agent MUST support, so it needs no advertisement. An
#: element with no ``type`` at all is this one: ACP v1 spells ``McpServer`` as
#: ``serde(tag = "type")`` with the stdio variant as the untagged fallback.
_ACP_BASELINE_TRANSPORT = "stdio"


@functools.cache
def _managed_session_mounts() -> frozenset[str]:
    """The identity-bound Crew servers whose granted entry is rebuilt from the gateway's
    managed launch and bound to this session: dispatch and the work ledger, the two
    halves of conductor mode. Each name comes from the module that owns it.
    """
    # Imported at call time: the work-ledger server module loads its gateway client.
    from kiro_crew.mcp_work import SERVER_NAME as WORK_LEDGER_SERVER

    return frozenset({MEMBER_DISPATCH_SERVER, WORK_LEDGER_SERVER})


def _stub_registered_servers(args: Any) -> list[str] | None:
    """Every ``--server`` value a broker-stub argv names, or ``None`` if it is not one.

    ``None`` when the argv is not a list of strings, its flag envelope cannot be
    read, or it does not run :data:`~kiro_crew.mcp_gateway.STUB_MODULE` -- an
    element that is not the gateway's stub is not vouched for by the gateway.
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
        if not isinstance(token, str):
            return None
        if token == "--server":
            if i + 1 >= len(argv) or not isinstance(argv[i + 1], str):
                return None
            servers.append(argv[i + 1])
        elif token.startswith("--server="):
            servers.append(token.partition("=")[2])
    return servers


def is_session_bound_crew_stub(stub: Mapping[str, Any], session_token: str) -> bool:
    """Whether *stub* is the gateway's broker stub for one of Crew's servers, for THIS session.

    Crew's identity-bound servers are withheld on codex because an element the
    spec describes cannot carry this session's identity. A broker stub is the one
    form that can still work here: the gateway rewriter authored it from the
    managed launch, the session it serves is named by the stub token the broker
    checks on every call, and gatewayd hands the server that caller per call. So
    this admits exactly that shape and nothing near it:

    * the name is one of Crew's identity-bound servers
      (:func:`_identity_bound_crew_servers`) that consumes the per-call caller
      gatewayd injects (``managed_server_is_session_bound`` is False for it). A
      server that reads identity from its own process could serve only one
      session from a pooled backend, so it is not admitted;
    * it is a stdio element whose argv runs the broker stub module and registers
      under exactly one ``--server``, that same name;
    * its ``env`` is one ``STUB_SESSION_TOKEN_ENV`` pair carrying *session_token*,
      which must be nonempty, plus only ``PER_CHAT_ENV=1`` for a confined session
      (``session_servers.stub_env_binds``). Any other pair, a second token, or a
      token naming another session means the element is not this session's stub.

    Fails closed: anything unreadable answers ``False``. Grants and restrictions
    are not decided here; the caller still applies them.
    """
    from kiro_crew.mcp_discovery_managed import managed_server_is_session_bound

    if not session_token:
        return False
    server = stub.get("name")
    if not isinstance(server, str) or server not in _identity_bound_crew_servers():
        return False
    if managed_server_is_session_bound(server):
        return False
    return _is_stub_for(stub, server, session_token)


def _is_stub_for(stub: Mapping[str, Any], server: str, session_token: str) -> bool:
    """Whether *stub* is exactly the broker-stub shape for *server* bound to *session_token*."""
    if not session_token:
        return False
    if stub.get("name") != server:
        return False
    if str(stub.get("type") or _ACP_BASELINE_TRANSPORT) != _ACP_BASELINE_TRANSPORT:
        return False
    command = stub.get("command")
    if not isinstance(command, str) or not command:
        return False
    if _stub_registered_servers(stub.get("args")) != [server]:
        return False
    from kiro_crew.mcp_gateway.session_servers import stub_env_binds

    # The token, and for a confined session exactly the per-chat mark after it.
    return stub_env_binds(stub.get("env"), session_token)


def drop_unadvertised_transports(
    elements: list[dict[str, Any]], advertised: Mapping[str, Any] | None
) -> list[dict[str, Any]]:
    """Keep only elements whose transport THIS session's agent advertised.

    Reads the fact rather than remembering it. ``codex-acp`` answers ``initialize``
    with ``agentCapabilities.mcpCapabilities`` — ``{"acp": false, "http": true,
    "sse": false}`` on 1.11.0 — and ACP's own contract is that a client does not
    send a transport the agent did not claim. Encoding one version's answer as a
    constant would make a released adapter that gains ``sse``, or drops ``http``,
    silently wrong here; asking the session removes the whole class.

    Why this is not tidiness: codex-acp refuses an element whose transport it
    declares unsupported, and the refusal fails the WHOLE ``session/new``. A
    schema-complete element (an ``sse`` entry with its ``headers`` array, the
    shape Crew emits) is refused with ``-32600`` (``-32602`` on 2.12.1); since
    2.3.0 a bare one, or an unknown tag, is refused with ``-32602`` (up to 2.2.2
    those were accepted and never wired). This filter is therefore what keeps one
    unsupported entry from costing the session -- and the array is the only
    channel Crew has onto that session.

    **An unknown advertisement keeps stdio only.** The fail-safe direction, and not
    an arbitrary one: ACP requires every agent to support stdio, so it is the one
    transport that cannot be refused, while anything else with no positive claim
    behind it risks failing the whole ``session/new`` (2.2.2 and earlier: accepted
    and left unwired). Callers pass what
    ``initialize`` returned; an empty mapping means the handshake has not been
    read yet.

    Pure and in-memory by construction — its caller is the shared ``session/new``
    site, which must add no scheduling or failure point to any backend's
    construction path (harness-parity H13).
    """
    claims = advertised or {}
    out: list[dict[str, Any]] = []
    for element in elements:
        transport = str(element.get("type") or _ACP_BASELINE_TRANSPORT)
        if transport == _ACP_BASELINE_TRANSPORT or claims.get(transport) is True:
            out.append(element)
            continue
        logger.warning(
            "codex session MCP: dropping server %r — this session's agent did not advertise "
            "the %r transport (mcpCapabilities=%r); left in, it fails the whole session/new",
            element.get("name"),
            transport,
            dict(claims),
        )
    return out


def _identity_env(session_key: str, channel_id: str, session_token: str = "") -> dict[str, str]:
    """The env Crew's own control plane needs, resolved for this session.

    Every value here is something a claude MCP child gets for free by inheriting
    the adapter's process environment and a codex one does not (``env_clear`` plus
    an allowlist, see the module docstring). That ARGUMENT is codex's; the carriage
    itself is every array-backend's, so it lives in
    :func:`~kiro_crew.providers.mirrors.identity.control_plane_identity_env` -- a
    key added there for one backend and missed by a copy here would leave this
    control plane silently unable to do whatever the key enabled.
    """
    return control_plane_identity_env(
        session_key, channel_id, label="codex", session_token=session_token
    )


def _with_env(element: dict[str, Any], extra: Mapping[str, str]) -> dict[str, Any]:
    """*element* with *extra* merged into its ACP array-of-pairs ``env``.

    :func:`~kiro_crew.providers.mirrors.identity.with_env`, kept under this name
    because the module's own prose refers to it.
    """
    return with_env(element, extra)


def _identity_bound_crew_servers() -> frozenset[str]:
    """Crew's own managed servers that mounting would leave UNUSABLE on codex.

    :func:`~kiro_crew.providers.mirrors.identity.identity_bound_crew_servers`. The
    subtraction is shared rather than re-derived per mirror: a server added to the
    managed set later must reach every projection's withhold set by construction,
    and a second copy of it is the drift that would mount one answering
    ``not_bound``.
    """
    return identity_bound_crew_servers()


def codex_withheld_servers(restricted: frozenset[str]) -> frozenset[str]:
    """Every server name this transport must not mount for a session.

    ONE owner for the question, because two consumers ask it: the projection, and
    the pooled-broker append. A stub the shared MCP gateway wraps carries the SAME
    name as the entry it rewrites, so a name withheld from the projection and then
    re-added as a stub is un-withheld -- and the stub is the UNRESTRICTED server,
    which is the worse of the two.

    Two reasons a name lands here, and they share a shape: this transport cannot
    deliver the thing that makes the server correct.

    * a tool of it is switched off with a pattern Crew's relay cannot match
      (:func:`~kiro_crew.acp.mcp_relay_launch.hideable_tools`), and codex has no deny
      channel for it;
    * it is one of Crew's own identity-bound servers, which cannot be handed this
      session's credential on an element the spec describes
      (:func:`_identity_bound_crew_servers`).

    ``restricted`` comes from the caller's own parse: the projection derives the
    translation and this set from ONE read of the spec, so a spec gaining
    ``disabledTools`` between two reads cannot yield a withhold set from the old
    bytes applied to a translation of the new ones. Resolving it here would be
    exactly that second read, which is why this takes the set and not the agent.

    Free of I/O; the caller has already paid for the parse.

    :func:`~kiro_crew.providers.mirrors.identity.withheld_servers` holds the rule;
    this name is codex's door onto it, so the module's prose and the mirrors README
    keep referring to one function per backend.
    """
    return withheld_servers(restricted)


def codex_name(name: str) -> str:
    """*name* spelled the way codex-acp will register it.

    codex-acp runs ``name.replace(|c: char| c.is_whitespace(), "_")`` on every
    element it accepts (``codex_agent.rs``, both the Stdio and Http arms), so
    emitting the raw name would make Crew's own session report -- and the roster it
    compares against -- name a server that does not exist under that spelling.

    **Per character, and that is the whole of it.** An earlier revision folded with
    ``"_".join(name.split())``, which additionally collapses runs of whitespace and
    strips the ends: that maps ``"kirocrew-core "`` onto ``"kirocrew-core"`` where
    codex maps it to ``"kirocrew-core_"``. Since codex registers by name with
    ``insert``, the collapsing form MANUFACTURED a collision with the control plane
    that codex's own rule cannot produce -- ``kirocrew-core`` contains no ``_``, so
    the only name that folds onto it is itself, and that name the translation
    replaces from the managed source. Matching the adapter exactly is what makes the
    hazard structurally absent rather than guarded against.
    """
    return re.sub(r"\s", "_", name)


def codex_elements(
    elements: list[dict[str, Any]],
    *,
    session_key: str = "",
    channel_id: str = "",
    session_token: str = "",
) -> list[dict[str, Any]]:
    """Apply codex's spelling and identity rules to a translated array.

    The transport rule is NOT here: it depends on what this session's agent
    advertised, which is not known until ``initialize``, so it lives in
    :func:`drop_unadvertised_transports` and runs at the ``session/new`` call site.

    **The identity env goes on Crew's OWN CONTROL PLANE and nowhere else.**
    ``KIROCREW_SESSION_KEY`` is the credential Crew's internal API authenticates a
    session-directive claim with, so it may ride only an element Crew itself
    derived. ``kirocrew-core`` and ``kirocrew-cron`` are exactly that: the shared
    translation REPLACES them from ``managed_mcp_spec_entry``, so their command,
    args and env are Crew's own by construction and no part of the hand-editable
    spec reaches the child. Their names are matched before folding, and folding
    cannot produce them from anything else (see :func:`codex_name`).

    Everything else in the array gets NO Crew identity, and that is a deliberate
    line rather than an omission: an element the spec describes is one whose
    command, args and env the spec chose, so handing it this session's credential
    would let a hand-edited line drive the session it was mounted into.

    Other identity-bound servers therefore do not appear at all rather than
    appearing unusable -- :func:`codex_withheld_servers` drops them upstream of
    this function. The projection additionally reconstructs an explicitly granted
    dashboard or work-ledger entry from the managed launch before attaching
    identity; a dashboard broker stub may carry verified per-call identity
    instead. Every other identity-bound server is admitted only as the gateway's
    broker stub bound to this session's token (:func:`is_session_bound_crew_stub`),
    as is a work-ledger stub; a spec-described entry for one stays withheld, and no
    spec-described entry is ever handed a credential.

    A folded name is still claimed only once, first writer keeping it: two spec
    entries CAN legitimately fold together (``"my server"`` and ``"my_server"``),
    codex-acp up to 2.3.0 let the second silently take the first's slot and 2.12.1
    refuses the whole ``session/new`` over the pair, and a session whose
    roster does not match what registered is worth a warning either way. With no
    credential on a spec element this is an ordinary naming clash, not a privilege
    question.
    """
    identity = (
        _identity_env(session_key, channel_id, session_token)
        if session_key or channel_id or session_token
        else {}
    )
    claimed: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for element in elements:
        if not isinstance(element, dict):
            continue
        raw_name = str(element.get("name") or "")
        # Matched BEFORE folding: the control plane's own names contain no
        # whitespace, so this is the same test either way -- doing it on the raw
        # name says so, and leaves no reading in which a folded name qualifies.
        is_control_plane = raw_name in CONTROL_PLANE_SERVERS
        folded = codex_name(raw_name)
        element = dict(element)
        element["name"] = folded
        if identity and is_control_plane:
            element = _with_env(element, identity)
        if folded in claimed:
            logger.warning(
                "codex session MCP: dropping a second server that folds to the name %r "
                "(raw name %r) -- codex registers by name, so keeping both would lose one "
                "server or fail the whole session/new",
                folded,
                raw_name,
            )
            continue
        order.append(folded)
        claimed[folded] = element
    return [claimed[name] for name in order]


def codex_projection(
    agent: str | None,
    *,
    stub_server_names: Collection[str] = (),
    stub_elements: Collection[Mapping[str, Any]] = (),
    work_dir: object = None,
    session_key: str = "",
    channel_id: str = "",
    session_token: str = "",
    session_control_mounted: bool | None = None,
) -> SessionProjection:
    """The whole codex array -- spec translation AND pooled stubs -- plus the deny set.

    The mirror's :meth:`~CodexMirror.session_projection`, as a function so it can be
    called and tested without the class. ``denied_tools`` is the client obligation
    :class:`~kiro_crew.providers.mirrors.base.SessionProjection` describes: the
    ``(server, tool)`` pairs this session's spec switched off, which the client
    refuses when codex asks permission for them
    (``AcpClient._deny_spec_disabled_tool``).

    ONE owner for both halves of the array. The shared MCP gateway's broker stubs
    carry the SAME name as the spec entry each one rewrites, so a stub appended
    after the projection withheld that name un-withholds it -- and the stub is the
    UNRESTRICTED server, the worse of the two. Taking the stub ELEMENTS here, beside
    the stub NAMES the translation already yields to, lets the withhold rule run
    over both halves in one place instead of being re-spelled at the call site.

    Stubs are not run through :func:`codex_elements`: they are gateway-authored and
    carry their session as a token, so there is no session identity to add. They are
    named as codex registers them (:func:`codex_name`), and one whose name a kept
    server already holds is left out. ``denied_tools`` and ``hidden_tools`` hold the
    limits of the server that kept the name, never those of the one left out. A stub
    for one of Crew's OWN servers is the
    exception on one axis: ``kirocrew-core`` can be pooled (it is the stub leader),
    and when the broker is unreachable its stub execs the real server with the
    environment codex gave it, so it carries the instance env
    (:func:`~kiro_crew.providers.mirrors.identity.control_plane_instance_env`) that
    names the gateway this session belongs to. They ARE held to the spec's
    ``tools`` allowlist, from the same parse that filtered the translated half: the
    overlay is written per agent from the global settings file too, so it can carry
    a stub for a server this agent never references, and a stub is that server.

    ``hidden_tools`` is the other half of that obligation, for every server but Crew's
    control plane: codex runs a tool its server annotates as harmless without asking, so
    a refusal at the approval request does not reach it. The client starts such a server
    through Crew's relay, which keeps the tool out of codex's list
    (:mod:`kiro_crew.acp.mcp_relay_launch`). The control plane's tools carry no
    annotations, so the refusal is complete there and it needs no relay.

    Both are derived on the same parse as the array, so neither can name a
    tool on a spec revision the array never saw. Server names are folded the way
    codex folds them (:func:`codex_name`), because the identity codex reports on a
    tool call -- ``rawInput.server`` -- is the REGISTERED spelling, and comparing a
    folded name against an unfolded one would silently never match.

    Blocking (parses the agent spec once), so callers run it off the event loop.
    """
    projection = session_mcp_projection(
        agent,
        stub_server_names=stub_server_names,
        work_dir=work_dir,  # type: ignore[arg-type]
        # A crewmate's worker reads its own spec by its session's record, and its
        # conducting kit follows what the runtime decided this start mounts.
        session_key=session_key,
        spec_policy_backend=ACP_BACKEND_CODEX,
        default_crew_servers=ACP_BACKEND_CODEX in ACP_BACKENDS_DEFAULT_CREW_SERVERS_IN_ARRAY,
        session_control_mounted=session_control_mounted,
        bot_app_tools_carried=ACP_BACKEND_CODEX in ACP_BACKENDS_MATE_WORKER_KIT,
    )
    # circular import: the relay's launch module reads this package's siblings.
    from kiro_crew.acp.mcp_relay_launch import hideable_tools

    # ``projection.restricted`` is every narrowed server but the control plane.
    hidden, unhideable = hideable_tools(
        [pair for pair in projection.disabled_tools if pair[0] in projection.restricted]
    )
    withheld = codex_withheld_servers(unhideable)
    # The servers a switched-off tool withholds whole here, for the session's report.
    tool_limited: set[str] = set()
    kept: list[dict[str, Any]] = []
    for element in projection.servers:
        name = element.get("name")
        if name in _managed_session_mounts():
            # The grant and restrictions come from the same parsed spec as the
            # rest of this array. Only the gateway's managed launch gets identity.
            if name in unhideable or name in projection.disabled_servers:
                if name in unhideable:
                    tool_limited.add(str(name))
                continue
            # Imported at call time, as session_mcp does: it loads dashboard code.
            from kiro_crew.acp.default_crew_servers import narrowed_per_tool

            if name != MEMBER_DISPATCH_SERVER and narrowed_per_tool(
                projection.agent_spec or {}, name
            ):
                # This array cannot apply an ``excludedTools`` entry, so a narrowed
                # work ledger stays withheld whole rather than mounting un-narrowed.
                tool_limited.add(str(name))
                continue
            managed = session_mcp.managed_mcp_spec_entry(name, include_opt_in=True)
            owned = session_mcp.acp_server_element(name, managed) if managed else None
            if owned is not None:
                kept.append(_with_env(owned, _identity_env(session_key, channel_id, session_token)))
            continue
        if name in withheld:
            logger.warning(
                "codex session MCP: withholding server %r -- this transport cannot deliver "
                "what makes it correct (a switched-off tool pattern Crew cannot match here, "
                "or the session identity a Crew server binds to), and a mounted server that "
                "cannot work is the defect this projection exists to remove",
                name,
            )
            if name in unhideable:
                tool_limited.add(str(name))
            continue
        kept.append(element)
    out: list[dict[str, Any]] = codex_elements(
        kept, session_key=session_key, channel_id=channel_id, session_token=session_token
    )
    # The name codex registers -> the server that holds it, as the spec spells it.
    holders: dict[str, str] = {}
    for element in kept:
        holders.setdefault(codex_name(str(element.get("name"))), str(element.get("name")))
    instance_env: dict[str, str] | None = None
    for stub in stub_elements:
        if not isinstance(stub, Mapping):
            continue
        name = stub.get("name")
        # A dashboard stub is produced by the gateway rewriter, which rebuilds
        # managed launches and verifies each caller. Any other Crew server's stub
        # is admitted only in its exact gateway shape, bound to this session's
        # token. All keep the spec restrictions.
        admissible = name == MEMBER_DISPATCH_SERVER or is_session_bound_crew_stub(
            stub, session_token
        )
        if name in withheld and not (
            admissible and name not in unhideable and name not in projection.disabled_servers
        ):
            logger.warning(
                "codex session MCP: withholding pooled stub %r -- the projection withheld "
                "the server it wraps, and a stub re-adds it unrestricted",
                name,
            )
            # Only a server the spec selects: one it never selects is not withheld.
            if name in unhideable and projection.allowlist.grants(str(name)):
                tool_limited.add(str(name))
            continue
        if not projection.allowlist.grants(str(name)):
            # The overlay is written per agent from the GLOBAL settings file as well
            # as the agent's own spec, so it can carry a stub for a server this
            # agent's ``tools`` never references. The translated half was filtered
            # by that allowlist; a stub is the same server under the same name and
            # is held to the same allowlist, from the same parse.
            logger.info(
                "codex session MCP: not mounting pooled stub %r -- the agent spec's `tools` "
                "does not reference it, and the allowlist that filtered the translated "
                "half applies to a stub of the same name",
                name,
            )
            continue
        registered = codex_name(str(name))
        if registered in holders:
            logger.warning(
                "codex session MCP: dropping pooled stub %r -- another server already holds "
                "the name %r codex registers it under",
                name,
                registered,
            )
            continue
        holders[registered] = str(name)
        stub = {**stub, "name": registered}
        if name in KIROCREW_BIN_MCP_SERVERS:
            # A stub for one of Crew's own servers is the one stub whose fallback
            # runs Crew's code. codex clears the child environment, so without the
            # instance env here that fallback starts with no bound port and no home
            # override and finds its gateway by guess (control_plane_instance_env).
            # Instance only: the stub already carries the session token, and the
            # session-bound shape check above ran on the stub as given. The added
            # pairs name the gateway, never the session, so the token stays the
            # only credential a session-bound stub carries.
            if instance_env is None:
                instance_env = control_plane_instance_env(label="codex")
            out.append(with_env(stub, instance_env))
            continue
        out.append(stub)

    def as_registered(pairs: Iterable[tuple[str, str]]) -> frozenset[tuple[str, str]]:
        named = ((codex_name(server), server, tool) for server, tool in pairs)
        return frozenset((name, tool) for name, own, tool in named if holders.get(name, own) == own)

    held = dict(projection.withheld)
    for name in sorted(tool_limited):
        held.setdefault(name, WITHHELD_TOOL_LIMIT)
    return SessionProjection(
        params={"mcpServers": out},
        denied_tools=as_registered(projection.disabled_tools),
        hidden_tools=as_registered(hidden),
        disabled_servers=projection.disabled_servers,
        restricted_servers=unhideable,
        derived_spec_snapshot=projection.derived_spec_snapshot,
        zero_tools=projection.zero_tools,
        agent_spec=projection.agent_spec,
        withheld_servers=tuple(held.items()),
    )


class CodexMirror(AgentConfigMirror):
    """Projects the agent spec onto codex-acp."""

    backend = ACP_BACKEND_CODEX

    def rulings(self) -> Mapping[Concern, Ruling]:
        return {
            Concern.MCP_SERVERS: Ruling(
                _D.DELIVERED,
                "the session/new + session/load mcpServers array, translated by "
                "acp.session_mcp.session_mcp_servers and then narrowed by this "
                "module three ways. (1) An entry whose transport THIS session's "
                "agent did not advertise is dropped (drop_unadvertised_transports, "
                "reading initialize's mcpCapabilities), because codex-acp fails the "
                "whole session/new over such an entry (2.2.2 and earlier accepted a "
                "bare one silently and never wired it). "
                "(2) A third-party server whose spec narrows it per tool starts "
                "through Crew's relay, never un-narrowed, and a narrowed CONTROL-PLANE "
                "tool is refused at the approval request instead -- see "
                "DENIED_TOOLS. (3) Crew's own control "
                "plane carries KIROCREW_SESSION_KEY on the element, because codex-rs "
                "launches a stdio server with env_clear() plus an allowlist and "
                "inherits nothing; that credential rides ONLY entries built from the "
                "managed source: kirocrew-core and kirocrew-cron, which the "
                "translation replaces, and a granted dashboard or work-ledger entry, "
                "which this module rebuilds from the managed launch, so no part of a "
                "hand-editable spec reaches a child holding it. "
                "Every OTHER managed Crew server is withheld rather than "
                "mounted credential-less, since it would answer not_bound to every "
                "call, and that set is DERIVED as the managed servers minus the "
                "control plane -- see _identity_bound_crew_servers. Gateway "
                "broker stubs are the exceptions, since gatewayd verifies their "
                "caller and supplies it per call: a granted dashboard stub, and any "
                "other caller-aware Crew server's stub only in its exact shape bound "
                "to this session's stub token (is_session_bound_crew_stub). The array and "
                "the withhold set come from ONE parse of the spec "
                "(session_mcp_projection), so a narrowing that lands between two "
                "reads of a user-writable file cannot leave a narrowed server "
                "mounted un-narrowed. Unlike claude this array is NOT conditional on Crew "
                "owning a permission file: codex's routing is `Routing.SESSION_CONFIG`, "
                "a mechanism in tool_gate.ENFORCED_ROUTINGS, so a session "
                "that cannot arm mode=read-only is refused before its first prompt "
                "rather than running unasked",
            ),
            Concern.TOOL_ALLOWLIST: Ruling(
                _D.TRANSLATED,
                "`tools` is not sent; it is applied during translation as the "
                "allowlist deciding which servers enter the array, so a server the "
                "spec declares but never references is not mounted here either -- "
                "kiro-cli parity. It carries the same residual claude has: an "
                "`@server/tool` grant narrows to one tool on kiro-cli but mounts "
                "the whole server here, because the tool set is not knowable "
                "without connecting",
            ),
            Concern.DENIED_TOOLS: Ruling(
                _D.TRANSLATED,
                "the restriction is honoured by CREW'S RELAY in front of the server, and at "
                "the approval request. codex-rs has "
                "per-server tool narrowing (McpServerConfig.disabled_tools) but "
                "codex-acp's build_session_config hardcodes it to None for a "
                "client-provided server, so the ACP element has no slot it can ride "
                "in -- and claude's answer, re-applying it as permissions.deny, needs "
                "a settings file codex does not have. So the narrowed server is started "
                "through acp.mcp_tool_relay (SessionProjection.hidden_tools), which "
                "leaves the tool out of every tools/list answer and answers a call that "
                "names it. Every switched-off pair is ALSO refused by the client when "
                "codex asks permission for it (AcpClient._deny_spec_disabled_tool, on "
                "the (server, tool) pairs codex_projection derives from the same parse -- "
                "read from the spec AND the global settings file, the only place the "
                "dashboard's tool-off action writes them for a managed server). For Crew's "
                "own CONTROL PLANE that refusal is the whole of it, and it is complete "
                "there because its tools "
                "carry no annotations and codex prompts for every un-annotated MCP "
                "call under mode=read-only (codex-rs requires_mcp_tool_approval); "
                "it is NOT complete for a third-party server, whose readOnlyHint "
                "tools codex approves internally without asking, which is why "
                "those go through the relay. `disabled` "
                "needs nothing here -- build_agent_config strips a disabled server's "
                "@alias from `tools`, and the allowlist mounts nothing `tools` does "
                "not name",
            ),
            Concern.AUTO_APPROVE: Ruling(
                _D.WITHHELD,
                "codex's nearest equivalents -- McpServerConfig's "
                "`default_tools_approval_mode` and a trusted entry in the "
                "operator's own config.toml -- both pre-approve the call INSIDE "
                "codex, which then never sends session/request_permission. That "
                "would skip Crew's permission gate, its governance ceiling and its "
                "SEL audit, and this is the harness whose asking is the reason it "
                "is offered at all. Every MCP call must reach the host gate",
            ),
            Concern.MODEL: Ruling(
                _D.DELIVERED,
                "not through this mirror: codex is in "
                "ACP_BACKENDS_MODEL_VIA_CONFIG_OPTION, so the resolved model is "
                "pushed with session/set_config_option('model', ...) after "
                "session/new. Named here rather than left out so a reader does not "
                "read this mirror's silence as the model being dropped",
            ),
            Concern.MODEL_ALLOWLIST: Ruling(
                _D.WITHHELD,
                "the direction is reversed on this backend: codex-acp advertises "
                "its own model list as a session/new configOptions select, and that "
                "list is the ONLY source of ids set_config_option accepts -- the "
                "static registry has no codex provider, and kiro's catalog names "
                "models codex refuses with a bare -32602. So Crew CAPTURES the "
                "advertised set into the `codex` registry namespace "
                "(ACP_BACKENDS_ADVERTISED_MODEL_SELECTION) instead of sending one. "
                "Projecting the spec's availableModels here would offer ids that "
                "kill the session",
            ),
            Concern.PERMISSION_MODE: Ruling(
                _D.WITHHELD,
                "codex-acp has a `mode` selector and Crew writes it -- but it "
                "writes the FIXED value tool_gate demands (mode=read-only), not the "
                "mode the spec asked for. Honouring a spec-requested mode would let "
                "an agent file widen a codex session past the one boundary that "
                "makes this harness offerable, and the assertion is per session "
                "rather than seeded to a file precisely so nothing can inherit a "
                "looser one. A deliberate override, not a dropped setting",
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
                "codex-acp's build_session_config carries no hooks field, so the "
                "harness never sees the spec's hooks block; Crew's turn loop fires "
                "its postToolUse, userPromptSubmit, agentSpawn and stop hooks "
                "instead (agent_sdk/spec_hooks.py, "
                "ACP_BACKENDS_CREW_FIRES_SPEC_OBSERVER_HOOKS). Their matchers meet a "
                "call through codex's row in acp/harness_tool_names.py "
                "(CODEX_TOOL_IDS_BY_KIRO_TOOL), read off what codex-acp writes and "
                "never off the title, so a command is execute_bash and a file change "
                "fs_write; a postToolUse matcher for a built-in outside that row "
                "(grep, glob, web_fetch, use_subagent, code) meets no codex call and "
                "a new session gets a notice naming it. preToolUse is the gap: under "
                "read-only, codex runs reads and sandboxed commands without a "
                "permission request, so a Crew-fired gating hook would be skipped on "
                "those, and a new session whose spec has one gets a notice. codex "
                "runs hooks natively (codex-rs app-server-protocol ships "
                "HookEventName, ConfiguredHookMatcherGroup and hooks/list) from its "
                "own config layers only. Crew's OWN hooks (hooks.py, fired on ACP "
                "tool events) are unaffected",
                channel="a hooks field on the codex-acp session/new element set, or "
                "a Crew-owned CODEX_HOME overlay under create-or-decline -- Crew "
                "writes no codex file today, which is why this needs a decision "
                "rather than a writer",
            ),
            Concern.TOOLS_SETTINGS: Ruling(
                _D.NO_CHANNEL,
                "kiro-cli's per-tool settings (shell denyByDefault and allowedCommands, the "
                "write allowlist, deniedPaths, web_fetch.blocked) have no field on codex-acp's "
                "session/new and Crew writes no codex file, and Crew feeds this session's "
                "permission requests no spec allowlist, so the field is applied nowhere. Its "
                "subagent.availableAgents is the exception: Crew's spawn gate reads it from the "
                "parent's spec on every backend (subagent_parts/agent_policy.py), so no notice "
                "names it. A new chat session whose spec sets it gets one notice naming what of "
                "it goes unapplied (dashboard/chat_turn/turn_spec_hooks.py)",
                channel=TOOLS_SETTINGS_GATE_CHANNEL,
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
        """The wire face: the ``mcpServers`` array for this codex session.

        ``permission_surface_owned`` is accepted and IGNORED (it arrives in
        ``kwargs``), which is the documented behaviour for a mirror outside
        claude's class. The flag exists because claude's permission surface is a
        file Crew may not own, so a pre-approved tool there never sends
        ``session/request_permission`` and Crew's gate never fires. Codex has no
        such file in play: its routing is asserted per session over
        ``session/set_config_option`` and is a mechanism in
        ``tool_gate.ENFORCED_ROUTINGS``, so a session that cannot arm
        ``mode=read-only`` is REFUSED rather than run. Failing closed on the flag
        here would withhold every Crew tool from every codex session on the
        strength of a condition that does not describe this backend.

        ``session_key`` and ``channel_id`` are the caller's, because a mirror
        cannot discover them, and they are not decoration: a codex stdio child
        starts from ``env_clear()`` plus an allowlist, so without them Crew's own
        control plane comes up with no session to act on, and the out-of-band
        session-directive path (``directive_queue``) -- the one that
        carries ``monitor_start`` and friends on a backend emitting no
        ``_meta.kiro`` -- has nothing to claim against.

        ``work_dir`` is the session's project checkout and is required for
        CORRECTNESS, not convenience: kiro-cli resolves ``--agent`` against
        ``<work_dir>/.kiro/agents`` as well as the user level, so omitting it makes
        a project-only agent read as "no spec" and drops the ``tools`` allowlist
        that spec declared.

        ``stub_elements`` are the shared gateway's broker stubs for this session,
        which the caller holds (it owns the overlay) and this mirror places, so the
        withhold rule covers both halves of the array -- see :func:`codex_projection`.

        Blocking -- it reads the agent spec. The caller warms this on the codex
        spawn path and serves the shared ``session/new`` call site from that cache
        (H13). The client calls :meth:`session_projection`, which also carries the
        deny set derived on the same parse; this method IS that projection's
        ``params``, so the two faces cannot drift.
        """
        stubs = kwargs.get("stub_elements") or ()
        return self.session_projection(
            agent,
            stub_server_names=stub_server_names,
            stub_elements=stubs if isinstance(stubs, (list, tuple)) else (),
            work_dir=work_dir,
            session_key=session_key,
            channel_id=channel_id,
            session_token=session_token,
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
        """The structured face: :func:`codex_projection`, with ``kwargs`` ignored as
        :meth:`session_params` documents (``permission_surface_owned`` arrives there)."""
        del kwargs
        return codex_projection(
            agent,
            stub_server_names=stub_server_names,
            stub_elements=stub_elements,
            work_dir=work_dir,
            session_key=session_key,
            channel_id=channel_id,
            session_token=session_token,
            session_control_mounted=session_control_mounted,
        )
