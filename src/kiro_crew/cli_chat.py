"""CLI chat subcommands."""

from __future__ import annotations

import asyncio
import gc
import logging
import os
import re
import sys
import threading
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from kiro_crew.acp._dispatch import is_shell_kind
from kiro_crew.acp.client import AcpError, AcpTimeoutError
from kiro_crew.agent_sdk.drivers.acp import is_tool_interrupted_marker
from kiro_crew.agent_sdk.drivers.acp_vocab import (
    AcpRuntimeError,
    RefusalHopText,
    continue_timed_out_calls,
    is_sandbox_init_failure,
)
from kiro_crew.agent_sdk.host_auth import for_terminal
from kiro_crew.agent_sdk.start_tries import given_up_engines_ended
from kiro_crew.agent_sdk.steer_origin import STEER_ORIGIN_USER
from kiro_crew.cli_chat_result import BACKEND, SANDBOX, TIMEOUT, ChatResult, ChatTurnFailed
from kiro_crew.cli_chat_run_session import CLI_SESSION_KEY as _CLI_SESSION_KEY
from kiro_crew.cli_chat_run_session import bind_run_session, release_run_session, run_session_key
from kiro_crew.cli_chat_runs import ChatRun, note_turn, start_run
from kiro_crew.config import KiroCrewConfig
from kiro_crew.config.loader import (
    CONTEXT_WARN_MARGIN_PCT,
    DEFAULT_MODEL,
    ConfigReadError,
    _session_work_dir,
    build_provider_factory,
    config_path,
    crew_autocompact_pct,
    resolve_agent_bindings,
    resolve_crew_identity,
    update_config_locked,
)
from kiro_crew.config.paths import data_home
from kiro_crew.constants import (
    BANNER,
    DENY_CAUSE_APPROVAL_UNDELIVERABLE,
    DENY_CAUSE_AUDIT_UNAVAILABLE,
    DENY_CAUSE_HOOK_ERROR,
    DENY_CAUSE_POLICY,
)
from kiro_crew.deny_notice import host_reject_kwargs, steer_notice_into_refused_turn
from kiro_crew.hooks import (
    TOOL_DENY,
    HookManager,
    hooks_config_from_config_dict,
    mcp_identity_ref,
    names_subagent_tool,
    target_paths,
)
from kiro_crew.llm_helpers import (
    _steer_host_deny,
    provider_model_pin_refused,
    unfinished_turn_error,
)
from kiro_crew.memory_stores import DEFAULT_MEMORY_STORE, UnknownMemoryStore
from kiro_crew.messaging.alternation_echo import drop_echo
from kiro_crew.messaging.commands import compact_unsupported_backend, start_compaction
from kiro_crew.messaging.driver_quoted_markers import QuotedDirectiveFilter
from kiro_crew.permission_floor import (
    OUTCOME_PENDING_APPROVAL,
    OUTCOME_REJECTED_TRANSPORT_FLOOR,
)
from kiro_crew.platform.context import redact_via_context
from kiro_crew.platform_compat import stdout_renders_escapes
from kiro_crew.providers.base import (
    EVENT_AGENT_SWITCHED,
    EVENT_COMPLETE,
    EVENT_MODEL_FALLBACK,
    EVENT_PERMISSION_REQUEST,
    EVENT_SUBAGENT_ACTIVITY,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    EVENT_TOOL_RESULT,
    LLMEvent,
    LLMProvider,
)
from kiro_crew.sandbox import SandboxCeilingUnsealable, SandboxUnavailableError
from kiro_crew.security import redact_credentials, redact_exfiltration_urls
from kiro_crew.sel import sel
from kiro_crew.shell_audit_log import rotate_shell_audit_log
from kiro_crew.start_priority import StartPriority
from kiro_crew.terminal_safe import hidden_as_markers, safe_terminal_line, streamed_terminal_text

if TYPE_CHECKING:
    from kiro_crew.cli_chat_context import CliSessionContext
    from kiro_crew.messaging.tool_hooks import ChannelTurnHooks

logger = logging.getLogger(__name__)

#: The ACP runtime's canonical identity when no agent is configured.  The
#: provider normalizes an empty agent to this name; the governance gate must see
#: the same value so a task-bound ``kirocrew`` profile cannot be skipped merely
#: because the CLI relied on the provider's default.
_DEFAULT_KIRO_AGENT = "kirocrew"

#: Said on stderr when a refusal hop takes the refused model's text out of the reply,
#: which the terminal already shows, and when no model answered after it.
REFUSAL_HOP_NOTE = (
    "↪ The model refused; the text above is not part of the answer. Asking another model."
)
REFUSAL_KEPT_NOTE = "↪ No other model answered; the text above is the reply."


def _restream(result: ChatResult, text: str) -> QuotedDirectiveFilter:
    """Set ``--json``'s collected text to *text*; the filter left as if it had streamed it.

    *text* ends at the turn's last tool call (a refusal hop's cut) or at its end (a
    refusal terminal's put-back), so its last line is ended, as the call ended it.
    """
    quoted = QuotedDirectiveFilter()
    result.parts[:] = [quoted.feed(text) + quoted.flush()]
    return quoted


#: The audit ``source`` ``_CLI_SESSION_KEY`` maps to. Passed explicitly so a
#: record is attributed to the CLI even if the key ever gains a suffix.
_CLI_SEL_SOURCE = "cli"

#: The answer that approves a tool call, the key advertised for refusing one,
#: and the key that refuses it WITH a typed reply to the agent. Matched exactly
#: -- see :func:`_prompt_answer`. ``y`` / ``n`` are Kiro CLI's own
#: tool-permission keys (``crates/chat-cli/src/cli/chat/mod.rs``), so muscle
#: memory from ``kiro-cli chat`` carries over instead of a habitual ``y`` being
#: read as a denial.
_ALLOW_KEY = "y"
_DENY_KEY = "n"
_OTHER_KEY = "o"
#: An unadvertised alias for allow, so a user who learned ``a`` from this
#: prompt is not suddenly refused. Temporary: it is removed one release after
#: the ``y`` / ``n`` keys ship (tracked in the CLI spec). ``d`` needs no entry
#: because every unrecognised answer already denies.
_LEGACY_ALLOW_KEYS = frozenset({"a"})
#: Kiro CLI's "trust this tool for the session". Not honoured here: this CLI
#: has no persistent approval (see :func:`_answer_permission`), so ``t`` denies
#: like any other unrecognised answer, but says why instead of looking like a
#: misread allow.
_TRUST_KEY = "t"
_TRUST_UNSUPPORTED_NOTICE = (
    "   Denied: trusting a tool for the session is not available in kirocrew chat. "
    f"Answer {_ALLOW_KEY} to allow each call once."
)

#: Audit codes. Stable and machine-readable, mirroring the dashboard's own
#: ``error="hook_deny"``: an audit record must not restate the path or command a
#: gate reason names.
_HOOK_DENY_CODE = "hook_deny"
#: The running agent spec's own PreToolUse hooks refused the call (see
#: :func:`_spec_hook_refusal`).
_SPEC_HOOK_CODE = "spec_hook"
_NONINTERACTIVE_CODE = "noninteractive"
_USER_DENY_CODE = "user_denied"
#: The person refused the call by typing a reply for the agent instead (``o``).
#: Still a human refusal -- the tool does not run -- but distinct from a bare
#: ``user_denied`` so an audit reader can tell the two apart. The reply text
#: itself is never audited: it is the person's message, not a decision.
_USER_REPLY_CODE = "user_replied"
#: An ``execute``-kind request the trusted shell cache never confirmed, so no
#: command could be recovered to gate on. Distinct from ``hook_deny``: the gate
#: did not reject it, we refused to ASK about it.
_UNVERIFIED_SHELL_CODE = "unverified_shell"
#: A child permission request whose structured security context never reached
#: the caches AND whose MCP identity is unverified. The prompt would show an
#: agent-authored title with no trusted line under it — no command, no
#: ``_meta.kiro`` identity, and (for an edit) no target path — so approval
#: would consent to a description of the call rather than to the call.
_CHILD_UNVERIFIED_CODE = "child_unverified_context"
#: The authorization gate itself could not produce a verdict. A broken gate is
#: not permission to run, so the request is refused and answered under its own
#: code rather than being left pending.
_GATE_FAILURE_CODE = "gate_failed"
#: The attended consent surface could not be rendered or read. A question the
#: operator could not reliably see and answer is a denial, never implicit consent.
_PROMPT_FAILURE_CODE = "prompt_failed"
#: The session died with the question unanswered -- distinct from a user who
#: said no, which is what an audit reader needs to be able to tell apart.
_ABORTED_CODE = "session_aborted"
#: The human allowed the call but the decision could not be persisted, so the
#: allow was downgraded to a refusal. Distinct from ``user_denied``: the operator
#: said yes, and an audit reader must not read this as a human refusal.
_UNAUDITABLE_CODE = "audit_unwritable"

#: Cap for the command line echoed above a permission prompt. Wide enough to
#: read a real command, narrow enough that a generated one-liner cannot flood
#: the terminal the question is being asked on.
_MAX_COMMAND_DISPLAY = 240


#: True once a prompt's await was cancelled. See :func:`_require_usable_stdin`.
_stdin_poisoned = False


class StdinPoisonedError(RuntimeError):
    """Raised when stdin is read after an abandoned prompt was left on it.

    A blocking terminal read cannot be retracted: cancelling the coroutine frees
    the coroutine, not the thread, and that reader still takes the next line the
    user types. So a cancelled prompt leaves no recoverable session -- every
    later entry point refuses rather than racing it for keystrokes.
    """


def _require_usable_stdin() -> None:
    """Guard every read of the terminal. Raises once a prompt was abandoned."""
    if _stdin_poisoned:
        raise StdinPoisonedError(
            "stdin was abandoned by a cancelled permission prompt; "
            "this session cannot read the terminal again"
        )


def _redacted(text: str) -> str:
    """Strip credentials and exfiltration URLs from text that leaves this turn.

    ``log_tool_invocation`` does not redact for its callers, so anything derived
    from model-authored prose or from a real command is scrubbed here before it
    reaches the audit log or the terminal.
    """
    text, _ = redact_exfiltration_urls(text or "")
    text, _ = redact_credentials(text)
    return text


def _for_audit(text: str) -> str:
    """Redact text and replace non-scalar Unicode before SEL persistence."""
    return _redacted(text).encode("utf-8", errors="backslashreplace").decode("utf-8")


#: ESC, the C0 set, DEL, the C1 set, and lone UTF-16 surrogate code points. The
#: controls can be interpreted as terminal protocol. A lone surrogate is not a
#: Unicode scalar value and cannot be encoded by UTF-8 or legacy Windows console
#: codecs, so letting one reach ``print`` can abandon the pending request with a
#: ``UnicodeEncodeError``.
_TERMINAL_CONTROLS_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff]")


#: Emitted immediately before the permission prompt. Ordered, and every part is
#: load-bearing:
#:
#: 1. ``CAN`` (``\x18``) ABORTS any OSC/DCS/APC/PM string the previous output
#:    left OPEN. Streamed model text reaches the terminal without its control
#:    codes (``streamed_terminal_text``), and this reset does not rely on that:
#:    while a string is open the terminal consumes everything
#:    that follows as its payload, which would swallow the rest of this reset AND
#:    the prompt itself. Resetting modes first would therefore reset nothing.
#:    Aborting is required rather than merely closing: a String Terminator
#:    (``ESC \``) would COMPLETE the pending string, so an unterminated ``OSC 52``
#:    in model output would be handed to the terminal as a finished command and
#:    set the user's clipboard. CAN discards the partial sequence instead, so the
#:    payload never executes. It is a no-op with no string open, so it is safe to
#:    send unconditionally, and unlike BEL it does not beep when nothing is open.
#: 2. SGR reset undoes concealed, inverted or colour-matched text.
#: 3. Show-cursor undoes a hidden cursor.
#:
#: This stays scoped to the authorization boundary: it makes the question visible
#: without changing how anything else is displayed.
_PROMPT_TERMINAL_RESET = "\x18\x1b[0m\x1b[?25h"


def _terminal_reset() -> str:
    """The reset to emit before the permission prompt, or ``""`` off a terminal.

    Escape sequences written to a pipe or a redirected file are literal bytes in
    someone's log, and a Windows console without VT processing shows them as
    characters, so the reset is emitted only when stdout is a terminal that can
    act on it.
    """
    return _PROMPT_TERMINAL_RESET if stdout_renders_escapes() else ""


def _for_consent(text: str, *, stream: object | None = None) -> str:
    """Render untrusted text safe to show in a permission prompt.

    A permission prompt is the one place a human decides whether a tool may run,
    and the strings on it -- the tool title especially -- are model-authored. An
    escape sequence reaching the terminal from there is not merely cosmetic: OSC
    52 writes the clipboard, and CSI can move the cursor and overwrite what has
    already been drawn, so a title could repaint the question the user is
    answering and hide what is being approved. Neutralising controls keeps the
    prompt showing what it says it shows.

    Each control or lone surrogate becomes a space, then whitespace collapses,
    so the result is always a single line: a prompt is a question, and a title
    that spans lines can push it off screen just as an escape sequence can redraw
    it. Each format or default-ignorable character, such as a bidi override or a
    zero-width space, becomes a visible ``[U+XXXX]`` marker after redaction, so
    none of them can reorder or hide part of the line unseen. The final text is
    round-tripped through the destination stream's codec with
    ``backslashreplace``. That preserves ordinary Unicode on UTF-8 terminals
    and renders unrepresentable characters as inert ASCII escapes on cp1252 and
    other legacy Windows codepages, even when the stream itself is strict.

    This is the authorization surface only. ``_send_and_print`` prints streamed
    model output through ``streamed_terminal_text``, which keeps its lines and colour.
    """
    shown = hidden_as_markers(_TERMINAL_CONTROLS_RE.sub(" ", _redacted(text)))
    rendered = " ".join(shown.split())
    destination = stream if stream is not None else sys.stdout
    try:
        encoding_value = getattr(destination, "encoding", None)
    except Exception:
        encoding_value = None
    encoding = encoding_value if isinstance(encoding_value, str) and encoding_value else "utf-8"
    try:
        return rendered.encode(encoding, errors="backslashreplace").decode(encoding)
    except (LookupError, UnicodeError):
        # A detached/custom stream can advertise a broken codec. ASCII escapes
        # are the narrowest portable fallback; if the stream itself is unusable,
        # the caller converts that render failure into an explicit rejection.
        return rendered.encode("ascii", errors="backslashreplace").decode("ascii")


def _print_permission_notice(message: str) -> None:
    """Best-effort stderr notice after a permission request is already answered.

    A closed or broken terminal must not turn a completed rejection back into a
    failed turn. Callers sanitise every interpolated field with ``_for_consent``
    before constructing ``message``; this helper owns only the output failure.
    """
    try:
        print(message, file=sys.stderr)
    except Exception:
        logger.warning("Could not render the CLI permission notice", exc_info=True)


@dataclass(frozen=True)
class _ToolGate:
    """Kiro Crew's own PreToolUse gate, plus the identity it is asked under.

    ``session_key`` and ``agent`` are what let the gate resolve the governance
    ceiling ∩ profile for this surface; without them it can only apply the
    ceiling, and a profile narrowing (say) ``filesystem.write`` would silently
    not be enforced for tools the CLI approves.
    """

    hooks: HookManager
    session_key: str = _CLI_SESSION_KEY
    agent: str = ""
    #: The kiro agent the session runs, whose spec's hooks apply: a crew member's
    #: bound agent, while ``agent`` stays the member for governance.
    kiro_agent: str = ""


def _build_tool_gate(agent: str = "", kiro_agent: str = "") -> _ToolGate:
    """Load the security gate for this CLI process.

    Opt-out state comes from the keystone ``denied_commands.json`` rather than
    the config's hooks section, so this mirrors the gateway's own construction
    instead of assembling a weaker manager.
    """
    return _ToolGate(
        hooks=HookManager(hooks_config_from_config_dict(KiroCrewConfig.load().hooks)),
        agent=agent,
        kiro_agent=kiro_agent,
    )


def _resolve_cli_agent(cfg: KiroCrewConfig, name: str) -> tuple[str, str | None, str, str]:
    """Map ``--agent``'s name to ``(kiro_agent, crew_agent, member_model, memory_store)``.

    ``--agent`` takes a crew member or a kiro agent. A ``config.agents`` key is a
    member, checked first as the dashboard and the cron path do: it starts its
    bound kiro agent under its own crew identity, with its model pin and its
    memory store. A member bound to no kiro agent runs the built-in one. Any other
    name is a kiro agent and passes through with no crew identity, no model pin
    and the default store.

    Blocking: resolving a member's bound agent may scan the agents directory, so
    an ``async`` caller runs this on a worker thread.
    """
    if name not in cfg.agents:
        return name, None, "", DEFAULT_MEMORY_STORE
    bindings = resolve_agent_bindings(cfg, name, validate_memory_files=False)
    return (
        bindings.kiro_agent or _DEFAULT_KIRO_AGENT,
        name,
        bindings.model,
        bindings.memory_store_name,
    )


async def _chat(
    message: str | None,
    model: str | None,
    agent: str | None = None,
    run: ChatRun | None = None,
    result: ChatResult | None = None,
) -> None:
    """Run a single message or interactive chat session; :class:`ChatRun` documents *run*."""
    cfg = KiroCrewConfig.load()
    # Chat records local metrics too, so it tells a terminal-only user once,
    # like `gateway` and `run`.
    from kiro_crew.metrics import notice as usage_notice

    usage_notice.print_notice_in_background(cfg)
    if model:
        from kiro_crew.config.load_memo import own_copy

        cfg = own_copy(cfg)
        cfg.agent.model = model
    # ``auto`` pins nothing, so only a named --model is judged after the start.
    requested_model = "" if (model or "").strip().lower() == DEFAULT_MODEL else model or ""
    channel_id = os.environ.get("KIROCREW_CHANNEL_ID") or None
    # Keep the provider and governance gate on one canonical identity.  ACP
    # resolves an omitted agent to ``kirocrew``; passing an empty string only to
    # the gate would therefore run that agent while bypassing its task profile.
    agent_name = agent or cfg.agent.default_agent or _DEFAULT_KIRO_AGENT
    # Only ``--agent`` names a member: ``agent.default_agent`` is a template name.
    kiro_agent, crew_agent, member_model, memory_store = agent_name, None, "", DEFAULT_MEMORY_STORE
    if agent:
        try:
            kiro_agent, crew_agent, member_model, memory_store = await asyncio.to_thread(
                _resolve_cli_agent, cfg, agent
            )
        except UnknownMemoryStore as exc:
            print(f"\n❌ {safe_terminal_line(str(exc))}", file=sys.stderr)
            if result is not None:
                raise result.fail(BACKEND, str(exc)) from None
            sys.exit(1)
    session_key = run_session_key(crew_agent, memory_store)
    work_dir = str(_session_work_dir(_CLI_SESSION_KEY))
    provider: LLMProvider = build_provider_factory(cfg)(
        session_key,
        agent=kiro_agent,
        crew_agent=crew_agent,
        channel_id=channel_id,
        # Named, not derived from the key: a Bot run's own key would otherwise move
        # the chat into a new directory per run. Every run shares this one.
        cwd=work_dir,
        # A member's session takes ``--model`` first, then the member's pin, as a
        # dashboard session does; a plain kiro agent keeps the global model path.
        model_override=(model or member_model or None) if crew_agent else None,
    )
    # The person at the terminal waits on every start (kiro_crew.start_priority).
    provider.start_priority = StartPriority.FOREGROUND
    # This consumer implements the low-fidelity child downgrade, so opt in:
    # without this the handle-level fail-close gate rejects every low-fidelity
    # child permission request before it reaches `_answer_permission`, audited
    # as `child_low_fidelity_unaware_consumer` -- the auto-deny this file's
    # `_unverifiable_shell` escape exists to end. The contract this assertion
    # makes: no content-matching auto-approve runs here. `_answer_permission`
    # is child-context fail-close (rejecting a low-fidelity child request
    # without a verified identity) -> hook gate -> `_unverifiable_shell`
    # fail-close -> interactive human prompt, and `_prompt_answer` shows the
    # human only non-model-authored context (the cached command, the
    # `_meta.kiro` MCP identity, the target path) -- a forged title has nothing
    # to satisfy. The non-interactive `-m` path stays fail-closed too: it
    # denies rather than prompts.
    provider.child_fidelity_aware = True
    # Built once per process, not per request: a permission request must not
    # depend on a config read succeeding while the turn is parked.
    gate = _build_tool_gate(agent_name or "", kiro_agent)
    if session_key != _CLI_SESSION_KEY:
        gate = replace(gate, session_key=session_key)
    # Imported here so the other CLI commands do not pay for the context stack.
    from kiro_crew.cli_chat_context import build_cli_session_context

    context = await build_cli_session_context(
        hooks=gate.hooks,
        bot_name=cfg.agent.bot_name,
        session_key=session_key,
        agent=kiro_agent,
        memory_store=memory_store,
    )
    # The bundled ``postToolUse`` hook appends every ``execute_bash`` call to
    # ``<data home>/audit.log`` from inside kiro-cli, whichever process launched
    # it, and the sweep that bounds that file runs on the gateway's cleanup loop
    # (``SessionCleanup``), which this process never starts. An install that
    # only ever runs ``kirocrew chat`` would therefore never rotate the file, so
    # the same sweep runs here once, before the backend that will append is
    # spawned: the live file is bounded on entry to every chat session and
    # overshoots the cap by at most one session's shell activity. The data home
    # is resolved in this process with ``data_home()``, the resolve-only helper:
    # it honours the ``KIROCREW_HOME`` override the hook's own path expansion
    # reads and runs no start-of-process maintenance, which has no place on the
    # event loop. Blocking filesystem work over an agent-writable tree, so it
    # runs on a worker thread; the sweep never raises by contract, and a file
    # under the cap costs one ``stat`` and creates nothing.
    await asyncio.to_thread(rotate_shell_audit_log, data_home())
    if crew_agent and session_key != _CLI_SESSION_KEY:
        try:
            await asyncio.to_thread(bind_run_session, cfg, crew_agent, session_key)
        except ValueError as exc:
            print(f"\n❌ {safe_terminal_line(str(exc))}", file=sys.stderr)
            if result is not None:
                raise result.fail(BACKEND, str(exc)) from None
            sys.exit(1)
    # A permission prompt cancelled at the terminal raises through the turn by
    # design (the request is deliberately left unanswered, see
    # `_answer_permission`), so the teardown belongs in `finally` rather than on
    # the success path -- a Ctrl-C there would leave the backend running with
    # nothing owning it. `start()` is inside the try because it spawns the
    # backend before the handshake completes: a failure partway through leaves a
    # process that only `shutdown()` ends.
    try:
        await start_run(provider, run)
        # The session refused its pin (--model, or an agent pin that outranks it)
        # and runs on the backend default: name the refused id, send no turn.
        if requested_model and provider_model_pin_refused(provider):
            # Imported here: `import kiro_crew.cli` stays free of the gateway client.
            from kiro_crew.cli_models import unoffered_text

            print(f"\n❌ {unoffered_text(provider.model_pin_refused)}", file=sys.stderr)
            if result is not None:
                raise result.fail(BACKEND, unoffered_text(provider.model_pin_refused))
            sys.exit(1)

        if message:
            # `-m` is documented as a non-interactive single message, so this
            # path never stops to ask -- a permission request is denied rather
            # than blocking a caller that may be a script.
            built = await context.first_message(provider, message)
            await _send_and_print(
                provider,
                built or message,
                interactive=False,
                gate=gate,
                new_session=True,
                result=result,
            )
            await note_turn(run, provider, message)
        else:
            await _interactive(
                provider,
                cfg,
                gate=gate,
                agent=agent_name,
                context=context,
                run=run,
                # The started agent's own answer: resolving the workspace again could
                # name another root, such as a volume mounted during the start.
                work_dir=str(provider.cwd or work_dir),
            )
    finally:
        try:
            await provider.shutdown()
        except Exception:  # pragma: no cover - cleanup must not mask the outcome
            # A failed teardown is not worth replacing the exception that is
            # already propagating: raising here would discard the very
            # CancelledError the shutdown exists to clean up after.
            logger.debug("Provider shutdown failed during teardown", exc_info=True)
        finally:
            # Force GC so subprocess transports are collected while the loop is
            # still open, avoiding "Event loop is closed" noise on exit. Nested
            # so a raising shutdown cannot skip it.
            gc.collect()
            if session_key != _CLI_SESSION_KEY:
                await asyncio.to_thread(release_run_session, session_key)


def _run_chat(
    message: str | None,
    model: str | None,
    agent: str | None = None,
    run: ChatRun | None = None,
    *,
    json_result: bool = False,
) -> None:
    """Run chat at the sync CLI boundary and render SIGINT as a clean exit.

    Also renders a fail-closed SANDBOX REFUSAL as a message rather than a traceback.
    The sandbox launcher raises ``SandboxCeilingUnsealable`` from its ceiling
    materialisers when a governance ceiling cannot be made sealable — a symlink or a second hard link on the live-target pointer
    is the shape an ordinary snapshot tool produces — and that refusal is deliberately
    NOT in the ``AcpError`` hierarchy, so ``_send_and_print``'s handler never sees it
    and it escaped here as an unhandled exception. The remedy was technically on screen,
    buried under a stack trace that reads as a Kiro Crew crash, which is the wrong thing
    to tell an operator whose actual problem is one extra file link. The launcher's
    ``SandboxUnavailableError`` (no sandbox backend on this host, for one a stock Ubuntu
    whose AppArmor restricts unprivileged user namespaces) is outside that hierarchy too,
    and its text already names the host's remedy, so it is printed the same way.

    Printed verbatim: the exception's own text names the path and the one-step fix, and a
    summary here would be a second wording of it that could drift.

    The launcher entry point is named by ROLE above, not by its identifier: the spawn audit
    classifies a function as sandbox-routed by matching that identifier as a substring of
    the whole enclosing source, docstrings included, and this function's only spawn-shaped
    call is ``asyncio.run``. Spelling it here makes the audit demand a resource-limit
    ``preexec_fn`` and a cgroup scope for a child this function never creates, and makes
    this function's own ``BENIGN_SPAWNS`` entry read as stale.

    *json_result*: every outcome but Ctrl-C prints the :class:`ChatResult` after shutdown.
    """
    result = ChatResult() if json_result else None
    try:
        asyncio.run(_chat(message, model, agent=agent, run=run, result=result))
    except KeyboardInterrupt:
        print("\nBye! 👻", file=sys.stdout if result is None else sys.stderr)
        return
    except ChatTurnFailed:
        pass
    except (SandboxCeilingUnsealable, SandboxUnavailableError) as exc:
        # Escaped HERE as well as in the formatters that build these sentences, and the
        # duplication is the point: this handler takes ANY builder of this exception,
        # including ones in modules it does not own, and several embed a filename read
        # from agent-writable state (``os.listdir`` of the md-notebook staging dir) where
        # every byte but "/" and NUL is legal. Defusing at each builder keeps a NEW SINK
        # safe; defusing at the sink keeps a NEW BUILDER safe. Only both cover both.
        # ``safe_terminal_line`` strips controls without quoting, so the remedy's path and
        # ``find`` invocation stay copyable -- see ``_print_wrapped``'s docstring.
        print(f"\n❌ {safe_terminal_line(str(exc))}", file=sys.stderr)
        print(
            "   Run `kirocrew doctor` to see this before the next spawn.",
            file=sys.stderr,
        )
        if result is None:
            sys.exit(1)
        result.fail(SANDBOX, str(exc))
    except (AcpError, AcpRuntimeError) as exc:
        # A backend that refuses to start, before any turn or on the REPL's restart
        # after a compaction, prints its message as a failed turn does in
        # ``_send_and_print``, not as a traceback. ``AcpRuntimeError`` is outside the
        # ``AcpError`` hierarchy and is what a KAS engine install that cannot fetch
        # the engine raises; the stack trace goes to the debug log only.
        logger.debug("chat backend refused to start", exc_info=True)
        print(f"\n❌ {for_terminal(str(exc))}", file=sys.stderr)
        if result is None:
            sys.exit(1)
        result.fail(SANDBOX if is_sandbox_init_failure(exc) else BACKEND, str(exc))
    if result is not None:
        message = redact_via_context(result.error["message"]) if result.error else ""
        print(result.to_json(redact_via_context("".join(result.parts)), message))
        sys.exit(0 if result.error is None else 1)


def _can_prompt(interactive: bool) -> bool:
    """True when this invocation may stop and ask a human.

    Two conditions, and both are load-bearing. ``-m`` is documented as
    ``Single message (non-interactive)``, so it must never block on stdin even
    from a terminal -- a script wrapped in a pty would otherwise hang on a
    question nobody is watching for. And a prompt nobody can see is a hang, not
    consent, so the interactive REPL still needs a real terminal on both ends.
    """
    return interactive and sys.stdin.isatty() and sys.stdout.isatty()


def _discard_typed_ahead(fd: int) -> None:
    """Drop what is already waiting on the terminal *fd*, so a line queued before
    the question is drawn (the rest of a paste, type-ahead) does not answer it."""
    if sys.platform == "win32":
        import ctypes
        import msvcrt

        ctypes.windll.kernel32.FlushConsoleInputBuffer(msvcrt.get_osfhandle(fd))
    else:
        import termios

        termios.tcflush(fd, termios.TCIFLUSH)


def _read_line_blocking(prompt: str) -> str:
    """Read one line from the controlling terminal. Blocks the calling thread.

    The single blocking seam of the permission prompt, kept off the event loop
    by :func:`_read_line`. It reads through a PRIVATE file object over a dup of
    the stdin descriptor rather than ``sys.stdin``: an abandoned read parks here
    forever, and a thread parked inside ``sys.stdin`` holds a buffer lock the
    interpreter must acquire to finalize it, aborting the process when it
    cannot. A private buffer is nobody else's to finalize.
    """
    fd = sys.stdin.fileno()
    _discard_typed_ahead(fd)
    sys.stdout.write(prompt)
    sys.stdout.flush()
    with open(
        os.dup(fd),
        "r",
        encoding=sys.stdin.encoding or "utf-8",
        errors="replace",
        closefd=True,
    ) as stream:
        return stream.readline()


async def _read_line(prompt: str) -> str:
    """Await one line of terminal input without stalling the event loop.

    The request is answered from INSIDE an active provider stream, not at an
    idle REPL: the ACP runtime is holding a reader task on the backend's stdout
    and a drain task on its stderr, and a read on the loop thread stops draining
    both for as long as the human takes to answer. The read runs on an owned
    daemon thread rather than the default executor, which ``asyncio.run`` joins
    at shutdown -- a worker still parked in ``read`` would wedge the interpreter.

    Cancelling this await does not retract the thread, so it poisons stdin (see
    :class:`StdinPoisonedError`) and re-raises. Returns ``""`` on EOF, which every
    caller must treat as a deny, and raises ``OSError`` when the read itself failed.
    """
    _require_usable_stdin()
    loop = asyncio.get_running_loop()
    future: asyncio.Future[str] = loop.create_future()

    def _worker() -> None:
        line = ""
        failed: OSError | None = None
        try:
            line = _read_line_blocking(prompt)
        except EOFError:
            pass
        except BaseException as exc:  # a stdin with no descriptor to dup, a closed terminal
            failed = OSError(f"terminal read failed: {type(exc).__name__}")

        def _deliver() -> None:
            if future.done():
                return
            if failed is not None:
                future.set_exception(failed)
            else:
                future.set_result(line)

        try:
            loop.call_soon_threadsafe(_deliver)
        except RuntimeError:
            # The loop is already closed: this prompt was abandoned and the
            # answer has nowhere to go. Dropping it is correct -- nothing is
            # waiting, and no tool may be approved on it.
            pass

    threading.Thread(target=_worker, daemon=True, name="kirocrew-permission-prompt").start()
    try:
        return await future
    except asyncio.CancelledError:
        global _stdin_poisoned
        _stdin_poisoned = True
        raise


def _display_command(command: str) -> str:
    """Render what will actually run, for the human deciding whether it may.

    Collapsed to one line and capped: the value is a real shell command, which
    may be a multi-line heredoc or a generated one-liner long enough to push the
    question itself off the screen.
    """
    text = _for_consent(command)
    if len(text) > _MAX_COMMAND_DISPLAY:
        text = f"{text[:_MAX_COMMAND_DISPLAY]}... [truncated]"
    return text


def _target_path(event: LLMEvent) -> str:
    """The file path this call acts on, from the request's own arguments.

    ``raw_tool_params`` is the argument dict the backend sent for the call, not
    model prose about it, so it is the same class of trusted signal as
    ``shell_command`` -- and it is where the gate reads a path from to deny
    ``~/.ssh`` or a write-protected config.

    Resolved through ``hooks.target_paths``, the SAME helper the gate uses, so the
    two cannot drift about which argument names carry a target. An earlier revision
    duplicated the spellings here and claimed parity in a comment; the gate's
    sensitive-path keystone was in fact reading two of the three, so a
    ``filePath`` target was displayed as vetted while never having been gated.

    The FIRST path is shown when a call carries several, with a ``(+N more)``
    count appended so the human is never told one file while consenting to a
    batch — before the extraction became nesting-aware a multi-target batch
    yielded nothing here, so the single-path display was honest by
    construction; now that every nested target is collected, a bare first path
    would under-disclose. The gate denies on ANY of them, so anything forbidden
    has already been refused before this runs; what is left is a disclosure
    choice, and a prompt is a question rather than a manifest.

    Returns ``""`` when the call carries no path, which is the ordinary case for
    a tool that acts on no file. That is deliberately NOT a refusal: most builtin
    calls (a memory write, a tag creation) legitimately have no path, so denying
    on absence would refuse them all to close a gap that only exists for tools
    which DO name a file.
    """
    found = target_paths(event.raw_tool_params)
    if not found:
        return ""
    if len(found) == 1:
        return found[0]
    return f"{found[0]} (+{len(found) - 1} more)"


def _display_path(path: str) -> str:
    """Render a target path for the human deciding whether it may be written.

    Capped and collapsed like a command, and for the same reason: the value is
    attacker-influenceable text on an authorization prompt, so it must not be
    able to push the question off the screen.

    Local paths are NOT redacted, matching the command line above it -- this is
    the operator's own terminal and seeing the real path IS the consent. Only
    credential and exfiltration-URL shapes are scrubbed, by ``_for_consent``.
    """
    text = _for_consent(path)
    if len(text) > _MAX_COMMAND_DISPLAY:
        text = f"{text[:_MAX_COMMAND_DISPLAY]}... [truncated]"
    return text


def _unverifiable_shell(event: LLMEvent) -> bool:
    """True when the request claims to execute a command we cannot verify.

    ``is_shell`` is set ONLY from the trusted cache the preceding ``tool_call``
    populated, so a cache miss leaves it False even for a real shell call --
    and ``shell_command`` returns None whenever ``is_shell`` is False. Gating
    that on the title alone is exactly the bypass the gate exists to prevent:
    the title may be LLM-authored prose over a sensitive command.

    The payload's own ``tool_kind`` is agent-influenced, so it must never WAIVE
    a check -- but reading it to DENY is sound, because an agent that forges
    ``execute`` only earns a refusal. That asymmetry is why the trusted cache
    stays the only thing that can set ``is_shell`` True.

    The cost is a refused call when the cache genuinely missed. For an
    authorization gate that is the correct direction: a refusal the user can
    retry, rather than a command approved on a description of itself.
    """
    if event.is_shell:
        # Trusted signal: the gate's own deny-by-default backstop covers an
        # unrecoverable command from here.
        return False
    # One narrow escape: a trusted MCP transport identity. When the preceding
    # ``tool_call``'s cache write recovered a non-empty server/tool pair from an
    # adapter-authored source (``mcp_identity_trusted`` is set only by that
    # cache-hit path, never from the permission payload), the call is proven
    # MCP-served -- and an MCP-served tool is not a host shell command, so there
    # are no command bytes for this gate to verify. It has to sit ABOVE the
    # payload-``kind`` check below, not only inside the unclassified branch: an
    # adapter may label its MCP approvals ``kind="execute"`` (codex-acp does),
    # and the classified-non-shell call would otherwise be refused on that
    # label alone. A backend that omits ``kind`` on its MCP frames is covered
    # the same way. The ORDER of the two returns is the invariant, not any
    # exclusivity of the flags: a kiro-cli frame with ``kind="execute"`` AND a
    # server name classifies as shell with a trusted identity, so it must hit
    # the ``is_shell`` return above first, where the shell gate's own
    # deny-by-default backstop governs. Moving this escape above that return
    # would let such a frame skip the command-bytes check.
    if event.mcp_identity_trusted and event.mcp_server_name and event.tool_name:
        return False
    # No classification happened AT ALL: the preceding ``tool_call`` carried no
    # resolvable ``kind``, so nothing was cached and ``is_shell`` is the miss
    # default rather than a resolved "not a shell tool". Reading the payload's own
    # ``kind`` here would let an uncached shell request labelled ``read`` past the
    # check, and the human would then be asked to approve a title with no command
    # behind it. An absent classification is not a negative one -- the same
    # distinction ``child_low_fidelity`` already draws on this flag.
    if not event.shell_classified:
        return True
    # Normalised before the shared check so a cosmetic variant still denies --
    # widening a fail-closed test is safe in a way widening an allow is not.
    # ``tool_kind`` is relayed verbatim from ACP, so a backend may supply a
    # non-string (``kind: 1``); coerced here rather than trusted, because an
    # AttributeError on this path would abort the turn without answering the
    # permission request.
    return is_shell_kind(_kind_text(event))


def _kind_text(event: LLMEvent) -> str:
    """The ACP tool kind as comparable text, or ``""`` when it is not usable.

    ACP relays ``toolCall.kind`` verbatim, so the value is agent-influenced and
    need not be a string. Every consumer here compares it as text, and an
    unusable kind must read as absent rather than raise: a raise would leave the
    permission request unanswered, which is the hang this path exists to end.
    An absent kind cannot match the read-only allow-list, so the human is asked.
    """
    kind = event.tool_kind
    return kind.strip().lower() if isinstance(kind, str) else ""


@dataclass(frozen=True)
class _PromptAnswer:
    """What the person at the terminal answered a permission prompt with.

    ``allowed`` is True ONLY for an exact allow token. ``reply`` is non-empty
    only when the person chose ``o`` and typed something: the call is refused
    and that text goes back to the agent as their answer (see
    :func:`_steer_user_reply`). Every other answer is a plain denial.
    """

    allowed: bool
    reply: str = ""


async def _prompt_answer(event: LLMEvent) -> _PromptAnswer:
    """Ask the human, and allow ONLY on an exact allow token.
    The allow tokens are ``y`` and the unadvertised legacy ``a``. Matched
    exactly rather than by first letter: a prefix match reads ``yank`` or
    ``abort`` as an allow, which is the opposite of what the person typing it
    means. Anything else -- an unrecognised word, a blank line, EOF -- denies,
    so the safe answer is the one a user gets by doing nothing. ``t`` (Kiro
    CLI's trust-for-session) denies too, with a notice, because there is no
    session grant here to honour it with.

    The exact ``o`` token asks a second question: a free-text reply the agent
    receives instead of a bare denial ("use the staging bucket instead", "show
    me the diff first"). Choosing it never approves: the call is refused and the
    reply rides along. A blank reply, or EOF, is an ordinary denial -- there is
    nothing to send, and the safe answer is still the do-nothing one.

    A shell call also shows its command, and any call with a trusted identity
    shows that identity. ``title`` is LLM-authored prose, so approving on it
    alone asks the user to consent to a description rather than to what runs --
    the same reason the security gate keys on ``shell_command`` and
    ``mcp_server_name`` rather than the title. Only those non-model-authored
    fields are shown, never the whole tool input: this is the question, not a
    detail panel.
    """
    print(
        f"{_terminal_reset()}\nPermission required: "
        f"{_for_consent(event.title, stream=sys.stdout) or 'tool call'}"
    )
    command = event.shell_command if event.is_shell else None
    if command:
        print(f"Command: {_display_command(command)}")
    # kiro-cli sets these from ``_meta`` for MCP-served calls only, so unlike
    # the title they cannot be chosen by the model to describe the call as
    # something milder than it is.
    if event.mcp_server_name:
        server = _for_consent(event.mcp_server_name, stream=sys.stdout)
        tool = _for_consent(event.tool_name, stream=sys.stdout) or "unnamed tool"
        print(f"MCP tool: {server} / {tool}")
    elif event.tool_name:
        # A builtin (non-MCP) call has no server to name, but ``tool_name`` is
        # still the trusted ``_meta.kiro`` identity rather than model prose. Left
        # unshown, a file-write reaches the human as its title alone, which is
        # the description-not-substance problem the shell and MCP lines exist to
        # avoid.
        print(f"Tool: {_for_consent(event.tool_name, stream=sys.stdout)}")
    # The trusted identity says WHICH tool runs; it does not say what it runs
    # against. ``fs_write`` under a benign title is consent to a verb, and a
    # write to an ordinary valuable file is not disclosed by the verb alone --
    # the gate's sensitive-path and write-protected-config denials cover the
    # named-dangerous paths, so what is left for the human is exactly the file
    # no rule speaks for. Printed for any call that carries a path, not just an
    # edit-kind one: the kind is agent-influenced, and disclosure can only ever
    # inform the decision.
    target = _target_path(event)
    if target:
        print(f"Path: {_display_path(target)}")
    answer = await _read_line(
        f"   [{_ALLOW_KEY}] allow once  [{_DENY_KEY}] deny (default)  "
        f"[{_OTHER_KEY}] other (reply to the agent): "
    )
    choice = answer.strip().lower()
    if choice == _ALLOW_KEY or choice in _LEGACY_ALLOW_KEYS:
        return _PromptAnswer(allowed=True)
    if choice == _TRUST_KEY:
        print(_TRUST_UNSUPPORTED_NOTICE)
        return _PromptAnswer(allowed=False)
    if choice != _OTHER_KEY:
        return _PromptAnswer(allowed=False)
    try:
        reply = await _read_line("   Your reply (the tool will not run; blank to just deny): ")
    except OSError:
        reply = ""  # they already said no: only their words are lost
    return _PromptAnswer(allowed=False, reply=reply.strip())


#: Opens the in-band message carrying the person's ``o`` reply. Distinct from
#: the ``[Kiro Crew host notice]`` tag on purpose: that notice says "this was
#: NOT a user action", and this one is exactly a user action.
_USER_REPLY_TAG = "[Kiro Crew: the user replied to your permission request]"


def _user_reply_notice(title: str, reply: str) -> str:
    """The message the agent reads when the person answered with ``o``.

    *title* is model-authored and redacted here, as every steered title is.
    *reply* is the person's own words and is passed through as typed: it is the
    content they chose to send, the same as a line typed at ``you>``.
    """
    safe_title = _redacted(title) or "tool call"
    return (
        f"{_USER_REPLY_TAG} The user did not approve the tool call "
        f'"{safe_title}", so it did not run -- on kiro-cli its result reads '
        '"User denied tool execution". Instead of a plain approve or deny, they '
        f"answered:\n\n{reply}\n\n"
        "Treat this as the user's answer to that request and continue in this "
        "same turn."
    )


async def _steer_user_reply(provider: LLMProvider, event: LLMEvent, reply: str) -> bool:
    """Deliver the person's ``o`` reply into the RUNNING turn. True when sent.

    The same channel the host-deny notice uses (:mod:`kiro_crew.deny_notice`):
    ACP's permission response carries only an option id, so free text cannot
    ride on the answer itself. Steered while the request is still unanswered,
    the turn is provably in flight, so the message is queued and the model reads
    it right after the refused tool resolves -- inside the same turn.

    Gated on ``supports_refusal_steer``, not ``supports_steer``: a harness can
    take a mid-turn message and still discard one sent while a refused call is
    being answered. False -- no capability, a steer failure, the bound expiring
    -- means the reply did not reach the model, and the caller sends it as the
    next message instead of losing it. ``CancelledError`` propagates under the
    prompt's own session-abort contract (see :func:`_answer_permission`).
    """
    return await steer_notice_into_refused_turn(
        provider, _user_reply_notice(event.title or "", reply), origin=STEER_ORIGIN_USER
    )


async def _audit_off_loop(
    gate: _ToolGate,
    event: LLMEvent,
    outcome: str,
    *,
    error: str = "",
    critical: bool = False,
    metadata: dict[str, str] | None = None,
) -> None:
    """Await :func:`_audit` on a worker thread.

    ``critical`` selects SEL's audit-or-deny contract: the event is written
    synchronously and a persistence failure is RE-RAISED so the caller can refuse
    the action rather than let it run unaudited. Only the approval path passes it
    -- see :func:`_answer_permission`.

    ``sel()`` initializes the audit log on first use -- opening it, and reading
    it to recover the running HMAC chain -- so the first permission of a fresh
    chat pays a filesystem cost inside this call, and slow or corrupt storage
    makes it an unbounded one. This coroutine shares its loop with the ACP
    reader and stderr-drain tasks, exactly as ``on_tool_call`` does, so the same
    off-loop treatment applies for the same reason: a blocking write here stops
    draining the backend and freezes the turn the audit is about.

    Used on EVERY decision path, including the cancellation teardown, which wraps
    it in :func:`asyncio.shield` so the record still lands if another
    cancellation arrives mid-write. No caller audits synchronously on the loop.
    """
    await asyncio.to_thread(
        _audit, gate, event, outcome, error=error, critical=critical, metadata=metadata
    )


async def _audit_refusal(
    gate: _ToolGate, event: LLMEvent, *, error: str, metadata: dict[str, str] | None = None
) -> None:
    """Audit a REFUSAL without letting the audit become the outcome.

    Every caller goes on to ``reject_tool``, and that call is what ends the turn:
    the backend holds it open until the request is answered. So an exception from
    the audit must not escape, or it skips the rejection and abandons the request
    unanswered -- the hang this whole path exists to end, reached by way of the
    bookkeeping rather than the decision.

    ``critical`` is deliberately NOT used here, and the asymmetry with the approval
    path is the point. Audit-or-deny only has meaning where the alternative is
    EXECUTION; a refusal is already refusing, so a lost record cannot authorize
    anything. Refusal paths therefore fail safe when bookkeeping is unavailable.
    """
    try:
        await _audit_off_loop(gate, event, "denied", error=error, metadata=metadata)
    except Exception:
        # Warning, not debug: an audit sink that cannot record refusals is an
        # operational fault worth seeing, even though it must not stop the refusal.
        logger.warning("SEL audit failed for a refusal; refusing anyway", exc_info=True)


async def _refuse_host_deny(
    provider: LLMProvider,
    gate: _ToolGate,
    event: LLMEvent,
    *,
    error: str,
    cause: str,
    reason: str,
    metadata: dict[str, str] | None = None,
) -> None:
    """Refuse a request the HOST declined, and tell the model so first.

    kiro-cli hands the model "User denied tool execution" for every rejection,
    which is false on every path through here: the person at the terminal was
    never asked, or said yes. Without a correction the reply they read next
    apologises for a refusal they never made, contradicting the notice printed
    above it. The in-band notice is steered while the request is still
    unanswered, which is what gets it queued into the running turn (see
    ``kiro_crew.deny_notice``).

    Audit first, then the notice, then the wire. *cause* and *reason* are what
    the MODEL reads; the audit carries only the stable *error* code, and the
    terminal notice each caller prints afterwards is the person's. Best-effort:
    a backend without a steer channel, or a steer that fails, leaves the reject
    exactly as it was. A cancellation inside the steer still answers the wire
    without waiting on it (``_steer_host_deny`` schedules the reject and
    re-raises), so the session-abort contract is unchanged.

    The person's own refusal must NOT come through here: there kiro-cli's
    wording is the truth.
    """
    reject_kwargs = host_reject_kwargs(event, reason, cause=cause)
    await _audit_refusal(gate, event, error=error, metadata=metadata)
    await _steer_host_deny(provider, event, reason, cause=cause, reason_sent=bool(reject_kwargs))
    await provider.reject_tool(event.request_id, **reject_kwargs)


async def _reject_internal_failure(
    provider: LLMProvider,
    gate: _ToolGate,
    event: LLMEvent,
    *,
    error: str,
    cause: str,
    reason: str,
    notice: str,
) -> None:
    """Answer a request whose gate or consent UI failed before a decision.

    The audit is best-effort because the safe outcome is already a refusal. The
    transport response comes before the notice so a broken output stream cannot
    leave the backend waiting on a question nobody can answer.
    """
    await _refuse_host_deny(provider, gate, event, error=error, cause=cause, reason=reason)
    _print_permission_notice(notice)


def _audit(
    gate: _ToolGate,
    event: LLMEvent,
    outcome: str,
    *,
    error: str = "",
    critical: bool = False,
    metadata: dict[str, str] | None = None,
) -> None:
    """Record a permission decision in the SEL audit log.

    ``critical`` is SEL's audit-or-deny flag: it writes synchronously and raises
    on a persistence failure instead of swallowing it in the background writer.

    Callers on the event loop must go through :func:`_audit_off_loop`; this
    function performs blocking I/O.

    Called BEFORE the matching ``approve_tool``/``reject_tool``: a transport
    failure must not be able to erase the record of a security decision that was
    already made.

    ``error`` is a stable machine code, never a gate reason: a reason carries
    the path or command that triggered it, and an audit record is not a place to
    copy the thing being protected.

    The tool identity prefers ``event.tool_name`` -- the canonical,
    non-model-authored name from ``_meta.kiro`` -- and falls back to the
    LLM-authored title only when the backend supplies none.

    For an MCP call that name is unique only WITHIN its server, so two servers
    exposing the same tool name would otherwise produce indistinguishable
    records. The canonical ``@server/tool`` reference carries both halves. It is
    used in preference to an ``mcp__server__tool`` composition because that form
    re-splits on the last ``__``, so a server or tool name containing ``__``
    collapses two distinct identities onto one string.

    Whichever identity wins is scrubbed before it is logged, as is the kind:
    these fields are served over ``/api/sel/events`` and the SEL writer does not
    redact for its callers, so a credential embedded in a tool name would
    otherwise be persisted and exposed.
    """
    identity = mcp_identity_ref(event.mcp_server_name, event.tool_name)
    # Redact whatever identity wins, not just the title branch. These fields reach
    # ``/api/sel/events``, and ``log_tool_invocation`` does not scrub for its
    # callers, so a credential-bearing tool name or kind would be persisted
    # verbatim. Scrubbing is lossless for an ordinary identity -- it only rewrites
    # credential and exfiltration-URL shapes -- so the canonical ``@server/tool``
    # precision is preserved. The kind is normalised first: it is relayed verbatim
    # from ACP and may not even be a string.
    subject = _for_audit(identity or event.tool_name or event.title)
    sel().log_tool_invocation(
        session_key=gate.session_key,
        agent=gate.agent or _DEFAULT_KIRO_AGENT,
        source=_CLI_SEL_SOURCE,
        tool_name=subject or "unknown",
        tool_kind=_for_audit(_kind_text(event)),
        outcome=outcome,
        request_id=event.request_id,
        error=error,
        metadata=metadata,
        critical=critical,
    )


async def _spec_hook_refusal(
    provider: LLMProvider, gate: _ToolGate, event: LLMEvent, hooks: ChannelTurnHooks | None = None
) -> str | None:
    """Why the running agent spec's own PreToolUse hooks refuse *event*, or ``None``.

    Asked only where Crew runs the spec's hooks (KAS and the other backends whose
    harness never receives them); there the projection sends every call such a hook
    covers here. The agent-channel member's gate (:mod:`kiro_crew.channel_spec_hooks`):
    the spec's hooks alone, through an empty store, so the CLI runs none of the Hooks
    page's, and a spec that cannot be read refuses. *hooks* are the ones the turn
    read (:mod:`kiro_crew.cli_chat_spec_hooks`); ``None`` reads the spec here.
    """
    # Deferred, as in messaging.tool_hooks: the agent_sdk package reaches acp.client.
    from kiro_crew.agent_sdk.capabilities import capabilities_of
    from kiro_crew.agent_sdk.spec_hooks import running_agent, turn_spec_hooks
    from kiro_crew.channel_spec_hooks import pre_tool_refusal

    if not capabilities_of(provider).crew_fires_spec_hooks:
        return None
    if hooks is not None:
        spec = hooks.spec
    else:
        spec = await turn_spec_hooks(provider, running_agent(provider, gate.kiro_agent))
    return await pre_tool_refusal(spec, provider, event, gate.session_key)


async def _answer_permission(
    provider: LLMProvider,
    event: LLMEvent,
    *,
    interactive: bool,
    gate: _ToolGate | None = None,
    undelivered_replies: list[str] | None = None,
    hooks: ChannelTurnHooks | None = None,
) -> None:
    """Answer a pending permission request so the backend can resume the turn.

    *undelivered_replies* collects an ``o`` reply that could not be steered into
    the running turn (no steer channel, or the steer failed), so the caller can
    send it as the next message rather than drop what the person typed.

    Answering one is an authorization decision, so Kiro Crew's own PreToolUse
    gate runs first and a human is asked only about what survives it. That gate
    is the shared :class:`~kiro_crew.hooks.HookManager` -- sensitive paths, the
    built-in denied commands, the governance ceiling -- never a second copy of
    those rules living here. It is fed the event's NON-model-authored fields,
    not just ``title``: for a shell tool the title may be an LLM-authored
    description, so a dangerous command behind a benign label is exactly what
    keying on the title alone would let through (see ``AcpEvent.shell_command``).
    The agent spec's own PreToolUse hooks answer next (:func:`_spec_hook_refusal`).

    Its verdict is a deny CEILING: ``TOOL_AUTO_APPROVE`` still asks, because
    honouring it here would add a second path that runs a tool with no human
    confirmation. There is no persistent-approval option either -- ``always``
    asks the backend to stop SENDING these requests, and a request never sent is
    a call this gate never sees and never audits.

    The answer always goes through the provider's ``approve_tool`` /
    ``reject_tool``: the ACP layer records the option ids the agent advertised
    for this request, and those differ per backend.

    Every interpolated field is made representable in its destination stream by
    :func:`_for_consent`, independently of the stream's configured error handler.
    This covers strict UTF-8 and legacy Windows codepages as well as CPython's
    usual ``backslashreplace`` stderr. A gate, prompt, render, or audit failure
    always becomes an explicit rejection; only cancellation keeps the existing
    session-abort contract, where provider teardown owns the pending request.
    """
    gate = gate or _build_tool_gate()
    title = event.title or "tool call"
    if hooks is not None:
        # First, so a call refused on any path below still fires its PostToolUse
        # matched by the id the request names (KAS states ``fs_write`` only here).
        hooks.note_permission_request(event)

    # Fail-close FIRST for a child event with unverified context: opting into
    # the child-fidelity contract (``child_fidelity_aware`` in ``_chat``) makes
    # the session handle deliver EVERY low-fidelity child permission request
    # here, not just the MCP-served ones this consumer can present honestly. A
    # child edit whose parameters never reached the cache would render a prompt
    # with no Path line -- an approval that executes an undisclosed write. The
    # trusted-transport identity is the one context that survives an empty
    # params cache (the ``_meta.kiro`` pair is backend-authored and shown to
    # the human), so it is the admission boundary: everything else keeps the
    # rejection semantics the handle itself applies to fidelity-unaware
    # consumers. This is exactly the boundary
    # ``AcpEvent.child_unconditional_grant_eligible`` hoists for the grant
    # paths, so consume the property rather than re-spelling it.
    if not event.child_unconditional_grant_eligible:
        await _refuse_host_deny(
            provider,
            gate,
            event,
            error=_CHILD_UNVERIFIED_CODE,
            cause=DENY_CAUSE_POLICY,
            reason=(
                "it came from a subagent without verifiable security context, "
                "so it cannot be shown for approval"
            ),
        )
        try:
            safe_title = _for_consent(title, stream=sys.stderr)
            _print_permission_notice(
                f"\nDenied automatically: {safe_title} came from a subagent "
                "without verifiable security context.\n"
                "   Ask the agent to retry the tool call."
            )
        except Exception:
            logger.warning("Could not prepare the CLI child-denial notice", exc_info=True)
        return

    # Off-loop: the gate resolves the active governance profile, which stats and
    # reads ``profiles/`` on the way to a verdict. That is a filesystem walk, not
    # computation, and this coroutine shares its loop with the ACP reader and
    # drain tasks -- on slow or network storage a synchronous call here stalls the
    # whole session, not just this prompt.
    # Deferred: the agent_sdk package reaches acp.client.
    from kiro_crew.agent_sdk import is_claude_file_write

    try:
        decision = await asyncio.to_thread(
            gate.hooks.on_tool_call,
            event.title,
            session_key=gate.session_key,
            agent=gate.agent,
            tool_kind=_kind_text(event),
            raw_params=event.raw_tool_params,
            diff_path=event.diff_path,
            command=event.shell_command,
            is_shell=event.is_shell,
            mcp_server_name=event.mcp_server_name,
            mcp_tool_name=event.tool_name,
            mcp_identity_trusted=event.mcp_identity_trusted,
            spawn_target=event.spawn_target,
            subagent_tool=names_subagent_tool(event),
            # The KAS spec's own deny-all-but restrictions. Only refusals, so
            # they travel here although the spec's grants do not: dropping them
            # would let an answered prompt run what the spec refuses.
            spec_shell_allowlist=getattr(event, "spec_shell_allowlist", None),
            spec_write_allowlist=getattr(event, "spec_write_allowlist", None),
            spec_write_cwd=getattr(event, "spec_write_cwd", "") or "",
            session_cwd=getattr(event, "session_cwd", "") or "",
            # Puts a claude NotebookEdit before that write allowlist.
            stated_file_write=is_claude_file_write(getattr(event, "harness_tool_id", "") or ""),
            scratch_binding=getattr(event, "scratch_binding", "") or "",
            # Lifts the shell allowlist only for a read-only command, as above.
            spec_shell_readonly=getattr(event, "spec_shell_readonly", False) is True,
            # A Bot worker's denies nobody judges: a refusal too.
            spec_unjudged_denies=getattr(event, "spec_unjudged_denies", ()) or (),
        )
        spec_refusal: str | None = None
        if decision.action != TOOL_DENY:
            spec_refusal = await _spec_hook_refusal(provider, gate, event, hooks)
    except Exception:
        logger.warning("CLI permission gate failed; refusing the request", exc_info=True)
        await _reject_internal_failure(
            provider,
            gate,
            event,
            error=_GATE_FAILURE_CODE,
            cause=DENY_CAUSE_HOOK_ERROR,
            reason="the CLI's security gate raised while deciding this call",
            notice=(
                "\nDenied automatically: the security gate could not verify this tool call.\n"
                "   Fix the gate error, then retry the tool call."
            ),
        )
        return
    if decision.action == TOOL_DENY:
        # Not a question for the user: a policy denial is not theirs to
        # override from here. The audit carries a stable code; the reason is
        # for the person at the terminal, and is sanitised on the way there.
        await _refuse_host_deny(
            provider,
            gate,
            event,
            error=_HOOK_DENY_CODE,
            cause=DENY_CAUSE_POLICY,
            reason=decision.reason or "blocked by security policy",
            metadata={"rule_id": decision.tier} if decision.tier else None,
        )
        try:
            reason = (
                _for_consent(decision.reason, stream=sys.stderr) or "blocked by security policy"
            )
            safe_title = _for_consent(title, stream=sys.stderr)
            _print_permission_notice(f"\nBlocked by security policy: {safe_title} -- {reason}")
        except Exception:
            logger.warning("Could not prepare the CLI policy-denial notice", exc_info=True)
        return
    if spec_refusal is not None:
        # The agent's own guard refused it, as kiro-cli would before asking anyone.
        await _refuse_host_deny(
            provider,
            gate,
            event,
            error=_SPEC_HOOK_CODE,
            cause=DENY_CAUSE_POLICY,
            reason=spec_refusal,
        )
        try:
            reason = _for_consent(spec_refusal, stream=sys.stderr)
            safe_title = _for_consent(title, stream=sys.stderr)
            _print_permission_notice(
                f"\nBlocked by the agent's PreToolUse hooks: {safe_title} -- {reason}"
            )
        except Exception:
            logger.warning("Could not prepare the CLI hook-denial notice", exc_info=True)
        return

    if _unverifiable_shell(event):
        # Refusing to ASK, not a gate rejection: with no trusted shell signal
        # the only thing left to show the human is the LLM-authored title, and
        # consent to a description is not consent to what runs.
        await _refuse_host_deny(
            provider,
            gate,
            event,
            error=_UNVERIFIED_SHELL_CODE,
            cause=DENY_CAUSE_POLICY,
            reason=(
                "what it runs could not be verified, so it cannot be shown for "
                "approval by its description alone"
            ),
        )
        try:
            safe_title = _for_consent(title, stream=sys.stderr)
            # Name what actually failed. A request whose kind reads as a command
            # claimed one; a request with no classification at all claimed
            # nothing, and saying it did sends the reader after the wrong defect.
            if is_shell_kind(_kind_text(event)):
                what = "claims to run a command, but its command could not be verified"
            else:
                what = "could not be identified as a known tool call, so it cannot be verified"
            _print_permission_notice(
                f"\nDenied automatically: {safe_title} {what}.\n"
                "   Ask the agent to retry the tool call."
            )
        except Exception:
            logger.warning("Could not prepare the CLI shell-denial notice", exc_info=True)
        return

    try:
        can_prompt = _can_prompt(interactive)
    except Exception:
        logger.warning("CLI permission prompt availability check failed", exc_info=True)
        await _reject_internal_failure(
            provider,
            gate,
            event,
            error=_PROMPT_FAILURE_CODE,
            cause=DENY_CAUSE_APPROVAL_UNDELIVERABLE,
            reason="the terminal permission prompt could not be opened",
            notice=(
                "\nDenied automatically: the permission prompt could not be opened.\n"
                "   Retry from a usable terminal."
            ),
        )
        return

    if not can_prompt:
        await _refuse_host_deny(
            provider,
            gate,
            event,
            error=_NONINTERACTIVE_CODE,
            cause=DENY_CAUSE_APPROVAL_UNDELIVERABLE,
            reason="this CLI invocation has no terminal to ask the person for approval",
        )
        try:
            safe_title = _for_consent(title, stream=sys.stderr)
            _print_permission_notice(
                f"\nDenied automatically: {safe_title} needs approval, "
                "and this invocation cannot ask.\n"
                "   Run `kirocrew chat` from a terminal to approve tool calls."
            )
        except Exception:
            logger.warning("Could not prepare the CLI noninteractive-denial notice", exc_info=True)
        return

    try:
        answer = await _prompt_answer(event)
    except (StdinPoisonedError, asyncio.CancelledError):
        # The BACKEND is deliberately not answered here. Answering means awaiting
        # a transport, and a wedged one would park this teardown on a call that
        # may never return, so the Ctrl-C that asked for it could never land. The
        # provider is torn down with the session, so the unanswered request dies
        # with it.
        #
        # The AUDIT is a different matter, and the transport rule above does NOT
        # cover it. It is not a
        # transport: it is local SEL I/O with a bounded caller, and running it
        # synchronously here blocks the loop -- which still owns the ACP reader
        # and stderr-drain tasks -- for as long as the audit store takes. Cold
        # ``sel()`` initialization replays the log to recover the HMAC chain, so
        # on slow storage that is exactly the freeze this whole path exists to
        # end, just relocated to the exit.
        #
        # Shielded because this record is the one that distinguishes "the session
        # died with the question unanswered" from "the user said no", and that is
        # the harder of the two for an audit reader to reconstruct. A plain await
        # would be re-cancelled the moment another cancellation arrives and the
        # record would be dropped; the shield lets the write run to completion on
        # its worker thread regardless. ``CancelledError`` from the shielded wait
        # is therefore expected rather than exceptional -- it is caught so the
        # bare ``raise`` below still re-delivers the ORIGINAL cancellation.
        try:
            await asyncio.shield(_audit_off_loop(gate, event, "denied", error=_ABORTED_CODE))
        except asyncio.CancelledError:
            logger.debug("SEL audit outlived the cancelled turn; it completes off-loop")
        except Exception:  # pragma: no cover - an audit failure must not mask it
            logger.debug("SEL audit failed during teardown", exc_info=True)
        raise
    except Exception:
        logger.warning("CLI permission prompt failed; refusing the request", exc_info=True)
        await _reject_internal_failure(
            provider,
            gate,
            event,
            error=_PROMPT_FAILURE_CODE,
            cause=DENY_CAUSE_APPROVAL_UNDELIVERABLE,
            reason="the terminal permission prompt could not be rendered or read",
            notice=(
                "\nDenied automatically: the permission prompt could not be rendered or read.\n"
                "   Retry the tool call from a usable terminal."
            ),
        )
        return

    if answer.allowed:
        # AUDIT-OR-DENY, and only here. ``critical=True`` writes the record
        # synchronously and re-raises a persistence failure (read-only SEL file,
        # full disk) instead of letting the background writer swallow it. Without
        # it an unwritable log means the tool RUNS while the only record that a
        # human authorized it is silently dropped -- the one outcome on this
        # surface that cannot be reconstructed afterwards, because the consent was
        # a keystroke that left no other trace.
        #
        # The failure is converted to a REFUSAL here rather than allowed to
        # propagate. Letting it escape ``_answer_permission`` would abandon the
        # request unanswered, and the backend holds the turn open until it is
        # answered -- the exact hang this whole path exists to end. So an audit
        # failure denies the call, which is the same direction the gate fails in.
        #
        # ``error`` is a distinct code, not ``user_denied``: the operator said
        # yes, and an audit reader must not be told they refused. That record is
        # best-effort by necessity -- the writer that just failed is the only one
        # available -- so it is attempted and its own failure only logged.
        try:
            await _audit_off_loop(gate, event, OUTCOME_PENDING_APPROVAL, critical=True)
        except Exception:
            logger.warning("SEL audit unwritable; refusing the approved call", exc_info=True)
            await _refuse_host_deny(
                provider,
                gate,
                event,
                error=_UNAUDITABLE_CODE,
                cause=DENY_CAUSE_AUDIT_UNAVAILABLE,
                reason=(
                    "the person approved it, but the security event log could not "
                    "record the approval"
                ),
            )
            try:
                safe_title = _for_consent(title, stream=sys.stderr)
                _print_permission_notice(
                    f"\nDenied automatically: {safe_title} was approved, but the "
                    "decision could not be recorded.\n"
                    "   Fix the security event log, then retry the tool call."
                )
            except Exception:
                logger.warning("Could not prepare the CLI audit-denial notice", exc_info=True)
            return
        approval_sent = await provider.approve_tool(event.request_id)
        outcome = OUTCOME_REJECTED_TRANSPORT_FLOOR if approval_sent is False else "allowed"
        await _audit_off_loop(gate, event, outcome)
    else:
        # Deliberately NOT critical, and the asymmetry is the point: this call is
        # already being refused, so a lost record cannot authorize anything. Making
        # the deny paths audit-or-deny would trade availability for no security
        # gain -- it would turn a refusal into an error. Fail-closed only has
        # meaning where the alternative is execution.
        #
        # The one bare reject in this module: the person said no, so kiro-cli's
        # "User denied tool execution" is true and no host notice is owed.
        #
        # An ``o`` reply is the same human refusal with the person's own words
        # attached. Audit first (the record cannot be erased by a transport
        # failure), then the reply -- steered while the request is still
        # unanswered so it lands in THIS turn -- then the wire.
        reply = answer.reply
        await _audit_refusal(gate, event, error=_USER_REPLY_CODE if reply else _USER_DENY_CODE)
        if reply and not await _steer_user_reply(provider, event, reply):
            if undelivered_replies is not None:
                undelivered_replies.append(reply)
        await provider.reject_tool(event.request_id)


async def _send_and_print(
    provider: LLMProvider,
    message: str,
    *,
    interactive: bool = False,
    gate: _ToolGate | None = None,
    new_session: bool = False,
    result: ChatResult | None = None,
) -> None:
    """Stream a single message to stdout, handling errors and timeouts.

    *result* (``--json``) takes what plain mode prints; a failure raises ChatTurnFailed.

    ``interactive`` says whether the caller is the REPL, which may stop and ask
    a human, or single-message mode, which may not. It is passed explicitly
    rather than inferred from a TTY check: only the caller knows which command
    mode is running, and ``-m`` is non-interactive even from a terminal.

    ``gate`` is the security gate permission requests are decided against. None
    builds the process default on first use, so a caller that never sees a
    request pays nothing for it.

    Where Crew fires the agent spec's hooks (KAS and the other backends whose
    harness never receives them), the message fires them through
    :mod:`kiro_crew.cli_chat_spec_hooks`; *new_session* says the message is the
    first of a session, which fires ``AgentSpawn`` and prints the spec's notices.
    """
    from kiro_crew.cli_chat_spec_hooks import start, stop, switched
    from kiro_crew.messaging.driver import _SteeringMarkerFilter, drop_steering_acks

    session_key = gate.session_key if gate is not None else _CLI_SESSION_KEY
    hooks, message = await start(
        provider,
        session_key,
        gate.kiro_agent if gate is not None else "",
        message,
        new_session=new_session,
    )
    # The reply as the model wrote it, with a refusal hop's refused text cut
    # (``RefusalHopText``): what the Stop hook reads and ``--json`` hands over.
    reply, refusal = "", RefusalHopText()
    # ``o`` replies the backend could not take mid-turn. Sent as the next message
    # once this turn ends, so what the person typed still reaches the agent.
    undelivered: list[str] = []
    # A quoted directive marker line is protocol: held to its newline, then dropped.
    quoted = QuotedDirectiveFilter()
    notes = _SteeringMarkerFilter()
    # Printed, the reply goes without its control codes; ``--json`` gets it as written.
    # A code a chunk leaves running is held for the next one (``streamed_terminal_text``).
    held = ""

    def emit(text: str, *, end: bool = False) -> None:
        """Print *text*, or collect it for ``--json``; *end* drops a code still unfinished."""
        nonlocal held
        if result is None:
            shown, held = streamed_terminal_text(held, text, end=end)
            print(shown, end="", flush=True)
        else:
            result.parts.append(text)

    try:
        # A call whose own silence timer ends the prompt is handed back to the
        # model inside this turn, on the same session (``acp.timed_out_continuation``).
        # Each prompt's opening alternation placeholder is dropped (``drop_echo``), and
        # so is the backend's note on a message it took mid-turn (``drop_steering_acks``).
        async for event in continue_timed_out_calls(
            lambda prompt: drop_steering_acks(drop_echo(provider.stream(prompt)), notes), message
        ):
            before = reply
            reply = refusal.fold(event, reply)
            if len(reply) != len(before) and event.kind in (EVENT_MODEL_FALLBACK, EVENT_COMPLETE):
                # A refusal hop cut the refused text, or a refusal terminal put it back.
                if result is not None:
                    quoted = _restream(result, reply)
                elif event.kind == EVENT_MODEL_FALLBACK:
                    # Printed already, so it is ended where it stands and called out.
                    emit(quoted.flush() + "\n", end=True)
                    print(REFUSAL_HOP_NOTE, file=sys.stderr)
                else:
                    print(REFUSAL_KEPT_NOTE, file=sys.stderr)
            if event.kind == EVENT_TEXT_CHUNK:
                reply += event.text
                if result is not None and is_tool_interrupted_marker(event.text):
                    result.note_interrupted()
                emit(quoted.feed(event.text))
            elif event.kind == EVENT_AGENT_SWITCHED and hooks is not None:
                hooks = await switched(provider, hooks, event)
            elif event.kind == EVENT_TOOL_CALL:
                # The call ends the line the quoted-marker filter holds, as in the
                # channel driver: a marker quoted just before it is dropped, not run
                # into the text after the call, where it does not read as a marker.
                emit(quoted.flush())
                if hooks is not None:
                    await hooks.on_tool_call(event)
            elif event.kind == EVENT_TOOL_RESULT and hooks is not None:
                await hooks.on_tool_result(event)
            elif event.kind == EVENT_SUBAGENT_ACTIVITY and hooks is not None:
                # A native sub-agent's finished call: its PostToolUse, as for the turn's own.
                await hooks.on_child_result(event)
            elif event.kind == EVENT_PERMISSION_REQUEST:
                emit(quoted.flush(), end=True)  # the held text goes above the prompt
                # The backend holds the turn open until this is answered, so an
                # unhandled request is not a missed prompt -- it is a turn that
                # never ends.
                await _answer_permission(
                    provider,
                    event,
                    interactive=interactive,
                    gate=gate,
                    undelivered_replies=undelivered,
                    hooks=hooks,
                )
            elif event.kind == EVENT_COMPLETE:
                emit(quoted.flush(), end=True)
                if result is not None:
                    result.completion = event
                # The text was printed as it streamed, so the error carries
                # none: the timeout branch below must not print it twice.
                unfinished = unfinished_turn_error(event, "")
                if unfinished is not None:
                    raise unfinished
                if hooks is not None:
                    await stop(hooks, reply, str(event.stop_reason or ""))
                break
        if result is None:
            # A stream that ended without a complete event, and the newline.
            emit(quoted.flush() + "\n", end=True)
        else:
            result.end_turn()
    except AcpTimeoutError as e:
        if e.partial_output and result is None:
            held = ""  # a code the stream left unfinished must not run into this text
            quoted = QuotedDirectiveFilter()  # and a line it held is in this text
            emit(e.partial_output + "\n", end=True)
        print("\n⏱️  Response timed out.", file=sys.stderr)
        if result is not None:
            raise result.fail(TIMEOUT, str(e)) from None
        sys.exit(1)
    except AcpError as e:
        print(f"\n❌ {for_terminal(str(e))}", file=sys.stderr)
        if result is not None:
            kind = SANDBOX if is_sandbox_init_failure(e) else BACKEND
            raise result.fail(kind, str(e)) from None
        sys.exit(1)
    finally:
        # The held text arrived too, also when Ctrl-C ends the turn.
        emit(quoted.feed(notes.finish()) + quoted.flush())
        if result is not None:  # the model is read as the turn ends
            result.note_model(provider)
    if undelivered:
        print(
            "↪ This backend could not take your reply mid-turn; sending it as your next message.",
            file=sys.stderr,
        )
        await _send_and_print(
            provider, "\n\n".join(undelivered), interactive=interactive, gate=gate
        )


def _repl_compact_at(cfg: KiroCrewConfig, agent: str) -> tuple[float, bool]:
    """The REPL's compaction point for a run of *agent*, and whether its crew declared it.

    The crew the run resolves to (the provider factory's rule) may declare its
    own number; otherwise the global ``session.autocompact_pct`` applies.
    """
    declared = crew_autocompact_pct(cfg, resolve_crew_identity(cfg, agent, None))
    return (cfg.session.autocompact_pct, False) if declared is None else (declared, True)


async def _interactive(
    provider: LLMProvider,
    cfg: KiroCrewConfig,
    *,
    gate: _ToolGate | None = None,
    agent: str = "",
    context: CliSessionContext | None = None,
    run: ChatRun | None = None,
    work_dir: str = "",
) -> None:
    """REPL loop — read user input, stream responses, auto-compact at configured threshold.

    *work_dir* is the folder the agent works in, which the start text names.

    The threshold is the one the run's crew declares (``agents.<name>.autocompact_pct``),
    resolved from *agent* by the same rule the provider factory keys the run on,
    else the global ``session.autocompact_pct``, which leaves KAS to compact itself.

    *context* builds the first message of each session on a harness other than
    kiro-cli and KAS: the first turn's, the first after a compaction restart or a
    history-clearing command, and the first after the provider's
    ``context_incarnation`` changed, since each of those sessions holds none of it.
    """
    print(BANNER)
    print()

    if work_dir:
        # An escape, not the "?" an ASCII-only stdout prints, still says which folder it is.
        encoding = sys.stdout.encoding or "utf-8"
        shown = safe_terminal_line(work_dir).encode(encoding, "backslashreplace").decode(encoding)
        print(f"Working directory: {shown}")
    print("Type your message (Ctrl+D or 'exit' to quit)\n")

    # ``provider.context_incarnation`` after the last turn that carried the
    # context; ``None`` until one does, and again once the session drops it.
    delivered_to: object | None = None
    # The next message opens a session: the first, and the first after a restart.
    new_session = True
    while True:
        # A cancelled permission prompt left a reader on stdin that this call
        # would race for the user's keystrokes, so the session ends here instead
        # of silently losing lines to it.
        _require_usable_stdin()
        # The prompt blocks this loop, and with it the end of an engine a start gave up.
        await given_up_engines_ended()
        try:
            message = input("you> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nBye! 👻")
            break

        if not message:
            continue
        if message.lower() in ("exit", "quit", "/exit", "/quit", ":q"):
            print("Bye! 👻")
            break

        built: str | None = None
        if context is not None and context.owed(provider, delivered_to):
            built = await context.first_message(provider, message)
        await _send_and_print(
            provider, built or message, interactive=True, gate=gate, new_session=new_session
        )
        new_session = False
        await note_turn(run, provider, message)
        if built is not None:
            delivered_to = provider.context_incarnation
        elif context is not None and context.clears_history(message):
            delivered_to = None

        # Check context usage — compact and restart if needed
        pct = provider.context_usage_pct()
        compact_at, declared = _repl_compact_at(cfg, agent)
        # The global threshold leaves a self-compacting harness (KAS) alone, like the dashboard.
        harness = getattr(provider, "harness_managed_compaction_backend", None)
        left_to_harness = not declared and isinstance(harness, str) and bool(harness)
        needs_compact = pct >= compact_at and not left_to_harness
        # Warn one margin BELOW the compaction point. An absolute warn level
        # would be dead code here: the compact arm is tested first and claims
        # the range above the threshold, except for a harness left to itself.
        warn_at = compact_at - CONTEXT_WARN_MARGIN_PCT

        if needs_compact:
            reason = f"context at {pct:.0f}%"
            print(f"\n🔄 Compacting — {reason}", file=sys.stderr)
            # The restart below is what frees the context; a backend that cannot
            # serve /compact would only read the command as text first.
            if not compact_unsupported_backend(provider):
                try:
                    await start_compaction(provider)
                except Exception:
                    pass
            await provider.shutdown()
            await provider.start()
            delivered_to = None
            new_session = True
        elif warn_at > 0 and pct >= warn_at:
            print(f"\n⚠️  Context at {pct:.0f}%", file=sys.stderr)

        print()


def _ensure_default_agent_in_config() -> None:
    """Ensure config.json includes a default Kiro Crew agent for fresh installs.

    Through :func:`update_config_locked` so the seed shares the advisory
    ``<path>.lock`` with every other config writer. The read that decides
    whether to seed has to happen INSIDE that lock: a dashboard or
    ``kirocrew config set`` write landing between an outside read and this
    write would be replaced by a document that never saw it.
    """

    def _seed(data: dict) -> dict | None:
        if data.get("agents"):
            # Another writer already seeded, or the operator has agents of
            # their own: returning None skips the write entirely rather than
            # rewriting the file with identical bytes.
            return None
        data["agents"] = {
            "default": {
                "kiro_agent": "kirocrew",
                "workspace": "default",
                "memory_store": "default",
            }
        }
        data["default_agent"] = "default"
        return data

    try:
        # stamp_meta=False: this seed is a delta, and the writer it replaced
        # stamped nothing. Adding a meta block here would make a fresh install's
        # first chat rewrite a key this function does not own.
        update_config_locked(config_path(), mutate=_seed, stamp_meta=False)
    except ConfigReadError:
        # Unchanged semantics: fail closed. Seeding over an unreadable config
        # would drop every other setting it holds.
        logger.warning("Skipping default-agent seed: config unreadable")
