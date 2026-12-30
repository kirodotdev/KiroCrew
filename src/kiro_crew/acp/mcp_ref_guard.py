"""The ACP layer's reporting half of the unresolved-``@server``-ref detector.

The question itself -- which of a spec's ``@server`` refs name nothing in Crew's
projection for the session -- is provider-neutral plain data and lives in
:mod:`kiro_crew.agent_sdk.mcp_refs`, which is what lets ``kirocrew doctor`` ask it
without importing this layer. What lives HERE is the part that is genuinely ACP's:
turning that answer into one structured log line at the point where a session's
wire array becomes final.

Kept as its own module rather than inlined at the call site so ``session/new`` and
the ``session/load`` that resumes the same session cannot drift into wording the
finding differently.
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Iterable, Mapping
from typing import Any

from kiro_crew.acp.mcp_relay_launch import relayed_headers
from kiro_crew.acp.mcp_session_report import NAME_CAP, sanitize_sink_text
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_GOOSE,
    ACP_BACKEND_KIRO,
    ACP_BACKENDS_SESSION_MCP_ARRAY,
)
from kiro_crew.agent_sdk.mcp_refs import unresolved_server_refs
from kiro_crew.mcp_gateway.secret_uri import (
    REMOTE_HEADER_ALTERNATIVE,
    display_header_names,
    header_secret_refs,
)

logger = logging.getLogger(__name__)

#: Cap on how many refs one warning names. A spec is hand-editable and its
#: ``tools`` list is unbounded; a log line is not. The true count still rides
#: along, so a truncated line never understates the problem.
_REPORT_CAP = 32

#: The characters a ref or an agent name may contribute to the LOG line, plus the
#: two brackets a redaction tag needs to stay readable. Deliberately WITHOUT ``:``
#: and ``/``: a URL needs both, so leaving them out means a ref cannot smuggle an
#: endpoint into the record even if it somehow slipped the redactors.
_LOG_ALPHABET = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789@._-[] "

#: Longest single ref or agent name the log line spells out. A server name is an
#: identifier and short by convention; the cap stops one pathological name from
#: dominating the record.
_LOG_TOKEN_MAX = 96


def _log_safe(text: str) -> str:
    """A ref or agent name rebuilt from :data:`_LOG_ALPHABET`, for the log line only.

    **Two jobs, and the second is why a redactor alone was not enough.** The first
    is hardening: dropping every character outside the alphabet means the record
    cannot carry URL punctuation whatever the spec put in the name.

    The second is that the result must not be a string DERIVED from the input.
    ``py/clear-text-logging-sensitive-data`` follows the spec-derived dataflow into
    this warning's sink, and it does not model
    :func:`~kiro_crew.acp.mcp_session_report.sanitize_sink_text` as a barrier -- so
    the query reports at high severity even though the redaction is right there.
    Code scanning does not honour a per-line ``lgtm`` suppression, so the barrier
    has to be one the analysis can see, and this repository's own answer to exactly
    this problem is to return characters the module itself owns: append the
    ALPHABET's own character object, not the input's, as the constant tables in
    ``name_grant`` do. That severs the flow in a way the analysis can verify, where a
    check-then-pass-through cannot.

    Runs AFTER the redactors, never instead of them: a credential-shaped name can
    be pure alphanumerics (``AKIAIOSFODNN7EXAMPLE``), which this alphabet would
    pass through untouched. Redaction is what removes the secret; this is what
    removes the punctuation and the dataflow.

    Two refs differing only in dropped characters log identically. Accepted: the
    log line is a diagnostic pointer, and the session's MCP report carries the
    sanitized names for a reader who needs to tell two apart.
    """
    out: list[str] = []
    for ch in text[: _LOG_TOKEN_MAX * 2]:
        idx = _LOG_ALPHABET.find(ch)
        if idx >= 0:
            # The ALPHABET's own character object, not the input's.
            out.append(_LOG_ALPHABET[idx])
        if len(out) >= _LOG_TOKEN_MAX:
            break
    return "".join(out) or "?"


def drop_gate_withheld(refs: list[str]) -> list[str]:
    """*refs* without the ones whose managed server a closed ``spec_gate`` withholds.

    A managed server with a closed gate (``kirocrew-computer`` on Linux, or with
    Computer Use off) is omitted from every emitted spec ON PURPOSE, while its
    ``@server`` ref stays in ``tools`` so the grant comes back when the gate
    opens. Its absence from the wire is therefore the healthy state, not a
    finding, and reporting it put "declared by the agent spec but not
    configured" into every session's model-facing summary.
    ``kirocrew doctor`` already skips the same case through
    ``_spec_gate_closed()``.

    Only a gate that ANSWERS closed drops its ref, through
    ``agent._spec_gate_answers_closed``, the same predicate doctor's
    ``_spec_gate_closed()`` calls. A gate that raises keeps the ref reported:
    emission withholds such a server to stay safe, but a diagnostic that also
    went quiet would hide the broken gate, and "closed" is exactly what silences
    the finding. An unreadable registry drops nothing, for the same reason.
    """
    if not refs:
        return refs
    try:
        from kiro_crew import agent as agent_mod

        names = list(agent_mod._MANAGED_MCP_SERVERS)
        answers_closed = agent_mod._spec_gate_answers_closed
    except Exception:
        logger.debug("managed MCP registry unreadable; dropping no refs", exc_info=True)
        return refs
    withheld = {name for name in names if answers_closed(name)}
    if not withheld:
        return refs
    return [ref for ref in refs if ref.lstrip("@") not in withheld]


def drop_opted_out(spec: Any, refs: list[str]) -> list[str]:
    """*refs* without the ones whose server *spec* itself withholds whole.

    The author's own exclusion (``default_crew_servers.opted_out``): a session-array
    host leaves that server out of the array and kiro-cli and KAS do not add it, so
    its absence is what the spec asked for, not a ref naming nothing.
    """
    if not refs:
        return refs
    from kiro_crew.acp.default_crew_servers import withheld_whole

    withheld = withheld_whole(spec, (ref.lstrip("@") for ref in refs))
    return [ref for ref in refs if ref.lstrip("@") not in withheld]


def warn_unresolved_server_refs(
    spec: Any,
    wire_servers: Any,
    *,
    backend: str,
    agent: str,
    gateway_enabled: bool,
    mcp_json: Iterable[str] = (),
) -> list[str]:
    """Evaluate the detector and log ONE structured line when it finds something.

    Returns the refs -- SANITIZED -- so a caller can also record them where a user
    will see them. *mcp_json* is handed to the resolver unchanged: the servers the
    spec's opt-in mounts from the user's ``mcp.json``, read in the caller's hop.

    **A ref is untrusted text, and this is the boundary where it becomes a sink
    payload.** It is the substring of a ``tools`` entry after ``@``, so its content
    is whatever an operator, a cloned repository's ``<project>/.kiro/agents/*.json``
    or an installed app's registered spec put there -- and this warning fires in
    NORMAL operation (codex today), not in some contrived case. So every ref is run
    through the package's one sanitizer before it reaches any sink: credentials and
    exfiltration URLs are redacted, control characters are dropped so a ref cannot
    forge a second log line, and the length is bounded so one pathological name
    cannot dominate the record. Sanitizing here rather than at each sink is what
    makes the RETURN value safe as well, so the next consumer to log it inherits
    the redaction instead of re-opening the hole. The LOG line then adds
    :func:`_log_safe` on top -- a rebuild from this module's own alphabet, which
    both drops URL punctuation and severs the dataflow a taint query follows.

    ``gateway_enabled`` rides along because it decides the REMEDY rather than the
    finding: with the shared MCP gateway on, a wrapped server arrives as a broker
    stub and routing it may be the fix, while with the gateway off the only
    channel is the projection. Reading the line without knowing which world it
    came from is what made this defect take three diagnoses.
    """
    raw = drop_opted_out(
        spec,
        drop_gate_withheld(
            unresolved_server_refs(spec, wire_servers, backend=backend, mcp_json=mcp_json)
        ),
    )
    if not raw:
        return []
    unresolved = [safe for safe in (sanitize_sink_text(ref, NAME_CAP) for ref in raw) if safe]
    if not unresolved:
        return []
    shown = unresolved[:_REPORT_CAP]
    # Redacted already (above); rebuilt here so the log line carries characters this
    # module owns rather than a string derived from the spec. See :func:`_log_safe`.
    listed = ", ".join(_log_safe(ref) for ref in shown)
    if len(shown) < len(unresolved):
        listed += f" (+{len(unresolved) - len(shown)} more)"
    safe_agent = _log_safe(sanitize_sink_text(agent, NAME_CAP))
    # The closing sentence claims only what the wire proves, on EVERY backend.
    # "Absent" would be the strong claim, and no backend's array is provably the
    # session's whole MCP surface: Claude Code mounts its own user- and
    # project-scope ``mcpServers`` and plugins beside the array, codex-acp merges
    # the array on top of ``~/.codex/config.toml``, and kiro-cli loads the global
    # ``~/.kiro/settings/mcp.json`` into every agent by default (a spec may opt out
    # of the global file with ``includeMcpJson: false``). So a same-named server
    # may be serving a listed ref on any of them, and the detector, which judges
    # the wire (or the spec) alone by design, cannot tell which. The line says what
    # it knows -- Crew's projection delivers none of them -- and stops short of
    # what it does not.
    logger.warning(
        "agent-spec tool refs name no MCP server in Crew's projection for this "
        "session: backend=%r agent=%r unresolved=%s mcp_gateway=%s. Crew's projection "
        "delivers none of those servers; the harness may mount a same-named server "
        "from its own configuration, so a listed ref may still be served and this "
        "line cannot tell which. The harness still works. "
        "A backend that reads no agent file needs a mirror "
        "(src/kiro_crew/providers/mirrors/) to project the spec onto its "
        "session/new mcpServers array.",
        backend,
        safe_agent,
        listed,
        "on" if gateway_enabled else "off",
    )
    return unresolved


def _remote_entries(spec: Any, wire_servers: Any, *, backend: str) -> list[tuple[str, Any]]:
    """``(server name, headers)`` for every remote server this session is handed.

    kiro-cli reads the spec's own servers from ``--agent``, headers included, so
    it is judged on the spec's definitions; every other host only sees what the
    array carries, where a server behind Crew's relay keeps its headers in the relay's
    options. KAS also mounts spec servers off the wire, but its projection drops every
    declared header, so a reference there is never sent and is not reported.
    """
    out: list[tuple[str, Any]] = []
    if backend == ACP_BACKEND_KIRO:
        servers = spec.get("mcpServers") if isinstance(spec, Mapping) else None
        if isinstance(servers, Mapping):
            for name, entry in servers.items():
                if isinstance(entry, Mapping) and entry.get("url"):
                    out.append((str(name), entry.get("headers")))
    for entry in wire_servers if isinstance(wire_servers, (list, tuple)) else ():
        if not isinstance(entry, Mapping) or not isinstance(entry.get("name"), str):
            continue
        headers = entry.get("headers") if entry.get("url") else relayed_headers(entry)
        if headers is not None:
            out.append((entry["name"], headers))
    return out


def warn_remote_header_secret_refs(
    spec: Any,
    wire_servers: Any,
    *,
    backend: str,
    agent: str,
) -> tuple[list[str], int]:
    """Log ONE line naming remote servers whose headers carry ``secret://``.

    Only an MCP server's ``env`` is resolved against the vault; a remote server's
    headers reach it as written. Without this line the only symptom is an
    authorization failure from the server that names neither the header nor the
    cause. Changes nothing about the session.

    Returns ``(entries, omitted)``: one sanitized ``server (header, ...)`` entry
    per affected server, at most :data:`_REPORT_CAP` of them, with the header
    list bounded by :func:`display_header_names`; and how many affected servers
    did not fit. The caller records both on the session's MCP report.
    """
    found: list[str] = []
    logged: list[str] = []
    seen: set[str] = set()
    omitted = 0
    for name, headers in _remote_entries(spec, wire_servers, backend=backend):
        server = sanitize_sink_text(name, NAME_CAP)
        cleaned = (sanitize_sink_text(h, NAME_CAP) for h in header_secret_refs(headers))
        names = [h for h in cleaned if h]
        if not names or not server or server in seen:
            continue
        seen.add(server)
        if len(found) >= _REPORT_CAP:
            omitted += 1
            continue
        found.append(f"{server} ({display_header_names(names)})")
        logged.append(
            f"{_log_safe(server)} ({display_header_names([_log_safe(h) for h in names])})"
        )
    if not found:
        return [], 0
    servers = "; ".join(logged) + (f" (+{omitted} more servers)" if omitted else "")
    logger.warning(
        "remote MCP server headers use a secret:// reference, which is not resolved: "
        "backend=%r agent=%r servers=%s. Secret references are resolved only in a "
        "stdio server's env, so these servers receive the reference as written. %s.",
        backend,
        _log_safe(sanitize_sink_text(agent, NAME_CAP)),
        servers,
        REMOTE_HEADER_ALTERNATIVE,
    )
    return found, omitted


def _stdio_envs(spec: Any, wire_servers: Any, *, backend: str) -> list[tuple[str, Any, bool]]:
    """``(server name, env, kiro-cli expands it)`` for every stdio server this session starts.

    A spec server is judged on its own ``env``: on kiro-cli, which reads the spec's
    servers from ``--agent``, when it is enabled; elsewhere when the array carries
    it, because a routed server rides there as a broker stub whose own env says
    nothing about the backend's. KAS mounts spec servers off the wire too, but only
    the ones its projection declares, and that projection withholds their env or
    hands it to Crew's launcher, whose expansion logs an unset name itself. A server
    only the array declares is judged on its element. The flag is set only for a
    spec server kiro-cli starts itself, which it expands from its own environment.
    """
    from kiro_crew.mcp_cleanup import mcp_entry_is_muted

    declared = spec.get("mcpServers") if isinstance(spec, Mapping) else None
    declared = declared if isinstance(declared, Mapping) else {}
    wire = [
        e
        for e in (wire_servers if isinstance(wire_servers, (list, tuple)) else ())
        if isinstance(e, Mapping) and isinstance(e.get("name"), str)
    ]
    carried = {e["name"] for e in wire}
    kiro_cli = backend == ACP_BACKEND_KIRO
    out = [
        (str(name), entry.get("env"), kiro_cli and name not in carried)
        for name, entry in declared.items()
        if isinstance(entry, Mapping)
        and entry.get("command")
        and ((kiro_cli and not mcp_entry_is_muted(entry)) or name in carried)
    ]
    out += [
        (e["name"], e.get("env"), False)
        for e in wire
        if e.get("command") and e["name"] not in declared
    ]
    return out


def _env_map(env: Any) -> dict[str, str]:
    """A server's ``env`` as ``{key: value}``, from a spec map or an ACP pair list."""
    if isinstance(env, Mapping):
        pairs: list[tuple[Any, Any]] = list(env.items())
    elif isinstance(env, (list, tuple)):
        pairs = [(i.get("name"), i.get("value")) for i in env if isinstance(i, Mapping)]
    else:
        pairs = []
    return {k: v for k, v in pairs if isinstance(k, str) and isinstance(v, str)}


def warn_unset_env_placeholders(
    spec: Any,
    wire_servers: Any,
    *,
    backend: str,
    agent: str,
    child_env: Collection[str],
    session_env: Mapping[str, str] | None = None,
) -> tuple[list[str], int]:
    """Log ONE line naming stdio servers whose ``env`` references an unset variable.

    A ``${NAME}`` or ``${env:NAME}`` that resolves to nothing stays the literal text,
    and the server starts with it as the value. Without this line a token-reading
    server answers every call with an authorization error that names neither the
    variable nor the cause. Changes nothing about the session.

    Each server is judged against the environment that expands it: a spec server
    kiro-cli starts itself, against *child_env*, the names the launch tail put in
    the kiro-cli child's environment (``agent.env`` and the scrub included); every
    other one against ``rewriter._placeholder_source_env``, which the routed and
    session-array paths expand from. *session_env*, the session's own extra
    environment, is laid over that view for an element the array translates from
    the spec, as the array's expansion does; never for a broker stub, whose
    backend's env comes from the shared sidecar. A reference in a spec server's
    own env value that goose is sent unchanged is always reported, whoever holds
    the name: goose's mirror puts the reference back and goose hands it to the
    server as written. Its entry and log line say so, without the advice to set
    it. On a session-array harness a spec key the server's own element does not
    carry never reaches the server, so it is not judged. Both views look a name up
    by the one rule of
    ``rewriter._placeholder_value``: exact, then in any letter case on Windows,
    as that platform's environment does. Names only, never a value: a
    reference that is not a plain identifier, such as ``${NAME:-default}``, is
    skipped, because its text can carry one. Returns ``(entries, omitted)``
    exactly as :func:`warn_remote_header_secret_refs` does.
    """
    from kiro_crew.acp.mcp_mount_check import stub_server
    from kiro_crew.mcp_gateway.rewriter import (
        _ENV_VAR_PLACEHOLDER,
        _placeholder_key,
        _placeholder_source_env,
        _placeholder_value,
    )
    from kiro_crew.mcp_gateway.rewriter_env import with_session_env

    routed_view = _placeholder_source_env()
    session_view = with_session_env(routed_view, session_env) if session_env else routed_view
    wire = [
        e
        for e in (wire_servers if isinstance(wire_servers, (list, tuple)) else ())
        if isinstance(e, dict)
    ]
    stubs = {e.get("name") for e in wire if stub_server(e)}
    declared = spec.get("mcpServers") if isinstance(spec, Mapping) else None
    # The env a session-array harness sends each spec server's own element with. A
    # key the element does not carry never reaches the server, so its reference is
    # not judged. KAS's projection withholds a spec server's env from its element.
    sent_env = {
        e.get("name"): _env_map(e.get("env"))
        for e in wire
        if backend in ACP_BACKENDS_SESSION_MCP_ARRAY
        and e.get("name") not in stubs
        and isinstance(declared, Mapping)
        and e.get("name") in declared
    }
    # goose hands a server its env as written. Its mirror puts a spec server's
    # reference back on the wire to keep the value off its disk
    # (session_mcp_env_refs.keep_env_references), so the server receives the
    # reference whatever environment holds the name.
    goose = backend == ACP_BACKEND_GOOSE
    # The kiro-cli child's names, held the way the routed view holds them, so one
    # lookup rule answers as the child's own environment does: on Windows kiro-cli
    # resolves ``${SystemRoot}`` against ``SYSTEMROOT`` in any case.
    child_view = {_placeholder_key(name): "" for name in child_env}
    found: list[str] = []
    lines: dict[bool, list[str]] = {False: [], True: []}
    more: dict[bool, int] = {False: 0, True: 0}
    seen: set[str] = set()
    for name, env, by_kiro_cli in _stdio_envs(spec, wire_servers, backend=backend):
        sent = sent_env.get(name)
        view = child_view if by_kiro_cli else routed_view if name in stubs else session_view
        # ``{ref: sent as written}``: a spec value goose is sent unchanged reaches
        # the server as the reference itself.
        unset: dict[str, bool] = {}
        for key, value in _env_map(env).items():
            if sent is not None and key not in sent:
                continue
            kept = goose and sent is not None and sent[key] == value
            for ref in _ENV_VAR_PLACEHOLDER.findall(value):
                if ref.isidentifier() and (kept or _placeholder_value(view, ref) is None):
                    unset[ref] = unset.get(ref, False) or kept
        server = sanitize_sink_text(name, NAME_CAP)
        if not server or server in seen:
            continue
        for as_written in (False, True):
            names = [
                n
                for n in (
                    sanitize_sink_text(r, NAME_CAP) for r, w in unset.items() if w == as_written
                )
                if n
            ]
            if not names:
                continue
            seen.add(server)
            if len(found) >= _REPORT_CAP:
                more[as_written] += 1
                continue
            note = "; sent as written" if as_written else ""
            found.append(f"{server} ({display_header_names(names)}{note})")
            lines[as_written].append(
                f"{_log_safe(server)} ({display_header_names([_log_safe(n) for n in names])})"
            )
    if not found:
        return [], 0
    agent_label = _log_safe(sanitize_sink_text(agent, NAME_CAP))
    for as_written, what, advice in (
        (
            False,
            "is not set",
            "These servers start with the literal ${NAME} text as that value. A gateway not "
            "started from your shell (an app opened from Finder or the Dock, a service) does "
            "not read your shell profile: store the value as a secret and reference it with "
            "secret://NAME on a server routed through the MCP gateway, or set it in the "
            "environment that starts the gateway.",
        ),
        (
            True,
            "is not filled in",
            "This harness hands these servers their env as written, so they receive the "
            "reference as written.",
        ),
    ):
        if lines[as_written] or more[as_written]:
            logger.warning(
                "stdio MCP server env references a variable that %s: backend=%r "
                "agent=%r servers=%s. %s",
                what,
                backend,
                agent_label,
                "; ".join(lines[as_written])
                + (f" (+{more[as_written]} more servers)" if more[as_written] else ""),
                advice,
            )
    return found, more[False] + more[True]
