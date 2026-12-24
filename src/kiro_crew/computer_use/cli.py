"""``kirocrew computer`` — human-facing computer-use diagnostics and a debug driver.

Three subcommands:

* ``doctor [--json]`` — platform support, the keystone primary enable, and the
  ADVISORY macOS permission probe, plus on a Linux computer with no desktop session
  the private desktop's setting and missing programs. ``--json`` is the machine form
  the dashboard shells out for its Settings permission rows, which is how the native
  accessibility probe stays OUT of the gateway process: a ctypes fault in a
  short-lived subprocess costs one diagnostic, while the same fault in-gateway
  would take down every session, the cron scheduler, the Slack socket and every
  dashboard websocket at once.
* ``apps`` — the on-screen application list, so a user can see the names and
  bundle ids the agent will match against.
* ``call`` — run ONE computer-use tool, or a JSON array of them **in a single
  process**, against the same dispatch chokepoint the agent uses. See below.

Deliberately NO ``kirocrew computer state <app>``. That would be a second,
CLI-shaped spelling of an LLM-facing capability, and the MCP-first rule requires
an LLM-facing capability to be an MCP tool (it is: ``computer_get_state``).
``doctor`` is a permission diagnostic rather than a capability, and ``apps`` has
its MCP twin (``computer_list_apps``), so neither brushes the rule.

**Why ``call`` does not brush the MCP-first rule either.** It is not a new
capability and it adds no tool: it is a *harness* over the existing tools, for a
human reproducing a failure at a terminal. The rule exists so the model gets a
structured tool rather than being told to shell out — and the model already has
every one of them as an MCP tool. ``call`` deliberately has no MCP twin, because a tool that
runs other tools would let a model launder a per-call gate decision through one
approved invocation.

**``call`` is fully gated, and that is the point of routing it through
``tools.dispatch_tool`` rather than reaching into ``service``.** Every call goes
through the same ordered chokepoint as an agent call: the fail-closed keystone
primary enable, the audit-only ``gate.require_computer_use``, the built-in app
denylist, index freshness, the secure-target refusals, and the observation
ceiling. So this command cannot see or do anything the agent could
not, which is exactly what makes it a faithful reproduction tool. Two
consequences worth stating rather than discovering:

* the session key is the attended CLI surface (:data:`_CLI_SESSION_KEY`) — a real
  surface the gate accepts, not a bypass sentinel;
* ``approval_recorded`` is left at ``False``. There is no approval ceiling for
  it to satisfy, so the flag changes no outcome — but it is still
  never minted here, because doing so would be the CLI asserting a prompt that
  nobody answered on this leg (asserted by an AST test over the whole package).

**Why a whole array in one process.** ``element_index`` values only mean anything
relative to the ``computer_get_state`` that produced them, and the cache that
holds that mapping (``index.SnapshotIndex``, reached via the shared service
singleton) is per-process with a 90s TTL. Two ``kirocrew computer call``
invocations therefore cannot share indices at all — the second would refuse with
"no state for …". ``--calls`` exists so a snapshot-then-act sequence is
reproducible from one command line, which is the shape the reference
implementation's ``call --calls`` has for the same reason. ``--calls-file`` reads
the same array from a file (``-`` is standard input), for a shell whose argument
quoting does not pass the JSON through intact, as on Windows.

Hand-rolled dispatch mirroring ``browser/cli.py`` rather than argparse
subparsers: the command surface is two words plus free-form arguments, and the
parent CLI already forwards ``REMAINDER``.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from typing import Any, Mapping

from kiro_crew.agent_files import AGENT_FILENAME
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_CODEX,
    ACP_BACKEND_OPENCODE,
    POLICY_ID_BY_BACKEND,
)
from kiro_crew.agent_sdk.drivers import acp as acp_driver
from kiro_crew.computer_use import enable_state, service, tools
from kiro_crew.computer_use.backend import platform_id_for_current_os
from kiro_crew.computer_use.policy import blocked_app_categories
from kiro_crew.computer_use.responsible import (
    KEY_KIND,
    KEY_NAME,
    KEY_RESPONSIBLE,
    KIND_OTHER_APP,
    KIND_PROGRAM,
    KIND_SELF,
    KIND_TERMINAL,
    KIND_THIS_APP,
    ResponsibleApp,
)
from kiro_crew.computer_use.types import (
    ERROR_PREFIX,
    PERMISSION_UNKNOWN,
    PLATFORM_LINUX,
    PLATFORM_MACOS,
    STATE_KEY_ENABLED,
    TOOL_LIST_APPS,
)
from kiro_crew.config import KiroCrewConfig
from kiro_crew.terminal_safe import strip_control_characters

logger = logging.getLogger(__name__)

# Exit codes. ``doctor`` reports a real status, so a script can gate on it; the
# JSON form always exits 0 because its consumer reads the body.
_EXIT_OK = 0
_EXIT_PROBLEM = 1

# The surface identity ``call`` presents to the gate. ``cli_chat`` is the repo's
# existing key for "a human at a terminal" — ``sel._infer_source`` maps it to the
# ``cli`` surface, so the SEL audit record attributes the call correctly. Reusing it
# (rather than minting a private key) is what keeps the audit trail readable and lets
# an operator profile bound to the CLI surface govern this command too.
#
# It is NOT an authorization input: there is no unattended-surface refusal to
# avoid. ``computer_use.gate`` has no ``UNATTENDED_SURFACES`` /
# ``UNATTENDED_KEY_PREFIXES`` — the only ``_UNATTENDED_SURFACES`` in the tree is
# ``platform/governance_profiles.py``'s, which selects a PROFILE and carries no
# computer-use rule.
_CLI_SESSION_KEY = "cli_chat"

# The managed MCP server that carries the computer-use tools
# (``mcp_computer.SERVER_NAME``, spelled here because importing that module loads the
# MCP server itself), and the default agent whose spec a stock chat runs.
_COMPUTER_SERVER = "kirocrew-computer"
_DEFAULT_AGENT = AGENT_FILENAME.removesuffix(".json")

# The backends where routing ``kirocrew-computer`` through the MCP gateway is a
# remedy: their projection admits the gateway's broker stub for this server
# (``providers.mirrors.crew_stubs.is_session_bound_crew_stub``), codex directly and
# opencode through ``opencode.admitted_stub_servers``. The other single-binary
# harnesses withhold it.
_ROUTABLE_BACKENDS: frozenset[str] = frozenset({ACP_BACKEND_CODEX, ACP_BACKEND_OPENCODE})


def _routes_computer(backend: str) -> bool:
    """Whether a routed ``kirocrew-computer`` reaches *backend*'s chats right now.

    opencode admits the stub only while the ``mcp`` scope is ungoverned.
    """
    if backend == ACP_BACKEND_CODEX:
        return True
    if backend == ACP_BACKEND_OPENCODE:
        from kiro_crew.agent_sdk.array_withheld import opencode_admitted_stub_servers

        return _COMPUTER_SERVER in opencode_admitted_stub_servers()
    return False


# The report key ``doctor`` adds when the configured chat backend will not load the
# computer-use tools. Absent when it will, so a healthy report is unchanged.
REPORT_KEY_WITHHELD_ON_BACKEND = "withheld_on_backend"

#: ``responsible.subject`` in ``doctor --json``: whose responsible app was read. The
#: running gateway's when one holds the lock, else this command's own.
KEY_SUBJECT = "subject"
SUBJECT_GATEWAY = "gateway"
SUBJECT_COMMAND = "command"

# The "Grant to:" line, rendered from the responsible app's kind. English lives here
# only: the HTTP payload carries the kind and the Settings page has its own catalog.
_GRANT_TO_BY_KIND: dict[str, str] = {
    KIND_THIS_APP: "{name}, the app that started Kiro Crew",
    KIND_TERMINAL: "{name}, the terminal Kiro Crew was started from",
    KIND_OTHER_APP: "{name}, the app that started Kiro Crew",
    KIND_PROGRAM: "{name}, the program that started Kiro Crew",
}
_SELF_CAUSE = (
    "macOS holds Kiro Crew's own program responsible: it runs as a background "
    "service, or the app that started it quit."
)
_SELF_START = "Start it from the desktop app or a terminal you keep open."
_UNKNOWN_HOLDER = "the app that started Kiro Crew (macOS did not say which)"


def grant_to_line(app: ResponsibleApp) -> str:
    """The doctor's "Grant to:" text for *app*: who holds the grants, in English."""
    template = _GRANT_TO_BY_KIND.get(app.kind)
    if template is not None and app.name:
        return template.format(name=app.name)
    if app.kind == KIND_SELF:
        # Whatever a self answer names is no app to reopen: no app holds the grants.
        return f"{_SELF_CAUSE} {_SELF_START}"
    return _UNKNOWN_HOLDER


def _responsible_reading() -> dict[str, str]:
    """``responsible`` for ``doctor --json``: the gateway's reading, else this command's.

    The grant rows are this command's own, but the grants that matter are the
    gateway's, so the running gateway's pid (from ``gateway.lock``, which names only a
    live holder) is the subject when there is one. Never raises.
    """
    from kiro_crew.computer_use import permissions

    gateway_pid: int | None = None
    try:
        from kiro_crew import gateway_lock
        from kiro_crew.config.loader import config_dir

        gateway_pid = gateway_lock.lock_holder(config_dir()).pid
    except Exception:
        logger.debug("doctor: gateway lock probe failed", exc_info=True)
    subject = SUBJECT_GATEWAY if gateway_pid else SUBJECT_COMMAND
    app = permissions.responsible_app(gateway_pid or os.getpid())
    return {KEY_KIND: app.kind, KEY_NAME: app.name, KEY_SUBJECT: subject}


# The report key ``doctor`` adds on a Linux computer where the private desktop applies:
# its keystone setting, the programs it needs that are missing, and how to install them.
# This process never owns the desktop, so its running state is shown only in Settings.
REPORT_KEY_PRIVATE_DESKTOP = "private_desktop"
TEXT_GATEWAY_OWNS = "The gateway owns the private desktop; its state is in Settings > Computer Use."


def _session_key() -> str:
    """The identity to gate this invocation with — always the attended CLI surface.

    ``cli_chat`` is the repo's existing key for "a human at a terminal"
    (``sel._infer_source`` maps it to the ``cli`` surface). It is used
    unconditionally: no unattended-surface refusal makes this
    decision load-bearing, so there is nothing for a stricter identity
    to buy. The key still matters for the SEL audit trail, which is why this is a
    named surface rather than an empty string.
    """
    return _CLI_SESSION_KEY


# ``--calls`` entry keys. A batch entry is ``{"tool": "...", "args": {...}}``;
# ``args`` is optional so a no-argument tool is ``{"tool": "computer_end_turn"}``.
_CALL_KEY_TOOL = "tool"
_CALL_KEY_ARGS = "args"
_CALL_KEYS: frozenset[str] = frozenset({_CALL_KEY_TOOL, _CALL_KEY_ARGS})

_USAGE = """kirocrew computer — desktop automation (computer use) diagnostics

Commands:
  doctor           Show platform support, whether computer use is enabled, the
                   macOS Accessibility / Screen Recording permission hints, and on
                   Linux with no desktop session the private desktop's setting
  doctor --json    The same report as JSON
  apps             List applications with an on-screen window
  call <tool> [key=value ...]
                   Run one computer-use tool and print its reply
  call --calls '[{"tool": "...", "args": {...}}, ...]'
                   Run several tools in ONE process, so element_index values from
                   an earlier computer_get_state are still valid for later calls
  call --calls-file <path>
                   The same batch read from a file (- reads standard input).
                   Use this on Windows (PowerShell, cmd.exe); the single-quoted
                   --calls form is for POSIX shells (bash, zsh)
  call ... --json  Emit the replies as a JSON array instead of prose
  setup            Show Computer Use's setup state (driver, session, last
                   check) as JSON. Read-only: the check runs in Settings.
                   The session is this shell's own, which can differ from
                   the gateway's

A key=value argument is parsed as JSON when it can be (element_index=3,
screenshot=false, x=120.5) and kept as a plain string otherwise (app=Finder).
Wrap a value with spaces in shell quotes: text='hello there'.

Every call runs through the same gate the agent does — the primary enable, the
app denylist and allowed apps, and the secure-field refusals all apply, so this
cannot reach anything the agent could not.

Computer use is OFF by default and can only be enabled by you, from the
dashboard: Settings -> Computer Use. An agent cannot enable it.
"""


def main() -> None:
    """Console entry point (``kirocrew computer ...``)."""
    run_computer(sys.argv[1:])


def run_computer(args: list[str]) -> None:
    """Entry point for ``kirocrew computer <subcommand>``."""
    if not args:
        print(_USAGE)
        return
    cmd = args[0]
    if cmd in ("-h", "--help", "help"):
        print(_USAGE)
        return
    if cmd == "doctor":
        _cmd_doctor(as_json="--json" in args[1:])
        return
    if cmd == "apps":
        _cmd_apps()
        return
    if cmd == "call":
        _cmd_call(args[1:])
        return
    if cmd == "setup":
        from kiro_crew.computer_use import setup as setup_mod

        print(json.dumps(setup_mod.get_setup_status(), indent=2))
        return
    print(f"Unknown command: {cmd}. Run 'kirocrew computer' for help.", file=sys.stderr)
    sys.exit(_EXIT_PROBLEM)


def _cmd_doctor(*, as_json: bool) -> None:
    """Print the support/enable/permission report."""
    report = build_doctor_report()
    if as_json:
        # Exit 0 regardless: a caller reads the body, and a non-zero exit would
        # make it treat a legitimately-unsupported platform as a probe failure
        # and report "unknown" instead of the real reason.
        print(json.dumps(report, indent=2))
        return

    print(f"Platform:      {report['platform']}")
    if report["supported"] and report["reason"]:
        # Supported with a reason is a setup state (a session with no desktop, or
        # one the driver cannot use): every call refuses with that reason, so a bare
        # "yes" would say the opposite of what the next call does.
        print(f"Supported:     yes, but no call runs until this is fixed: {report['reason']}")
    elif report["supported"]:
        print("Supported:     yes")
    else:
        print(f"Supported:     no — {report['reason']}")
    print(f"Enabled:       {'yes' if report['enabled'] else 'no (Settings -> Computer Use)'}")
    withheld_on = report.get(REPORT_KEY_WITHHELD_ON_BACKEND)
    if withheld_on:
        remedy = (
            f"Route {_COMPUTER_SERVER} in MCP Management and restart, or use the Kiro CLI backend."
            if withheld_on
            in {POLICY_ID_BY_BACKEND[b] for b in _ROUTABLE_BACKENDS if _routes_computer(b)}
            else "Use the Kiro CLI backend."
        )
        print(f"Chat backend:  {withheld_on} chats do not load these tools. {remedy}")
    private = report.get(REPORT_KEY_PRIVATE_DESKTOP)
    if private:
        print()
        print(f"Private desktop: {'on' if private['on'] else 'off'}")
        if private["missing"]:
            print(f"  Missing programs: {', '.join(private['missing'])}")
        if private["install_hint"]:
            print(f"  {private['install_hint']}")
        print(f"  {TEXT_GATEWAY_OWNS}")

    perms = report["permissions"]
    if report["platform"] == "macos":
        print(f"Accessibility: {perms['accessibility']}")
        print(f"Screen record: {perms['screen_recording']}")
        responsible = perms.get(KEY_RESPONSIBLE) or {}
        app = ResponsibleApp(
            kind=str(responsible.get(KEY_KIND, "")), name=str(responsible.get(KEY_NAME, ""))
        )
        print(f"Grant to:      {grant_to_line(app)}")
        # Stated every time, not only on a miss. macOS attributes a TCC grant to
        # the RESPONSIBLE PARENT of the process tree, so a probe reporting
        # "missing" while a full-fidelity capture succeeds is normal — and a user
        # who believes the probe will chase a permission they already have.
        print()
        print(
            "Note: these permission readings are advisory. macOS attributes a\n"
            "grant to the process that launched Kiro Crew, so 'missing' does not\n"
            "always mean unavailable — and computer use is never gated on them."
        )

    if report["blocked_apps"]:
        print()
        print("Always-blocked targets (built in, not configurable):")
        for entry in report["blocked_apps"]:
            print(f"  - {entry['category']}: {entry['reason']}")

    if report["errors"]:
        print()
        for message in report["errors"]:
            print(f"Problem: {message}", file=sys.stderr)
        sys.exit(_EXIT_PROBLEM)
    sys.exit(_EXIT_OK if report["supported"] else _EXIT_PROBLEM)


def build_doctor_report() -> dict:
    """Assemble the doctor report. Never raises.

    Every probe is individually guarded and its failure recorded in ``errors``:
    this function backs ``kirocrew computer doctor``, and it must produce a
    usable report on a machine where the accessibility framework will not load
    at all. A missing probe degrades to ``unknown``, never to ``granted``.
    """
    errors: list[str] = []
    platform_id = platform_id_for_current_os()

    enabled = False
    state: dict = {}
    try:
        # One read: ``is_enabled`` fails soft to off, so a present file it could not use
        # is named here from the same read the enable comes from.
        state, state_problem = enable_state.load_state_for_report()
        if state_problem is not None:
            errors.append(state_problem)
        enabled = enable_state.is_enabled(state)
    except Exception as exc:
        errors.append(f"could not read the computer-use state file: {exc}")

    supported = False
    reason = ""
    permissions: dict[str, Any] = {
        "accessibility": PERMISSION_UNKNOWN,
        "screen_recording": PERMISSION_UNKNOWN,
        KEY_RESPONSIBLE: {**ResponsibleApp().as_dict(), KEY_SUBJECT: SUBJECT_COMMAND},
        "responsible_hint": "",
    }
    try:
        svc = service.get_shared_service()
        status = svc.status()
        supported = status.supported
        reason = status.reason
        platform_id = status.platform_id or platform_id
        probe = svc.probe_permissions()
        permissions["accessibility"] = probe.accessibility
        permissions["screen_recording"] = probe.screen_recording
    except Exception as exc:
        # A driver that will not even construct is exactly what this command
        # exists to report, so name it rather than crashing.
        errors.append(f"the computer-use driver could not be probed: {exc}")
        reason = reason or str(exc)

    if platform_id == PLATFORM_MACOS:
        permissions[KEY_RESPONSIBLE] = _responsible_reading()
    report = {
        "platform": platform_id,
        "supported": supported,
        "reason": reason,
        "enabled": enabled,
        "state_file": str(_state_path()),
        "state_key": STATE_KEY_ENABLED,
        "permissions": permissions,
        "blocked_apps": [dict(entry) for entry in blocked_app_categories()],
        "errors": errors,
    }
    withheld_on = _backend_withholding_tools() if enabled else None
    if withheld_on:
        report[REPORT_KEY_WITHHELD_ON_BACKEND] = withheld_on
    private = _private_desktop_report(state)
    if private is not None:
        report[REPORT_KEY_PRIVATE_DESKTOP] = private
    return report


def _private_desktop_report(state: dict) -> "dict[str, Any] | None":
    """The private desktop's part of the report, or ``None`` where it does not apply.

    Only on Linux, and only while the key is on or no desktop session the built-in
    driver can use is found here: a real desktop always wins. Read from
    the host through this process's owner, which is never armed here, so nothing
    starts. ``None`` on any failure: this part is advice, and the probe it rides in must
    still answer.
    """
    if platform_id_for_current_os() != PLATFORM_LINUX:
        return None
    try:
        from kiro_crew.computer_use import private_desktop, private_desktop_setup

        on = enable_state.virtual_desktop(state)
        checked = private_desktop_setup.host_check(private_desktop.get_shared(), on, fresh=False)
    except Exception:
        logger.debug("computer doctor: private desktop check unreadable", exc_info=True)
        return None
    if checked is None:
        return None
    found, _offered = checked
    return {"on": on, "missing": list(found.missing), "install_hint": found.install_hint}


def _backend_withholding_tools() -> str | None:
    """The configured chat backend's name, when its chats will not load these tools.

    Read from the backend's own projection of the default agent spec, through the
    seam ``kirocrew doctor`` reads for its ``mcp tool refs`` rows: the backend is
    named when ``@kirocrew-computer`` resolves to no server there. That seam does
    not model the MCP gateway's broker stub, so on a backend that admits it
    (:func:`_routes_computer`) a
    server the running gateway routes (:func:`kiro_crew.agent.gateway_routed_names`:
    the saved routing AND a stub in the overlay built at its start) answers
    ``None``. ``None`` when the tools load, and on any failure: this line is
    advice, and the probe it rides in must still answer.

    Runs only in the short-lived ``kirocrew computer`` process: the projection
    logs each withheld server as a session's would, into the data home's gateway
    log, so every WARNING is silenced for the call. No session runs here.
    """
    previous = logging.root.manager.disable
    logging.disable(logging.WARNING)
    try:
        backend = KiroCrewConfig.load().agent.acp_backend
        if _routes_computer(backend):
            # Function-local: at module level this would load the spec writer
            # (``kiro_crew.agent``) into every ``kirocrew computer`` verb.
            from kiro_crew.agent import gateway_routed_names

            if _COMPUTER_SERVER in gateway_routed_names():
                return None
        _spec_found, rows = acp_driver.agent_spec_mcp_refs(_DEFAULT_AGENT, backends=(backend,))
    except Exception:
        logger.debug("computer doctor: chat backend projection unreadable", exc_info=True)
        return None
    finally:
        logging.disable(previous)
    if any(f"@{_COMPUTER_SERVER}" in unresolved for _backend, unresolved, _mirror in rows):
        # The kiro-cli id is the empty string; the policy map holds the printable
        # name ``kirocrew doctor`` labels its rows with.
        return POLICY_ID_BY_BACKEND.get(backend, backend)
    return None


def _state_path() -> object:
    """The keystone state path, or a placeholder when it cannot be resolved."""
    try:
        return enable_state.computer_use_state_path()
    except Exception:
        return "(unresolved)"


def _terminal_text(text: str) -> str:
    """A tool reply as the terminal is given it: no control characters, no CR.

    Window titles and accessibility text are the apps' own, so a code in one would
    drive the terminal; newlines and tabs stay, so the rendered rows keep their shape.
    """
    return strip_control_characters(text).replace("\r", "")


def _cmd_apps() -> None:
    """Print the on-screen application list, through the SAME gate as ``call``.

    It does not call ``service.list_apps()`` directly: the agent can run this
    command with bash, so a direct call would be an ungated read of every window
    TITLE (document names, paths, and whatever a terminal put in its title) that
    works even with the feature disabled, in an unattended cron session, or under
    a policy that bans computer use outright.

    Routing it through ``dispatch_tool`` costs the operator nothing they should
    have had: ``computer_list_apps`` renders the same list, filtered by the app
    denylist and the observation ceiling. If the answer is a refusal, that refusal
    IS the diagnostic, and ``kirocrew computer doctor`` (which reads the keystone,
    the TCC state and the agent spec's backend projection, never the window list)
    is still the ungated way to find out why the feature is off.
    """
    print(_terminal_text(tools.dispatch_tool(TOOL_LIST_APPS, {}, session_key=_session_key())))


def _cmd_call(argv: list[str]) -> None:
    """Run one tool, or a ``--calls`` batch, and print the replies.

    Exits non-zero when ANY reply is an error, so a shell can gate on it. The
    check is the ``Error: `` prefix rather than an exception, because
    ``dispatch_tool`` is contracted to return every refusal as text — the prefix
    is the same load-bearing marker ``mcp_shared.call_tool_with_logging``
    classifies a failed SEL outcome from.

    Batch execution is SEQUENTIAL and does **not** stop at the first error. A
    reproduction is more useful whole: seeing that step 2 was refused and step 3
    then hit a stale index is the actual story, whereas aborting would hide the
    second half of it.
    """
    as_json = "--json" in argv
    rest = [arg for arg in argv if arg != "--json"]

    try:
        calls = _parse_calls(rest)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        print(file=sys.stderr)
        print(_USAGE, file=sys.stderr)
        sys.exit(_EXIT_PROBLEM)

    # AFTER parsing (so a malformed command still teaches the syntax) but before any
    # dispatch: an unauthenticated caller with no keystone opt-in gets ONE clear
    # refusal rather than the same one repeated for every entry of a batch.

    # Resolved ONCE for the whole batch: re-reading the keystone per call would let a
    # concurrent Settings change split one batch across two ceilings.
    session_key = _session_key()
    results: list[dict[str, Any]] = []
    for tool_name, tool_args in calls:
        # ``dispatch_tool`` never raises except for ``PlatformCompositionError``
        # (a host that cannot compose its platform context must NOT degrade to a
        # text refusal), so that one propagates out of this command too and the
        # rest of the batch is abandoned — an un-composable ceiling is not a
        # per-call failure.
        text = tools.dispatch_tool(tool_name, tool_args, session_key=session_key)
        results.append({_CALL_KEY_TOOL: tool_name, "text": text})

    failed = any(str(entry["text"]).startswith(ERROR_PREFIX) for entry in results)
    if as_json:
        print(json.dumps(results, indent=2))
    else:
        for position, entry in enumerate(results):
            if len(results) > 1:
                # Only label in a batch: a single call's reply should be pasteable
                # as-is, and a header would corrupt a copy of the rendered tree.
                print(f"── {position + 1}/{len(results)} {entry[_CALL_KEY_TOOL]} ──")
            print(_terminal_text(str(entry["text"])))
    if failed:
        sys.exit(_EXIT_PROBLEM)


def _parse_calls(argv: list[str]) -> list[tuple[str, dict[str, Any]]]:
    """Turn the argv tail into an ordered ``(tool_name, args)`` list.

    Three accepted forms, and never a mix — ``--calls`` carries its own tool names,
    so a positional tool beside it is ambiguous about ordering and is rejected
    rather than guessed at:

    * ``--calls '<json array>'`` — the batch form;
    * ``--calls-file <path>`` — the same batch read from a file, ``-`` for stdin;
    * ``<tool> [key=value ...]`` — the single form.

    Raises :class:`ValueError` with a user-facing sentence for every malformed
    input. Argument TYPES are deliberately not checked here: the per-tool schema
    in ``MCP_COMPUTER_SCHEMAS`` is the one authority on them, and re-stating it
    would create a second, drifting copy. This function only produces the shape
    ``dispatch_tool`` takes.
    """
    if not argv:
        raise ValueError("call needs a tool name, or --calls with a JSON array")

    if argv[0] == "--calls":
        if len(argv) < 2:
            raise ValueError("--calls needs a JSON array argument")
        if len(argv) > 2:
            raise ValueError("--calls takes exactly one JSON array; quote it as one argument")
        return _parse_batch(argv[1])
    if argv[0] == "--calls-file":
        if len(argv) < 2:
            raise ValueError("--calls-file needs a file path argument, or - for standard input")
        if len(argv) > 2:
            raise ValueError("--calls-file takes exactly one file path")
        return _parse_batch(_read_calls_file(argv[1]), source="--calls-file")
    if "--calls" in argv:
        raise ValueError("use either --calls or a positional tool name, not both")

    tool_name = argv[0]
    if tool_name.startswith("-"):
        raise ValueError(f"expected a tool name, got the flag {tool_name!r}")
    return [(tool_name, _parse_kv_args(argv[1:]))]


def _read_calls_file(path: str) -> str:
    """The text of a ``--calls-file`` batch: *path*, or standard input for ``-``.

    Both are read as bytes and decoded as UTF-8: text-mode stdin uses the locale
    code page (cp1252 on Windows), and the byte reader screens a Windows UNC path
    before anything resolves it. One leading BOM is dropped, since Windows
    PowerShell 5.1 writes one into a UTF-8 file and ``json.loads`` refuses it.
    """
    from kiro_crew.hooks import FileTooLargeError, safe_read_file_bytes

    try:
        data = sys.stdin.buffer.read() if path == "-" else safe_read_file_bytes(path)
    except FileTooLargeError as exc:
        raise ValueError(f"cannot read --calls-file: {exc}") from None
    except OSError as exc:
        raise ValueError(f"cannot read --calls-file: {exc.strerror}") from None
    if data is None:
        raise ValueError(
            "cannot read --calls-file: it is missing, unreadable, or in a protected location"
        )
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("--calls-file must be UTF-8 text") from None
    return text.removeprefix("\ufeff")


def _parse_batch(raw: str, source: str = "--calls") -> list[tuple[str, dict[str, Any]]]:
    """Parse a batch JSON array into ``(tool_name, args)`` pairs; *source* names the option."""
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{source} is not valid JSON: {exc}") from exc
    if not isinstance(parsed, list):
        raise ValueError(f'{source} must be a JSON array of {{"tool": ..., "args": ...}} objects')
    if not parsed:
        raise ValueError(f"{source} array is empty")

    calls: list[tuple[str, dict[str, Any]]] = []
    for position, entry in enumerate(parsed):
        label = f"{source} entry {position + 1}"
        if not isinstance(entry, dict):
            raise ValueError(f"{label} must be a JSON object")
        unknown = sorted(set(entry) - _CALL_KEYS)
        if unknown:
            # Rejected rather than ignored: a misspelled ``arg``/``arguments`` key
            # would otherwise run the tool with NO arguments, which for a real
            # desktop action is a silently different call, not a no-op.
            raise ValueError(f"{label} has unknown key(s): {', '.join(unknown)}")
        tool_name = entry.get(_CALL_KEY_TOOL)
        if not isinstance(tool_name, str) or not tool_name:
            raise ValueError(f"{label} needs a non-empty string 'tool'")
        tool_args = entry.get(_CALL_KEY_ARGS, {})
        if tool_args is None:
            tool_args = {}
        if not isinstance(tool_args, dict):
            raise ValueError(f"{label} 'args' must be a JSON object")
        calls.append((tool_name, dict(tool_args)))
    return calls


def _parse_kv_args(tokens: list[str]) -> dict[str, Any]:
    """Parse ``key=value`` tokens, JSON-decoding each value when possible.

    ``element_index=3`` must arrive as an int and ``screenshot=false`` as a bool,
    because the schema rejects the string forms — so a bare ``json.loads`` is
    tried first. It is a FALLBACK, not a requirement: ``app=Finder`` is not valid
    JSON and must stay the string ``"Finder"``, and ``text=null`` staying the
    four-character string it looks like at a shell prompt is the less surprising
    reading of a typed argument. Quote a value to force the string form
    (``app='"Finder"'`` is the same thing either way).
    """
    parsed: dict[str, Any] = {}
    for token in tokens:
        if token.startswith("-"):
            raise ValueError(f"unknown flag {token!r}; arguments are key=value")
        key, sep, raw = token.partition("=")
        if not sep or not key:
            raise ValueError(f"expected key=value, got {token!r}")
        if key in parsed:
            raise ValueError(f"{key} given twice")
        # A text for an app stays as it is: a number would lose the line break after it.
        parsed[key] = raw if key in (tools.ARG_TEXT, tools.ARG_VALUE) else _coerce(raw)
    return parsed


def _coerce(raw: str) -> Any:
    """JSON-decode *raw* when it parses to a non-string scalar, else keep the text.

    A JSON string/array/object literal is kept as TEXT on purpose: a value that
    already decodes to a ``str`` gains nothing from the round trip, and letting a
    ``key=[1,2]`` build a real list would hand the schema a container no
    computer-use field accepts, turning a typo into a confusing type error rather
    than a plain "unknown field"/length refusal.
    """
    try:
        value = json.loads(raw)
    except ValueError:
        return raw
    if isinstance(value, (bool, int, float)) and not isinstance(value, str):
        return value
    return raw


def run_calls(calls: "list[tuple[str, Mapping[str, Any]]]") -> list[str]:
    """Run *calls* in this process and return their replies, in order.

    The programmatic form of ``call --calls``, exposed for a test (and for a future
    harness) so the batch semantics — one process, one snapshot cache, sequential,
    no abort on error — can be exercised without capturing stdout or catching
    :func:`sys.exit`.

    ``PlatformCompositionError`` propagates, exactly as it does through
    ``dispatch_tool``.
    """
    session_key = _session_key()
    return [tools.dispatch_tool(name, dict(args), session_key=session_key) for name, args in calls]


__all__ = ["build_doctor_report", "main", "run_calls", "run_computer"]
