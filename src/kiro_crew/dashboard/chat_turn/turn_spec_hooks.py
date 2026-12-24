"""A dashboard turn's spec hooks and agent notices: reading the hooks the session's agent spec
declares, firing each hook event for the turn (``_fire``), and the welcome, run-nowhere and
withheld-hooks notice rows; and the Stop hook with the continuations it and a tool refusal
queue, and the reply's linked-Slack mirror and channel-neutral leg (``_turn_stop_hook``)."""

from __future__ import annotations

import asyncio
import functools
from typing import TYPE_CHECKING, Any

from kiro_crew.agent_files import is_kirocrew_default_agent, is_owned_agent_name
from kiro_crew.agent_sdk.backends import ACP_BACKENDS_CREW_ENFORCES_SPEC_TOOLS_SETTINGS
from kiro_crew.agent_sdk.hook_file_conversion import unread_hook_file_matchers
from kiro_crew.agent_sdk.kas_engine import (
    discards_mcp_oauth,
    oauth_version_features,
    sends_mcp_client_secret,
)
from kiro_crew.agent_sdk.kas_telemetry_notice import notice_gets_row
from kiro_crew.agent_sdk.spec_hooks import (
    _MAX_SPEC_HOOKS,
    CRON_SESSION_KEY_PREFIX,
    OverlongHookCommand,
    crew_fired_spec_hooks,
    kas_hook_checkout,
    kas_project_hooks_state,
    kas_session_folder,
    merge_user_hook_files,
    observer_spec_hooks,
    overlong_spec_hook_commands,
    post_tool_matchers_no_builtin_meets,
    provider_session_key,
    session_agent,
    spec_hook_events,
    spec_hooks_run_nowhere,
    spec_project_dir,
    spec_steering_read_nowhere,
    spec_steering_resources,
    spec_tools_settings_applied_nowhere,
    spec_tools_settings_unapplied,
    unmet_post_tool_matchers_sentence,
    withheld_project_spec_hooks,
)
from kiro_crew.constants import HOOK_DENY_REASON_MAX_CHARS
from kiro_crew.dashboard.agent_welcome import AGENT_WELCOME_KIND
from kiro_crew.dashboard.chat_utils import (
    SPEC_HOOKS_NOTICE_KIND,
    RecoveryPayload,
    RecoveryProvenance,
    has_recovery_provenance,
    is_synthetic_recovery_item,
    mint_options_token,
    remember_slack_options,
    slack_mirror_is_paused,
)
from kiro_crew.dashboard.chat_utils_injected_rows import (
    MCP_SIGN_IN_UNSUPPORTED_NOTICE_KIND,
    SPEC_HOOKS_RUN_NOWHERE_NOTICE,
    TOOLS_WITHHELD_NOTICE_KIND,
)
from kiro_crew.dashboard.engine_fallback import hook_session_model
from kiro_crew.dashboard.project_hooks_last_shown import click_lands_on
from kiro_crew.dashboard.recovery_replays import replays_of
from kiro_crew.dashboard.session_notice_marks import (
    _session_notice_is_new,
    notice_row_shown,
    session_notice_mark,
)
from kiro_crew.dashboard.slack_reconnect_wait import slack_reply_client, wait_for_slack_reconnect
from kiro_crew.dashboard.state import (
    DENY_CAUSE_POLICY,
    HOOK_CONTINUATION_RECOVERY_PREFIX,
    HOOK_HALTED_RECOVERY_PREFIX,
    REFUSAL_RECOVERY_PREFIX,
    build_refusal_recovery_prompt,
    parse_hook_continuations,
    should_queue_hook_continuation,
    should_queue_refusal_recovery,
)
from kiro_crew.hooks import (
    HOOK_EVENT_AGENT_SPAWN,
    HOOK_EVENT_POST_TOOL_USE,
    HOOK_EVENT_PRE_TOOL_USE,
    HOOK_EVENT_STOP,
    HOOK_EVENT_USER_PROMPT_SUBMIT,
    _unevaluated_tool_regexes,
    pre_tool_match_names,
)
from kiro_crew.mcp_oauth_projection import oauth_servers_in
from kiro_crew.messaging.driver import strip_steering_markers
from kiro_crew.platform import redact_via_context
from kiro_crew.slack.outbound import PostedOptions
from kiro_crew.validation import _PATTERN_MAX_LEN

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import (
        ACP_BACKEND_KAS,
        SEED_DECLINED_NOTICE_KIND,
        STOP_REASON_CANCELLED,
        SYNTHETIC_RECOVERY_KIND,
        DashboardState,
        KiroCrewConfig,
        ReplayFamily,
        _ChatSlot,
        agent_welcome_message,
        append_and_surface,
        capabilities_of,
        entries_matching_a_file,
        expire_slack_options,
        logger,
        redact_credentials,
        redact_exfiltration_urls,
    )
    from kiro_crew.dashboard.chat_turn.builtin_tools_notice import _notice_unapplied_builtin_tools
    from kiro_crew.dashboard.chat_turn.deny_chokepoints import (
        _credential_tool_hint_for,
        _redact_display_text,
    )
    from kiro_crew.dashboard.chat_turn.host_refusals import _owed_refusal_reasons
    from kiro_crew.dashboard.chat_turn.mcp_oauth_notice import _notice_dropped_mcp_oauth
    from kiro_crew.dashboard.chat_turn.mirror_stream_renewal import _stop_mirror_stream_renewal
    from kiro_crew.dashboard.chat_turn.recipient import (
        _cross_surface_images,
        _cross_surface_reply_text,
        _deliver_cross_surface_reply,
        _local_file_name,
        _retire_mirror_thinking,
        _speak_linked_reply,
        cross_surface_withheld,
        slack_publication_withheld,
    )
    from kiro_crew.dashboard.chat_turn.session_events import _hold_notice_row
    from kiro_crew.dashboard.chat_turn.spec_hook_notices import (
        _spec_confirm_hooks_notice,
        _spec_hooks_run_nowhere_notice,
        _spec_withheld_hooks_notice,
    )
    from kiro_crew.dashboard.chat_turn.tool_approval import (
        _SPEC_HOOKS_UNREADABLE_BLOCK,
        _project_hook_files_unreadable_block,
        _spec_keys_notice,
    )
    from kiro_crew.dashboard.chat_turn.turn_entry import _stop_pressed
    from kiro_crew.dashboard.chat_turn.turn_ledgers import _queue_recovery
    from kiro_crew.dashboard.chat_turn.turn_locals import _ChatTurn
    from kiro_crew.dashboard.chat_turn.turn_reply_seams import (
        _turn_full_reply_text,
        _turn_reply_segments,
        _turn_transcript_entries,
    )
    from kiro_crew.security.redaction_switch import always_scan


async def _surface_agent_welcome(
    state: "DashboardState",
    slot: "_ChatSlot",
    agent: str,
) -> None:
    """Render *agent*'s ``welcomeMessage`` into *slot*, at most once per activation.

    The one consumer of the agent-config field. An agent JSON may carry a
    ``welcomeMessage``, a usage hint its author wants the user to read when the
    agent takes over, and this is the only place it reaches a transcript. Before
    a chat's first message the welcome page shows it instead, from the slot
    summary (``dashboard.agent_welcome``), since an unstarted chat holds no row.
    Kiro Crew's own bundled agents ship one, so the field is not a niche
    extension point.

    Four properties are the whole design, and each one rules out an
    alternative that looks simpler:

    * **A transcript row, not prompt context.** Role ``notice``: durable (not in
      ``_TRANSIENT_ROLES``, so it persists and survives a reload) but NOT one of
      the ``user``/``assistant`` roles the history replay feeds back to the
      model. Inlining the hint into the system prompt is the workaround the
      issue reports as the thing to remove — it re-sends the text every turn.
    * **One shot per activation.** Both call sites clear through
      ``slot._welcomed_agent``, because a switch and the session start its own
      reset produces are two events for ONE activation, and each path would
      otherwise emit for the other.
    * **Tagged, so it is never folded away.** ``meta.kind`` is
      ``AGENT_WELCOME_KIND``, which the dashboard's turn fold exempts: the row
      lands inside the turn that activated the agent, and under the default
      collapse-all setting an untagged notice there folds with the working steps.
    * **Untrusted text.** The field is read from a user-writable, tool-shared
      directory. ``NoticeCard`` renders a ``notice`` row as plain text (no
      markdown, no HTML), the reader caps its length, and it is passed through
      the same display redactors as any other foreign string reaching a
      transcript — so a hint carrying a credential or an exfil URL cannot ship
      one into the persisted window.

    Best-effort: the disk read is offloaded (this runs on the gateway's shared
    event loop) and a failure renders nothing rather than failing the turn.
    """
    if not agent:
        # The default crew has no spec, so there is nothing to render — but the
        # claim is RELEASED rather than merely skipped: leaving it set made
        # A -> default -> A read as "already welcomed A" and swallow A's second
        # activation, which the one-shot rule is per activation, not per slot.
        slot._welcomed_agent = ""
        return
    if slot._welcomed_agent == agent:
        return
    # Claimed BEFORE the await: two events for one activation can both reach
    # this point, and the offload yields the loop between the guard and the
    # append. Recording the failure case as "welcomed" too is deliberate — a
    # hint that could not be read is not worth retrying on every later event
    # for the same agent.
    slot._welcomed_agent = agent
    try:
        text = await asyncio.to_thread(agent_welcome_message, agent, project=slot.project or None)
    except Exception:  # noqa: BLE001 - decoration must never fail a turn
        logger.debug("Failed to read welcomeMessage for agent %r", agent, exc_info=True)
        return
    if not text:
        return
    append_and_surface(
        state,
        slot,
        "notice",
        _redact_display_text(text),
        "msg msg-info",
        meta={"kind": AGENT_WELCOME_KIND},
    )


async def _hook_files_blocked(
    state: "DashboardState",
    slot: "_ChatSlot",
    client: Any,
    agent: str,
    work_dir: str | None,
    exc: OSError,
    *,
    is_new: bool,
) -> tuple[list, str, str | None]:
    """A folder hook the owner turned on gave no verdict: refused, naming the file."""
    logger.warning("project hook files could not be read; tool calls are blocked")
    if capabilities_of(client).backend == ACP_BACKEND_KAS:  # harness-ok: KAS rows
        # The folder's row, so the owner sees why this turn's calls are refused and
        # has its Turn off, on a running session too: a file can stop reading
        # between two turns of one session.
        await _surface_kas_project_hooks(state, slot, client, agent)
    block = _project_hook_files_unreadable_block(
        getattr(exc, "path", ""), getattr(exc, "reason", "")
    )
    return [], block, work_dir


async def _prepare_spec_hooks(
    state: "DashboardState",
    slot: "_ChatSlot",
    client: Any,
    agent: str,
    *,
    is_new: bool,
) -> tuple[list, bool | str, str | None]:
    """This turn's spec hooks for ``_fire``, whether they could not be read, and
    the session workspace they run in (``None`` for the gateway's own).

    Only for a backend whose capabilities say Crew fires the spec's hooks: kiro-cli
    runs the field itself, and firing it here too would run every hook twice, so
    every other session gets ``([], False, None)``. A backend where Crew fires
    only the hooks that cannot refuse a call (claude, codex) gets those, from
    :func:`_prepare_observer_spec_hooks`.

    On a new session, a spec that sets a key nothing carries to this backend gets
    one notice row, and so does a spec with ``confirm: true`` hooks, which Crew
    skips because it cannot ask for the confirmation. A new session on a backend
    where nothing runs the spec's hooks (``spec_hooks_run_nowhere``) gets one
    notice row naming their events, one where nothing loads the spec's
    ``file://`` steering (``spec_steering_read_nowhere``) gets one naming those
    entries, and one where nothing applies the spec's ``toolsSettings``
    (``spec_tools_settings_applied_nowhere``) gets one naming what of it goes
    unapplied, and one that drops a remote MCP server's ``oauth`` block gets one
    naming those servers, and a claude one that leaves the spec's `model` pin
    unapplied gets one naming it. None of them runs silently.
    """
    if is_new and spec_steering_read_nowhere(client):
        await _notice_unread_steering(state, slot, client, agent)
    if is_new:
        await _notice_dropped_mcp_oauth(state, slot, client, agent)
        await _notice_unapplied_builtin_tools(state, slot, client, agent)
    if not capabilities_of(client).crew_fires_spec_hooks:
        if is_new and spec_hooks_run_nowhere(client):
            await _notice_spec_hooks_run_nowhere(state, slot, client, agent)
        if is_new and spec_tools_settings_applied_nowhere(client):
            await _notice_tools_settings_applied_nowhere(state, slot, client, agent)
        if capabilities_of(client).crew_fires_spec_observer_hooks:
            return await _prepare_observer_spec_hooks(state, slot, client, agent, is_new=is_new)
        return [], False, None
    cwd = getattr(client, "cwd", "")
    work_dir = cwd if isinstance(cwd, str) and cwd else None
    agent = session_agent(client, agent)
    if not agent:
        # Whose hooks apply is unknown, so PreToolUse fails closed.
        logger.warning("no agent is known for this KAS session; tool calls are blocked")
        return [], True, work_dir
    on_kas = capabilities_of(client).backend == ACP_BACKEND_KAS  # harness-ok: kas_engine flags
    from kiro_crew.project_hooks_consent import HookFilesUnreadable

    try:
        # A crewmate's worker fires its session's merged spec: the
        # session this turn holds, set at admission.
        held = getattr(slot, "_active_turn_session_key", "")
        by_session = {"session_key": held} if isinstance(held, str) and held else {}
        # The app the provider runs under, as its KAS projection was handed it; a
        # provider that carries none leaves the app unknown.
        app = getattr(client, "owning_app", None)
        hooks, lost, unconfirmable = await asyncio.to_thread(
            functools.partial(
                crew_fired_spec_hooks,
                agent,
                spec_project_dir(client),
                # Only KAS receives `toolsSettings` as `permissions` rules.
                translates_tools_settings=on_kas,
                # Only a KAS engine Crew knows is older than 0.66.104 drops a
                # remote MCP server's `oauth` block; the relay's version is unknown.
                discards_mcp_oauth=on_kas and discards_mcp_oauth(client),
                # A KAS engine is sent no block that keeps nothing Crew can send
                # (`oauth_withheld`), nor one that names a `clientSecret` unless it
                # takes the secret through `setClientSecret`.
                withholds_oauth_secret=on_kas,
                sends_oauth_secret=on_kas and sends_mcp_client_secret(client),
                # A block that keeps only an `oauth.mode` reaches an engine whose version takes it.
                oauth_features=oauth_version_features(client) if on_kas else frozenset(),
                # The session and app the KAS projection judged `trustedAgents` for.
                governance_session_key=provider_session_key(client),
                governance_app=app if isinstance(app, str) else None,
                kas_checkout=kas_hook_checkout(client),
                kas_folder=kas_session_folder(client),
                **by_session,
            )
        )
    except HookFilesUnreadable as exc:
        return await _hook_files_blocked(state, slot, client, agent, work_dir, exc, is_new=is_new)
    except Exception:  # noqa: BLE001 - the caller fails PreToolUse closed
        logger.warning(
            "agent spec hooks for %r could not be read; tool calls are blocked",
            agent,
            exc_info=True,
        )
        return [], True, work_dir
    # Whether the agent spec's OWN hooks run, captured before the user's
    # standalone files are folded in: the withheld-project-spec notice reports
    # whether the user-level SPEC carries hooks that run, which the standalone
    # files are not.
    spec_hooks_run = bool(hooks)
    # The user's standalone ~/.kiro/hooks/*.json files run on KAS, folded in
    # through the one seam every KAS turn uses (dashboard, sub-agent, task-runner),
    # so a failure to read the user's own files degrades to fewer hooks (a consented
    # folder file that cannot be read blocks the turn instead, below),
    # a JSON hook whose command is an autoimported *.sh is not fired twice, and the
    # auto-approve withhold always has a hook to fire. Returns the spec hooks
    # unchanged on a harness without ``crew_merges_user_hook_files`` (goose and
    # opencode do not read a user's standalone files).
    is_kas = capabilities_of(client).backend == ACP_BACKEND_KAS  # harness-ok: KAS-only notices
    unread: list[tuple[str, str, str]] = []
    unread_token = unread_hook_file_matchers.set(unread)
    try:
        # The checkout's own .kiro/hooks files too, once the folder's hooks are on.
        hooks = await asyncio.to_thread(
            merge_user_hook_files, client, hooks, kas_hook_checkout(client)
        )
    except HookFilesUnreadable as exc:
        return await _hook_files_blocked(state, slot, client, agent, work_dir, exc, is_new=is_new)
    except Exception:  # noqa: BLE001 - a hook-file read must never fail a turn
        logger.debug("user hook files could not be merged; none added", exc_info=True)
    finally:
        unread_hook_file_matchers.reset(unread_token)
    if unread:
        # Every turn, so the turn after Turn on or an edit names them too; once per chat.
        try:
            text = _redact_display_text(_unread_hook_file_matchers_notice(unread))
            if _session_notice_is_new(slot, text):
                append_and_surface(state, slot, "notice", text, "msg msg-info")
        except Exception:  # noqa: BLE001 - an informational row must never fail a turn
            logger.debug("the unread hook-file matcher notice could not be shown", exc_info=True)
    if is_new and lost:
        text = _redact_display_text(_spec_keys_notice(agent, lost))
        if text and _session_notice_is_new(slot, text):
            append_and_surface(
                state,
                slot,
                "notice",
                text,
                "msg msg-info",
                meta=(
                    {"kind": MCP_SIGN_IN_UNSUPPORTED_NOTICE_KIND}
                    if oauth_servers_in(lost)
                    else None
                ),
            )
    if is_new and unconfirmable:
        text = _redact_display_text(_spec_confirm_hooks_notice(agent, unconfirmable))
        if _session_notice_is_new(slot, text):
            append_and_surface(
                state,
                slot,
                "notice",
                text,
                "msg msg-info",
            )
    if is_new:
        await _surface_overlong_hook_commands(
            state,
            slot,
            agent,
            spec_project_dir(client),
            by_session.get("session_key", ""),
            # The same KAS spec the firing path reads, so a too-long hook the
            # session drops is named here too.
            kas_checkout=kas_hook_checkout(client),
            kas_folder=kas_session_folder(client),
        )
    if is_new:
        # A withheld project spec yields the user-level spec in its place, so
        # these hooks are exactly the user-level ones that still run.
        await _surface_withheld_project_hooks(
            state, slot, client, agent, user_hooks_run=spec_hooks_run
        )
        if is_kas:
            # The user's own agent file that lists no tools runs with none on KAS;
            # the chat says so once, with a link to where its tools are chosen.
            from kiro_crew.dashboard.agent_no_tools_notice import surface_agent_no_tools

            await surface_agent_no_tools(state, slot, by_session.get("session_key", ""), agent)
    if is_kas:
        # Every turn: the folder agent's hooks and the folder's .kiro/hooks files
        # share one row, added when their state differs from the one this chat
        # last showed.
        await _surface_kas_project_hooks(state, slot, client, agent)
    return hooks, False, work_dir


#: ``meta.project_hooks`` of the KAS project-hooks notice row
#: (``website/src/pages/chat/ProjectHooksNotice.tsx`` matches on these).
PROJECT_HOOKS_NOTICE_OFF = "off"
PROJECT_HOOKS_NOTICE_ON = "on"
PROJECT_HOOKS_NOTICE_KIRO_CLI = "kiro_cli"
PROJECT_HOOKS_NOTICE_BLOCKED = "blocked"


#: The longest command a notice row shows, and the most rows it lists: every hook
#: Crew would fire (``spec_hooks._MAX_SPEC_HOOKS`` from the agent file, as many from
#: the .kiro/hooks files), so "Turn on" never enables a hook the owner was not shown.
_PROJECT_HOOK_COMMAND_CHARS = 500
_PROJECT_HOOK_ROWS = 2 * _MAX_SPEC_HOOKS


def _project_hooks_notice_text(agent: str, state_: str, path: str) -> str:
    # State first, then who supplies the checks, where they live and what they
    # do, in one term, "project hooks", so the owner can decide before choosing.
    # *path* is the agent file, .kiro/hooks, or both joined by " and " (a plural subject).
    verb = "give" if path.endswith(" and .kiro/hooks") else "gives"
    source = (
        f"This repo's {path} {verb} agent {agent} checks that run as "
        "commands on this computer before and after its tool calls and around your messages."
    )
    if state_ == PROJECT_HOOKS_NOTICE_KIRO_CLI:
        return (
            f"ℹ Project hooks are running because you trusted this folder in kiro-cli. {source} "
            "Turn off stops them in Kiro Crew only; kiro-cli's trust is unchanged."
        )
    if state_ == PROJECT_HOOKS_NOTICE_ON:
        return f"ℹ Project hooks are running because you turned them on for this folder. {source}"
    return (
        f"ℹ Project hooks are off for this folder. {source} Open Show commands to read them first."
    )


def _project_hooks_blocked_text(path: str, reason: str = "") -> str:
    """The row for a folder that is on but blocked: *path* (relative to the folder)
    could not be read, for *reason* (the operating system's own short reason, or
    ``""``), so its tool calls are refused until the file reads again."""
    from kiro_crew.project_hooks_consent import CONSENT_RECORD

    if path == CONSENT_RECORD:
        return _project_hooks_record_text()
    cause = f": {reason}" if reason else ""
    return (
        f"ℹ Kiro Crew can't read {path}{cause}. Tool calls here are blocked until it can. "
        "kiro-cli is not affected."
    )


def _project_hooks_record_text() -> str:
    """The row for a block whose cause is Crew's own consent record: no click can
    save while it does not read (``set_choice`` reads it first), so the row names
    the file to delete and what a delete does, and offers no Turn on or off.

    After the delete every folder has no Crew choice: one trusted in kiro-cli runs
    its hooks again (``_decide`` falls back to that trust), every other one is off
    and asks for a Turn on.
    """
    from kiro_crew import project_hooks_consent

    return (
        "ℹ Blocked: Kiro Crew can't read its record of your hook choices. "
        f"Delete {project_hooks_consent.project_hooks_consent_path()} to start over. Each folder asks again, "
        "and a folder you trusted in kiro-cli runs its hooks again."
    )


def _project_hooks_saved_text(agent: str, state_: str, path: str) -> str:
    """The notice text for the state a successful click on a *state_* row leads to:
    Turn on from ``off`` leads to ``on``; Turn off from ``on`` or ``kiro_cli`` to ``off``."""
    after = (
        PROJECT_HOOKS_NOTICE_ON if state_ == PROJECT_HOOKS_NOTICE_OFF else PROJECT_HOOKS_NOTICE_OFF
    )
    return _project_hooks_notice_text(agent, after, path)


#: Each hook event in plain words, for the row's command list.
_PROJECT_HOOK_WHEN = {
    HOOK_EVENT_AGENT_SPAWN: "when the agent starts",
    HOOK_EVENT_USER_PROMPT_SUBMIT: "when you send a message",
    HOOK_EVENT_PRE_TOOL_USE: "before a tool runs",
    HOOK_EVENT_POST_TOOL_USE: "after a tool runs",
    HOOK_EVENT_STOP: "when a turn ends",
    # Claude Code's own hook events, which a folder's .claude settings name.
    "SessionStart": "when a session starts",
    "SessionEnd": "when a session ends",
    "SubagentStop": "when a sub-agent finishes",
    "Notification": "when Claude Code sends a notification",
    "PreCompact": "before the chat is shortened to fit",
}


def _cut_hook_command(command: str) -> str:
    """*command* cut to the row's bound, with a visible marker and its full length.

    The owner reads this row before turning the hooks on, so a cut must never
    look like the whole command.
    """
    if len(command) <= _PROJECT_HOOK_COMMAND_CHARS:
        return command
    return f"{command[:_PROJECT_HOOK_COMMAND_CHARS]}… (cut, {len(command)} chars)"


def _project_hook_rows(hooks: tuple[tuple[str, str], ...]) -> list[dict[str, str]]:
    """The notice's read-only ``(event, command)`` rows, bounded.

    Each command is redacted WHOLE before it is cut: a cut first could split a
    credential so the redactor cannot recognise what is left of it.
    """
    return [
        {
            "event": event,
            "when": _PROJECT_HOOK_WHEN.get(event, event),
            "command": _cut_hook_command(_redact_display_text(command)),
        }
        for event, command in hooks[:_PROJECT_HOOK_ROWS]
    ]


#: How many folders' last shown state one chat keeps; the oldest is dropped first.
_PROJECT_HOOKS_SHOWN_FOLDERS = 8


async def _surface_kas_project_hooks(
    state: "DashboardState", slot: "_ChatSlot", client: Any, agent: str
) -> None:
    """The folder's own hooks row, drawn from the gate's state on every KAS turn.

    Only for a KAS session whose agent is project-only and sets ``hooks``, or whose
    folder has ``.kiro/hooks`` files (:func:`kas_project_hooks_state`, which decides
    through the same ``project_hooks_consent._decide`` the gate does). The other
    paths (sub-agent, task runner, channel, a cron result tab) never show it: they
    only read the stored choice. Best-effort: a failed check renders nothing.

    The chat keeps, per folder, the state it last showed (``_project_hooks_last_shown``,
    in memory). A turn whose state equals it adds nothing; a different one adds the
    row for the new state and becomes the last shown. Unknown (a new chat, a
    gateway restart) shows the current state once, except that the kiro-cli row is
    shown once per folder (``mark_kiro_cli_notice_shown``), read only from unknown.
    A click in this chat's own card (``project_hooks_last_shown.note_project_hooks_click``) makes its
    result the last shown, so the card it flipped is not repeated as a row.
    """
    from kiro_crew.project_hooks_consent import CONSENT_RECORD, mark_kiro_cli_notice_shown

    checkout = kas_hook_checkout(client)
    agent = session_agent(client, agent)
    cron_tab = provider_session_key(client).startswith(CRON_SESSION_KEY_PREFIX)
    if not checkout or not agent or cron_tab:
        return
    try:
        found = await asyncio.to_thread(
            functools.partial(
                kas_project_hooks_state,
                agent,
                checkout,
                hook_files=capabilities_of(client).crew_merges_user_hook_files,
            )
        )
    except Exception:  # noqa: BLE001 - a notice must never fail a turn
        logger.debug("could not check %r's folder hooks for the notice", agent, exc_info=True)
        return
    state_ = found.state
    now = (
        state_,
        found.path,
        found.blocked_path,
        found.blocked_reason,
        found.hooks,
        found.fingerprint,
    )
    shown = getattr(slot, "_project_hooks_last_shown", None)
    if not isinstance(shown, dict):
        shown = {}
        slot._project_hooks_last_shown = shown
    last = shown.get(checkout)
    if last == now:
        return
    shown.pop(checkout, None)  # re-inserted last: the oldest folder is dropped first
    shown[checkout] = now
    while len(shown) > _PROJECT_HOOKS_SHOWN_FOLDERS:
        shown.pop(next(iter(shown)))
    if not state_ or click_lands_on(
        last, state_, on=PROJECT_HOOKS_NOTICE_ON, off=PROJECT_HOOKS_NOTICE_OFF
    ):
        return
    if state_ == PROJECT_HOOKS_NOTICE_KIRO_CLI and last is None:
        try:
            first = await asyncio.to_thread(mark_kiro_cli_notice_shown, checkout)
        except Exception:  # noqa: BLE001 - a notice mark must never fail a turn
            first = False
        if not first:
            return
    elif state_ == PROJECT_HOOKS_NOTICE_KIRO_CLI:
        # Into kiro-cli's trust from a state this chat showed: a real change here,
        # and the folder's one kiro-cli row is spent with it.
        await asyncio.to_thread(mark_kiro_cli_notice_shown, checkout)
    blocked = state_ == PROJECT_HOOKS_NOTICE_BLOCKED
    text = _redact_display_text(
        _project_hooks_blocked_text(found.blocked_path, found.blocked_reason)
        if blocked
        else _project_hooks_notice_text(agent, state_, found.path)
    )
    choice: str | None = None
    if blocked:
        try:
            from kiro_crew.project_hooks_consent import crew_choice

            choice = await asyncio.to_thread(crew_choice, checkout)
        except Exception:  # noqa: BLE001 - only picks the blocked row's running text
            choice = "unread"
    append_and_surface(
        state,
        slot,
        "notice",
        text,
        "msg msg-info",
        meta={
            "kind": SPEC_HOOKS_NOTICE_KIND,
            "project_hooks": state_,
            "project_hooks_folder": checkout,
            # The chat the row is drawn in: its card's click names it, so this
            # chat does not repeat the click's result as a row.
            "project_hooks_chat": getattr(slot, "key", "") or "",
            # The record of choices itself does not read: no click can save, so
            # the card offers none. Its text, for an older card that reads it back.
            "project_hooks_record_blocked": bool(blocked and found.blocked_path == CONSENT_RECORD),
            "project_hooks_record_text": _redact_display_text(_project_hooks_record_text()),
            # Read-only list for the row's "Show commands": redacted like the
            # row's text, cut to a bounded size.
            "project_hooks_commands": _project_hook_rows(found.hooks),
            # The folder's hooks as of the read this row was drawn from: Turn on sends
            # it back, and the gateway saves nothing when they changed by then.
            "project_hooks_fingerprint": found.fingerprint,
            # The same notice for the state a successful click leads to, so the
            # card never reads "off" next to "Saved".
            "project_hooks_saved_text": _redact_display_text(
                _project_hooks_notice_text(agent, PROJECT_HOOKS_NOTICE_OFF, found.path)
                if blocked
                else _project_hooks_saved_text(agent, state_, found.path)
            ),
            # What the card says if the gateway reports the folder blocked: a file
            # that goes unreadable after the row was written names the hooks folder.
            "project_hooks_blocked_text": _redact_display_text(
                _project_hooks_blocked_text(
                    found.blocked_path or ".kiro/hooks", found.blocked_reason
                )
            ),
            # A blocked row's text once its files read again and the hooks run.
            **(
                {
                    "project_hooks_on_text": _redact_display_text(
                        _project_hooks_notice_text(
                            agent,
                            (
                                PROJECT_HOOKS_NOTICE_KIRO_CLI
                                if choice is None
                                else PROJECT_HOOKS_NOTICE_ON
                            ),
                            found.path,
                        )
                    )
                }
                if blocked
                else {}
            ),
        },
    )


def _post_tool_matchers_unmet_notice(agent: str, matchers: list[str]) -> str:
    """The session-start notice for the ``postToolUse`` matchers no built-in tool meets."""
    return f"ℹ {unmet_post_tool_matchers_sentence(agent, matchers)}"


def _pre_tool_hooks_run_nowhere_notice(agent: str, *, others_run: bool = True) -> str:
    """The session-start notice for ``preToolUse`` spec hooks on an observer-only backend.

    *others_run* is False when some of the spec's ``postToolUse`` matchers meet no
    built-in tool (:func:`_post_tool_matchers_unmet_notice` names them), so the
    notice does not say that the other hooks run.
    """
    if not others_run:
        return (
            f"ℹ Agent {agent} has hooks on preToolUse. This backend does not "
            "run an agent's preToolUse hooks, so they have no effect in this session."
        )
    return (
        f"ℹ️ Agent {agent} has hooks on preToolUse. This backend does not run an "
        "agent's preToolUse hooks, so they have no effect in this session. Its "
        "other hooks run."
    )


def _spec_hooks_unread_notice(agent: str) -> str:
    """The session-start notice for a spec whose hooks could not be read."""
    return (
        f"ℹ️ The hooks of agent {agent} could not be read, so none run in this "
        "session. The gateway log names the reason."
    )


async def _prepare_observer_spec_hooks(
    state: "DashboardState",
    slot: "_ChatSlot",
    client: Any,
    agent: str,
    *,
    is_new: bool,
) -> tuple[list, bool, str | None]:
    """:func:`_prepare_spec_hooks` on a backend where Crew fires the spec's hooks on
    the events that cannot refuse a tool call (claude, codex).

    The spec's ``preToolUse`` hooks are left out: the harness approves some calls
    without a permission request, so such a hook could not gate them, and a new
    session whose spec carries one gets a notice saying they do not run. Nothing
    here gates, so the turn is never blocked: an agent that cannot be named, or a
    spec that cannot be read, leaves the turn with no spec hooks, and the latter
    gets a notice on a new session.
    """
    cwd = getattr(client, "cwd", "")
    work_dir = cwd if isinstance(cwd, str) and cwd else None
    agent = session_agent(client, agent)
    if not agent:
        return [], False, work_dir
    held = getattr(slot, "_active_turn_session_key", "")
    session_key = held if isinstance(held, str) else ""
    project_dir = spec_project_dir(client)
    try:
        hooks, _lost, unconfirmable = await asyncio.to_thread(
            functools.partial(crew_fired_spec_hooks, agent, project_dir, session_key=session_key)
        )
    except Exception:  # noqa: BLE001 - no spec hook gates here, so the turn runs without
        logger.warning(
            "agent spec hooks for %r could not be read; none run this turn",
            agent,
            exc_info=True,
        )
        if is_new:
            append_and_surface(
                state,
                slot,
                "notice",
                _redact_display_text(_spec_hooks_unread_notice(agent)),
                "msg msg-info",
                meta={"kind": SPEC_HOOKS_NOTICE_KIND},
            )
        return [], False, work_dir
    observed = observer_spec_hooks(hooks)
    if is_new:
        unmet = post_tool_matchers_no_builtin_meets(client, observed)
        if len(observed) < len(hooks):
            text = _redact_display_text(
                _pre_tool_hooks_run_nowhere_notice(agent, others_run=not unmet)
            )
            if _session_notice_is_new(slot, text):
                append_and_surface(
                    state,
                    slot,
                    "notice",
                    text,
                    "msg msg-info",
                    meta={"kind": SPEC_HOOKS_NOTICE_KIND},
                )
        if unmet:
            text = _redact_display_text(_post_tool_matchers_unmet_notice(agent, unmet))
            if _session_notice_is_new(slot, text):
                append_and_surface(
                    state,
                    slot,
                    "notice",
                    text,
                    "msg msg-info",
                    meta={"kind": SPEC_HOOKS_NOTICE_KIND},
                )
        if unconfirmable:
            text = _redact_display_text(_spec_confirm_hooks_notice(agent, unconfirmable))
            if _session_notice_is_new(slot, text):
                append_and_surface(
                    state,
                    slot,
                    "notice",
                    text,
                    "msg msg-info",
                )
        await _surface_overlong_hook_commands(state, slot, agent, project_dir, session_key)
        await _surface_withheld_project_hooks(
            state, slot, client, agent, user_hooks_run=bool(observed)
        )
    return observed, False, work_dir


#: How many too-long hooks the notice names before it counts the rest.
_OVERLONG_NOTICE_ENTRIES = 3


def _overlong_hook_commands_notice(agent: str, hooks: list[OverlongHookCommand]) -> str:
    """The session-start notice for spec hooks whose command is over the length limit."""
    shown = []
    for hook in hooks[:_OVERLONG_NOTICE_ENTRIES]:
        # Redact each whole value before the cut, as the steering notice does.
        label = _redact_display_text(hook.event)[:64]
        if hook.matcher:
            label += f" (matcher {_redact_display_text(hook.matcher)[:64]})"
        windows = (
            " (what cmd.exe's 8,191-character line leaves for a hook on Windows)"
            if hook.windows
            else ""
        )
        shown.append(f"{label}: {hook.length:,} characters, limit {hook.limit:,}{windows}")
    text = "; ".join(shown)
    more = len(hooks) - _OVERLONG_NOTICE_ENTRIES
    if more > 0:
        text += f"; and {more} more"
    noun = "hook does" if len(hooks) == 1 else "hooks do"
    return (
        f"ℹ Agent {agent}: {len(hooks)} {noun} not run because the command is too "
        f"long ({text}). Put the logic in a script file and call that script from "
        "the hook."
    )


def _unread_hook_file_matchers_notice(unread: list[tuple[str, str, str]]) -> str:
    """The notice for hook-file hooks dropped because their matcher cannot be read."""
    # Redact each whole value before the cut, as the too-long-command notice does.
    text = "; ".join(
        f"{_redact_display_text(name)[:64]} "
        f"({trigger}, matcher {_redact_display_text(matcher)[:64]})"
        for name, trigger, matcher in unread[:_OVERLONG_NOTICE_ENTRIES]
    )
    more = len(unread) - _OVERLONG_NOTICE_ENTRIES
    if more > 0:
        text += f"; and {more} more"
    noun = "hook in your hook files does" if len(unread) == 1 else "hooks in your hook files do"
    return (
        f"ℹ {len(unread)} {noun} not run because Kiro Crew cannot read the matcher ({text}). "
        "A matcher is read as a tool name, a glob, or, on PreToolUse and PostToolUse, a "
        f"one-line regular expression of at most {_PATTERN_MAX_LEN} characters in Python's "
        "syntax: a JavaScript-only form such as a named group (?<name>...) is not."
    )


def _notice_unevaluated_regex_hooks(turn: _ChatTurn, event: str, patterns: list[str]) -> None:
    """One row for each hook-file *event* hook whose regex tool matcher could not be
    evaluated for this call, so the hook did not run for it; once per hook per chat.

    Never raises: :func:`_fire` re-raises on PreToolUse, so a failing row would
    refuse the tool call."""
    try:
        for hook in turn._spec_hooks:
            if hook.event != event or hook.matcher_mode != "regex" or hook.matcher not in patterns:
                continue
            # Redact the whole matcher before the cut, as the too-long-command notice does.
            matcher = _redact_display_text(hook.matcher)[:64]
            text = _redact_display_text(
                f"ℹ Hook {hook.name} did not run for a tool call: Kiro Crew could not evaluate "
                f"its matcher {matcher} in time. It runs on "
                "the calls its matcher can be evaluated for."
            )
            marks = getattr(turn.slot, "_session_notice_marks", None)
            if isinstance(marks, list) and session_notice_mark(text) in marks:
                continue
            # Marked shown only once held, so a row the full held rows refuse is tried again.
            if _hold_notice_row(turn, text):
                _session_notice_is_new(turn.slot, text)
    except Exception:  # noqa: BLE001 - an informational row must never fail a turn
        logger.debug("the unevaluated-matcher rows could not be shown", exc_info=True)


async def _surface_overlong_hook_commands(
    state: "DashboardState",
    slot: "_ChatSlot",
    agent: str,
    project_dir: str | None,
    session_key: str,
    *,
    kas_checkout: str | None = None,
    kas_folder: str | None = None,
) -> None:
    """One notice row naming the spec hooks dropped for a command over the length limit.

    *kas_checkout* and *kas_folder* are a KAS session's ``spec_hooks.kas_hook_checkout``
    and ``spec_hooks.kas_session_folder``, so a too-long hook in the crewmate file or
    folder agent the session runs is named as its firing path drops it.
    Best-effort: a spec that cannot be read renders no row rather than failing the turn.
    """
    by_session = {"session_key": session_key} if session_key else {}
    try:
        hooks = await asyncio.to_thread(
            functools.partial(
                overlong_spec_hook_commands,
                agent,
                project_dir,
                kas_checkout=kas_checkout,
                kas_folder=kas_folder,
                **by_session,
            )
        )
    except Exception:  # noqa: BLE001 - an informational row must never fail a turn
        logger.debug("too-long spec hooks for %r could not be read", agent, exc_info=True)
        return
    if hooks:
        text = _redact_display_text(_overlong_hook_commands_notice(agent, hooks))
        if _session_notice_is_new(slot, text, project_dir, kas_checkout):
            append_and_surface(
                state,
                slot,
                "notice",
                text,
                "msg msg-info",
                meta={"kind": SPEC_HOOKS_NOTICE_KIND},
            )


async def _notice_spec_hooks_run_nowhere(
    state: "DashboardState", slot: "_ChatSlot", client: Any, agent: str
) -> None:
    """One notice row naming the spec hook events a session on *client* never runs.

    Best-effort: nothing is gated on these hooks, so a spec that cannot be read
    renders no row rather than failing the turn.
    """
    agent = session_agent(client, agent)
    if not agent:
        return
    try:
        events = await asyncio.to_thread(spec_hook_events, agent, spec_project_dir(client))
    except Exception:  # noqa: BLE001 - an informational row must never fail a turn
        logger.debug(
            "agent spec hooks for %r could not be read for the notice", agent, exc_info=True
        )
        return
    if events:
        meta = {"kind": SPEC_HOOKS_NOTICE_KIND}
        # A preToolUse hook is there to refuse calls, so the notice that it does
        # not run gets no tag: the dashboard offers no Dismiss link on it.
        if "preToolUse" not in events:
            meta["spec_hooks_notice"] = SPEC_HOOKS_RUN_NOWHERE_NOTICE
        text = _redact_display_text(_spec_hooks_run_nowhere_notice(agent, events))
        if _session_notice_is_new(slot, text):
            append_and_surface(
                state,
                slot,
                "notice",
                text,
                "msg msg-info",
                meta=meta,
            )


async def _notice_tools_settings_applied_nowhere(
    state: "DashboardState", slot: "_ChatSlot", client: Any, agent: str
) -> None:
    """One notice row naming the spec's ``toolsSettings`` *client*'s session does not apply.

    Named in the wording a backend Crew fires spec hooks on already gets
    (``acp.kas_agents.spec_keys_without_carrier``), so a
    ``subagent.availableAgents`` the spawn gate applies is never among them, nor,
    on a backend Crew's gate enforces the shell and write allowlists on, a switch
    that gate applies. Best-effort: nothing is gated on it, so a spec that cannot be read renders no
    row rather than failing the turn.
    """
    agent = session_agent(client, agent)
    if not agent:
        return
    try:
        unapplied = await asyncio.to_thread(
            functools.partial(
                spec_tools_settings_unapplied,
                agent,
                spec_project_dir(client),
                gate_allowlists=capabilities_of(client).backend
                in ACP_BACKENDS_CREW_ENFORCES_SPEC_TOOLS_SETTINGS,
            )
        )
    except Exception:  # noqa: BLE001 - an informational row must never fail a turn
        logger.debug("agent spec toolsSettings for %r could not be read", agent, exc_info=True)
        return
    if unapplied:
        text = _redact_display_text(_spec_keys_notice(agent, unapplied))
        if text and _session_notice_is_new(slot, text):
            append_and_surface(
                state,
                slot,
                "notice",
                text,
                "msg msg-info",
            )


#: How many ``file://`` entries the unread-steering notice names before it counts the rest.
_STEERING_NOTICE_ENTRIES = 3


def _unread_steering_notice(agent: str, entries: list[str]) -> str:
    """The session-start notice for ``file://`` steering this backend never loads from ``resources``.

    It names the field, not the files: the same file can still reach the model by
    another route (folder steering, a crew member's essentials), so the row must
    not claim the file has no effect.
    """
    # Redact each whole entry before the cut: a cut can split a credential
    # pattern into a shape the redactors do not match.
    shown = ", ".join(_redact_display_text(e)[:120] for e in entries[:_STEERING_NOTICE_ENTRIES])
    more = len(entries) - _STEERING_NOTICE_ENTRIES
    if more > 0:
        shown += f" and {more} more"
    return (
        f"ℹ Agent {agent} lists steering files in resources ({shown}). This backend "
        "does not load them from that field. They can still reach the model through "
        "folder steering or a crew member's own context."
    )


async def _notice_unread_steering(
    state: "DashboardState", slot: "_ChatSlot", client: Any, agent: str
) -> None:
    """One notice row naming the custom agent's ``file://`` steering *client* never loads.

    Only a custom agent: Crew's steering load serves the default agent alone. On
    Claude Code, Codex, OpenCode and Pi it sends the default agent's entries and steering trees
    itself, and elsewhere folder steering or member essentials can carry them, so
    a row there could claim a loss that did not happen. An agent Crew writes itself
    (the team lead, the conductors) is not custom either: its spec is regenerated on
    every boot, so the person reading the row could not act on it. Best-effort: a
    spec that cannot be read renders no row rather than failing the turn.
    """
    agent = session_agent(client, agent)
    if not agent or is_kirocrew_default_agent(agent) or is_owned_agent_name(agent):
        return
    project = spec_project_dir(client)
    try:
        entries = await asyncio.to_thread(
            lambda: entries_matching_a_file(spec_steering_resources(agent, project), project)
        )
    except Exception:  # noqa: BLE001 - an informational row must never fail a turn
        logger.debug("agent spec resources for %r could not be read", agent, exc_info=True)
        return
    if entries:
        text = _redact_display_text(_unread_steering_notice(agent, entries))
        if _session_notice_is_new(slot, text):
            append_and_surface(
                state,
                slot,
                "notice",
                text,
                "msg msg-info",
            )


def _notice_steer_upgrade(state: "DashboardState", slot: "_ChatSlot", client: Any) -> None:
    """One notice row on a new session whose adapter is too old to take a mid-turn
    message, one whose KAS drops its agent's prompt, one whose relay KAS does not name
    Kiro Crew as its client, and one whose goose, codex, claude,
    pi or deepseek adapter is outside its tested range: the chat runs, and each row names the installed version, the
    tested one and the command that installs it. One more on a session whose MCP
    servers start without part of their env or headers, naming each server and the
    key names it lost, never a value. One more on a KAS session whose folder's telemetry
    opt-out was not applied, once per chat; the notice that Crew cannot confirm KAS
    turned telemetry off is a row only when it follows another telemetry row in the
    chat, since the bell carries it once per install (``notice_gets_row``). One more
    on a claude session that runs in Default instead of the Auto it asked for, naming
    the ways back. One more on a codex
    session whose spec declares ``"tools": []``, which Crew enforces only at the
    permission request. One more on a session whose adapter release has a known
    problem a newer release fixes (``KNOWN_LIMITATIONS``)."""
    folder = getattr(client, "cwd", "")
    for name in (
        "steer_upgrade_notice",
        "agent_prompt_upgrade_notice",
        "client_origin_notice",
        "tested_version_notice",
        "known_limitation_notice",
        "withheld_credentials_notice",
        "telemetry_unconfirmed_notice",
        "kiro_cli_model_notice",
        "mode_pinned_notice",
        "listed_model_notice",
        "zero_tool_ban_notice",
    ):
        notice = getattr(client, name, "")
        if not (isinstance(notice, str) and notice):
            continue
        text = _redact_display_text(notice)
        if name == "telemetry_unconfirmed_notice":
            if not notice_gets_row(slot, notice):
                continue
        elif not _session_notice_is_new(slot, text, folder) and notice_row_shown(slot, text):
            continue
        # A refused tool stays in view: the page folds a turn's untagged rows.
        refused = name == "withheld_credentials_notice" and (
            getattr(client, "withheld_notice_names_refusal", False) is True
        )
        meta = {"kind": TOOLS_WITHHELD_NOTICE_KIND} if refused else None
        append_and_surface(state, slot, "notice", text, "msg msg-info", meta=meta)


async def _notice_seed_declined(state: "DashboardState", slot: "_ChatSlot", client: Any) -> None:
    """One notice row on a new session whose MCP tools are withheld by a settings file.

    Reads the client's own answer (``settings_withheld_reason``), which follows the
    same live predicate that withholds the array, so the row shows exactly when the
    tools are off and says why, with the remedy, since only a person reads this row.
    Best-effort: a client without the read, or a read that fails, renders no row
    rather than failing the turn.
    """
    read = getattr(client, "settings_withheld_reason", None)
    if not callable(read):
        return
    try:
        reason = await asyncio.to_thread(read, with_fix=True)
    except Exception:  # noqa: BLE001 - an informational row must never fail a turn
        logger.debug("settings-withheld reason could not be read for the notice", exc_info=True)
        return
    if isinstance(reason, str) and reason:
        append_and_surface(
            state,
            slot,
            "notice",
            f"ℹ Crew's tools are off in this session because {reason}",
            "msg msg-info",
            meta={"kind": SEED_DECLINED_NOTICE_KIND},
        )


async def _surface_withheld_project_hooks(
    state: "DashboardState",
    slot: "_ChatSlot",
    client: Any,
    agent: str,
    *,
    user_hooks_run: bool,
) -> None:
    """One notice row when the checkout's own spec sets ``hooks`` Crew does not run.

    The hooks are withheld by :func:`trusted_project_agent_spec`; this only says so,
    so a repository's hooks never stop running unseen. *user_hooks_run* says
    whether the user-level spec read in its place carries hooks this session runs,
    which the notice states only when true. Best-effort: a failed check renders
    nothing rather than failing the turn.
    """
    project_dir = spec_project_dir(client)
    if not project_dir:
        return
    try:
        withheld = await asyncio.to_thread(withheld_project_spec_hooks, agent, project_dir)
    except Exception:  # noqa: BLE001 - a notice must never fail a turn
        logger.debug("could not check %r's project spec for withheld hooks", agent, exc_info=True)
        return
    if withheld:
        text = _redact_display_text(
            _spec_withheld_hooks_notice(agent, user_hooks_run=user_hooks_run)
        )
        if _session_notice_is_new(slot, text, project_dir):
            append_and_surface(
                state,
                slot,
                "notice",
                text,
                "msg msg-info",
                meta={"kind": SPEC_HOOKS_NOTICE_KIND},
            )


def _crew_fires_agent_spawn(client) -> bool:
    """Whether Crew, not the harness, fires the spec's ``agentSpawn`` on *client*."""
    return capabilities_of(client).crew_fires_spec_observer_hooks


async def _fire(
    turn,
    event: str,
    context: str = "",
    tool_name: str = "",
    tool_input: dict | None = None,
    tool_response: dict | None = None,
    hook_continuation_count: int = 0,
    tool_id: str | None = None,
    tool_identity: str = "",
    mcp_server: str = "",
    replay: bool = False,
    extra_hooks_tool_response: dict | None = None,
    turn_transcript: list[dict] | None = None,
) -> list[str]:
    """Fire script hooks. Returns stdout texts from exit-0 hooks (for context injection).

    ``tool_id`` is the id the harness stated for the call
    (``AcpEvent.harness_tool_id``). The spec's own hooks match their tool
    matcher against it, translated by ``spec_hook_tool_names``, because their
    matchers name tools and ``tool_name`` is the call's title. A Hooks-page
    hook matches the title and those names both, so a ``web_fetch`` hook meets
    KAS's "Fetch URL" too. ``tool_identity`` and ``mcp_server`` are the call's
    canonical name and trusted MCP server, and join both, as on the subagent
    gate (``hooks.pre_tool_match_names``). ``extra_hooks_tool_response`` is the
    uncut ``PostToolUse`` payload the spec's hooks get (``ScriptHookStore.fire``).
    ``turn_transcript`` is a Stop's list of the turn's text and calls, already redacted.
    """
    session_key = turn.session_key
    slot = turn.slot
    state = turn.state
    injected: list[str] = []
    if state._hook_store is None:
        if event == HOOK_EVENT_PRE_TOOL_USE:
            injected.append("BLOCKED:system:hook store not initialized")
            logger.error("Hook store not initialized for PRE_TOOL_USE - blocking tool")
        return injected
    if turn._spec_hooks_unreadable and event == HOOK_EVENT_PRE_TOOL_USE:
        unreadable = turn._spec_hooks_unreadable
        injected.append(unreadable if isinstance(unreadable, str) else _SPEC_HOOKS_UNREADABLE_BLOCK)
        logger.error("Agent spec hooks unreadable for PRE_TOOL_USE - blocking tool")
        return injected
    try:
        # A call KAS named no tool for keeps title matching (None).
        _match_names, _spec_tool_names = pre_tool_match_names(
            tool_name,
            tool_identity=tool_identity,
            mcp_server=mcp_server,
            harness_tool_id=tool_id or "",
        )
        if not turn._spec_hooks:
            _spec_tool_names = None
        # The ACP session id the agent's own shell sees as KIRO_SESSION_ID, read
        # at fire time: a reset gives the session a new one. Empty before
        # session/new, and then the spec hooks get none.
        _acp_sid = getattr(turn.client, "session_id", "") if turn._spec_hooks else ""
        # Read at fire time too: a model pick or a fallback swap changes it.
        _model = hook_session_model(
            turn.client,
            in_prompt=event not in (HOOK_EVENT_AGENT_SPAWN, HOOK_EVENT_USER_PROMPT_SUBMIT),
        )
        unevaluated: list[str] = []
        unevaluated_token = _unevaluated_tool_regexes.set(unevaluated)
        try:
            results = await state._hook_store.fire(
                event,
                context,
                tool_name=tool_name,
                tool_input=tool_input,
                tool_response=tool_response,
                # This session's OWN key, for per-session attribution and the
                # governance scope. Not ``parent_session_key``: that names the
                # session that spawned a subagent, and a hook reading it as
                # such would take every dashboard turn for a subagent's.
                session_key=session_key,
                hook_continuation_count=hook_continuation_count,
                extra_hooks=turn._spec_hooks,
                extra_hooks_cwd=turn._spec_hooks_cwd,
                extra_hooks_tool_names=_spec_tool_names,
                extra_hooks_tool_id=tool_id or None,
                tool_match_names=_match_names,
                acp_session_id=_acp_sid if isinstance(_acp_sid, str) and _acp_sid else None,
                session_model=_model,
                replay=replay,
                extra_hooks_tool_response=extra_hooks_tool_response,
                turn_transcript=turn_transcript,
            )
        finally:
            _unevaluated_tool_regexes.reset(unevaluated_token)
        if unevaluated:
            _notice_unevaluated_regex_hooks(turn, event, unevaluated)
        for r in results:
            # Anchoring rule for the bounded hook excerpts below: text the
            # hook AUTHORED for a reader (its stdout, the exit-2 deny reason
            # -- "STDERR returned to the LLM") starts at the head, so those
            # keep ``[:N]``; a hook that CRASHED (any other non-zero exit)
            # prints its diagnosis last, so its stderr excerpt is ``[-N:]``.
            # ``r.stdout``/``r.stderr`` are already redacted over the full
            # stream by run_script_hook, so slicing here cannot cut a secret.
            if r.exit_code == 0 and r.stdout:
                injected.append(r.stdout)
                logger.info("Hook %s stdout: %s", r.hook_name, r.stdout[:200])
                state.broadcast_ws(
                    "activity_event",
                    {
                        "slot": slot.key,
                        "kind": "hook",
                        "text": f"Hook {r.hook_name}: injected {len(r.stdout)} chars",
                    },
                )
            elif event == HOOK_EVENT_PRE_TOOL_USE and r.exit_code != 0 and not r.pre_tool_blocks:
                # A spec hook that crashed, was killed or timed out. kiro-cli,
                # which runs these hooks on its own backend, warns and lets the
                # tool run; so does Crew, so one broken hook in an agent package
                # cannot stop every tool call.
                logger.info(
                    "Spec hook %s failed (%s); tool allowed",
                    r.hook_name,
                    r.failure_detail,
                )
                state.broadcast_ws(
                    "activity_event",
                    {
                        "slot": slot.key,
                        "kind": "hook",
                        "text": f"Hook {r.hook_name} skipped: {r.failure_detail[:100]}",
                    },
                )
            elif r.exit_code == 2 and r.refused:
                # A policy refused the hook, so it never ran: a gate with no
                # verdict, which blocks, a spec hook's as much as a Hooks-page
                # hook's. Log the refusal itself, so it does not read like a hook
                # that asked to block. A PreToolUse marker names the gateway (``system``):
                # the policy is the cause, so the notice names the rule and keeps its
                # remediation (``_pre_tool_block_hook_name``). Other events keep the name.
                who = "system" if event == HOOK_EVENT_PRE_TOOL_USE else r.hook_name
                injected.append(f"BLOCKED:{who}:{r.failure_detail}")
                logger.warning(
                    "Hook %s refused by policy: %s",
                    r.hook_name,
                    r.failure_detail,
                )
                state.broadcast_ws(
                    "activity_event",
                    {
                        "slot": slot.key,
                        "kind": "hook",
                        "text": f"Hook {r.hook_name} BLOCKED (refused): {r.failure_detail[:100]}",
                    },
                )
            elif r.exit_code == 2:
                injected.append(
                    f"BLOCKED:{r.hook_name}:{r.stderr[:HOOK_DENY_REASON_MAX_CHARS] if r.stderr else 'hook denied'}"
                )
                logger.warning(
                    "Hook %s blocked tool: %s",
                    r.hook_name,
                    r.stderr[:HOOK_DENY_REASON_MAX_CHARS] if r.stderr else "exit 2",
                )
                state.broadcast_ws(
                    "activity_event",
                    {
                        "slot": slot.key,
                        "kind": "hook",
                        "text": f"Hook {r.hook_name} BLOCKED: {r.stderr[:100] if r.stderr else 'denied'}",
                    },
                )
            elif r.exit_code not in (0, 2):
                detail = (
                    r.error[:200]
                    if r.error
                    else (r.stderr[-200:] if r.stderr else f"exited with code {r.exit_code}")
                )
                if event == HOOK_EVENT_PRE_TOOL_USE:
                    # Fail closed (Hooks-page hooks only: a failed spec hook
                    # took the warn branch above). A PreToolUse hook has a two-valued
                    # contract — exit 0 is a delivered allow, exit 2 a
                    # delivered deny — so every other code means the gate
                    # did not decide, and for a gate that resolves to deny.
                    # Treating it as a pass would mean breaking, slowing, or
                    # deleting the deny hook silently disables the policy it
                    # enforces. Same shape as the hook-store and
                    # fire()-raised denials on this path.
                    #
                    # This deliberately covers more than the undelivered
                    # shapes (timeout and crash → -1, unexecutable → 126/127):
                    # a hook that runs to completion and exits 1 also blocks
                    # here. A hook's own uncaught error surfaces as exit 1
                    # too and is
                    # indistinguishable from a deliberate one, and the exit
                    # code a failed exec produces is shell- and
                    # platform-specific (cmd /c yields 9009 or 1 where
                    # /bin/sh yields 127), so an allowlist of "real" failure
                    # codes would fail open on Windows for exactly this
                    # class. The hook store already calls every nonzero
                    # non-2 exit an error (``last_status = "error"``); this
                    # branch gives the gate the matching direction.
                    injected.append(f"BLOCKED:{r.hook_name}:{detail}")
                    logger.error(
                        "Hook %s could not deliver a verdict (%s) - blocking tool",
                        r.hook_name,
                        detail,
                    )
                    state.broadcast_ws(
                        "activity_event",
                        {
                            "slot": slot.key,
                            "kind": "hook",
                            "text": f"Hook {r.hook_name} BLOCKED (no verdict): {detail[:100]}",
                        },
                    )
    except Exception as exc:
        if event == HOOK_EVENT_PRE_TOOL_USE:
            logger.warning("Hook fire error during blocking event %s: %s", event, exc)
            raise
        logger.warning("Hook fire error: %s", exc)
    return injected


#: The most finished calls a dashboard turn's ``turn_transcript`` lists. A call past
#: it is only counted, and the list ends its calls with how many it left out.
_TRANSCRIPT_MAX_CALLS = 100
#: The most characters the strings of a ``turn_transcript`` call's ``tool_input`` keep
#: together, spent in order; each is also cut to ``HOOK_OUTPUT_CHAR_CAP``.
_TRANSCRIPT_INPUT_CHAR_CAP = 8000
#: The deepest a ``turn_transcript`` call's ``tool_input`` is walked; a list or
#: object nested deeper is kept empty.
_TRANSCRIPT_INPUT_MAX_DEPTH = 32


def _bounded_input(value: Any, cap: int, budget: list[int], depth: int = 0) -> tuple[Any, bool]:
    """*value* redacted and bounded, and whether anything in it was cut.

    Each string, keys included, is redacted in full through the loaded credential
    policy, then cut to *cap* and to what is left of *budget*, one count of
    characters the walk spends in order, so the first keys (a path, a command) are
    kept whole. A field whose key is cut or matches a key already kept is left out
    and costs one. Every item, a list or object included, costs at least one, and a
    list or object stops where the budget runs out; one nested deeper than
    ``_TRANSCRIPT_INPUT_MAX_DEPTH`` is kept empty. Call it inside ``always_scan()``.
    """
    if isinstance(value, str):
        text = redact_via_context(value)
        keep = max(0, min(cap, budget[0]))
        budget[0] -= max(1, min(len(text), keep))
        return text[:keep], len(text) > keep
    if isinstance(value, (dict, list)):
        budget[0] -= 1
        if budget[0] < 0 or depth >= _TRANSCRIPT_INPUT_MAX_DEPTH:
            return type(value)(), True
    if isinstance(value, dict):
        out: dict[Any, Any] = {}
        cut = False
        for key, item in value.items():
            if budget[0] <= 0:
                return out, True
            left = budget[0]
            kept_key, key_cut = _bounded_input(key, cap, budget, depth + 1)
            if key_cut or kept_key in out:
                budget[0], cut = left - 1, True
                continue
            out[kept_key], item_cut = _bounded_input(item, cap, budget, depth + 1)
            cut = cut or item_cut
        return out, cut
    if isinstance(value, list):
        items: list[Any] = []
        cut = False
        for item in value:
            if budget[0] <= 0:
                return items, True
            kept_item, item_cut = _bounded_input(item, cap, budget, depth + 1)
            items.append(kept_item)
            cut = cut or item_cut
        return items, cut
    budget[0] -= 1
    return value, False


def _record_stop_hook_call(
    turn: _ChatTurn, tool_name: str, tool_input: dict | None, output: str
) -> None:
    """Keep one finished call for the turn's ``Stop`` ``turn_transcript``, bounded as it is kept.

    A turn a linked channel thread started keeps none: its ``Stop`` gets no list.
    Past ``_TRANSCRIPT_MAX_CALLS`` calls the turn only counts the rest. A kept call
    sits after the last reply row saved when it finished. Its title, output and
    input (masked as its ``PreToolUse`` got it) are redacted in full through the
    loaded credential policy, whatever the redaction setting; then the output is cut
    as its ``PostToolUse`` hook's is, the title to the same 2,000 characters, and the
    input by :func:`_bounded_input`. ``tool_name_truncated`` and
    ``tool_input_truncated`` say when either was cut.
    """
    from kiro_crew.hook_output import HOOK_OUTPUT_CHAR_CAP, bounded_hook_output

    if turn._directive_channel_origin:
        return
    if len(turn._stop_hook_calls) >= _TRANSCRIPT_MAX_CALLS:
        turn._stop_hook_calls_left_out += 1
        return
    entry: dict[str, Any] = {"type": "tool"}
    with always_scan():
        title = redact_via_context(tool_name)
        response = bounded_hook_output(redact_via_context(output))
        if tool_input is not None:
            entry["tool_input"], input_cut = _bounded_input(
                tool_input, HOOK_OUTPUT_CHAR_CAP, [_TRANSCRIPT_INPUT_CHAR_CAP]
            )
    if title:
        entry["tool_name"] = title[:HOOK_OUTPUT_CHAR_CAP]
        if len(title) > HOOK_OUTPUT_CHAR_CAP:
            entry["tool_name_truncated"] = True
    if tool_input is not None and input_cut:
        entry["tool_input_truncated"] = True
    entry["tool_response"] = response
    mids = getattr(turn.slot, "_turn_reply_mids", None)
    turn._stop_hook_calls.append((mids[-1] if mids else None, entry))


def _redacted_turn_transcript(entries: list[dict]) -> list[dict]:
    """*entries* (:func:`_turn_transcript_entries`) as a Stop hook reads them.

    Each text entry is redacted in full through the loaded credential policy, with
    the owner's redaction off too, as a call entry was when it was kept
    (:func:`_record_stop_hook_call`).
    """
    with always_scan():
        for entry in entries:
            if entry["type"] == "text":
                entry["text"] = redact_via_context(entry["text"])
    return entries


async def _turn_stop_hook(turn: _ChatTurn) -> None:
    """The Stop hook, the continuations it and a tool refusal queue, the reply's Slack and cross-surface legs."""
    _answer_text = turn._answer_text
    _mirror_chan = turn._mirror_chan
    _mirror_post_ts = turn._mirror_post_ts
    _mirror_thread = turn._mirror_thread
    _refusal_notices = turn._refusal_notices
    _refusal_notices_settled = turn._refusal_notices_settled
    _stop_reason = turn._stop_reason
    _turn_flushed_visible_text = turn._turn_flushed_visible_text
    _slash_withholds_mirror = turn._slash_withholds_mirror
    needs_session_reset = turn.needs_session_reset
    session_key = turn.session_key
    slot = turn.slot
    state = turn.state
    # Pass the full redacted final assistant segment (text after the last
    # tool call, end-of-turn plan/OPTIONS processing applied) to Stop hooks.
    # fire() matches Stop hooks against this and puts it on stdin as
    # ``assistant_text``; run_script_hook caps ONLY the KIROCREW_HOOK_CONTEXT
    # env var (ARG_MAX safety). The full segment is passed (not sliced to
    # [:500]) so the tail — e.g. the harness [OPTIONS:] line — reaches both
    # the matcher and the hook body.
    # A hook is a sink no output seam lists: it reads the text redacted in full,
    # inside the turn's chat seam with the owner's redaction off too.
    with always_scan():
        _final = redact_credentials(redact_exfiltration_urls(turn.assistant_text)[0])[0]
    # The whole turn for the hook (``turn_transcript``), its text redacted in full
    # off the loop. A turn a linked channel thread started gets none.
    _transcript = (
        None
        if turn._directive_channel_origin
        else await asyncio.to_thread(_redacted_turn_transcript, _turn_transcript_entries(turn))
    )
    # Report how deep this hook-continuation run is so a gate hook can
    # diagnose or apply a stricter limit than the configurable backstop.
    _stop_hook_out = await _fire(
        turn,
        HOOK_EVENT_STOP,
        _final,
        hook_continuation_count=slot._hook_continuation_depth,
        turn_transcript=_transcript,
    )

    # ── Stop-hook continuation ─────────────────────────────────────────
    # A Stop hook that exits 0 and prints {"decision": "block", "reason":
    # ...} asks the harness to continue with `reason` as the next message
    # (https://kiro.dev/docs/hooks/types#agent-stop), so a hook can judge the
    # finished turn and keep the session going — a test-gate hook, or one that
    # auto-continues a trivial read — without a round-trip to the user.
    # Suppressed on a user stop or a pending reset so a hook can never
    # override the Stop button. A configurable consecutive-turn backstop
    # bounds faulty always-block hooks; 0 explicitly disables that backstop.
    # The dequeue loop in _run_chat's finally dispatches accepted continuations.
    # `user_stopped` is read live: a Stop initiated during this turn
    # (streaming, completion persistence, or the hook _fire above) may have
    # resolved already -- stop_turn() reporting "idle" resets _stop_state --
    # and only the generation counter still says it happened.
    if should_queue_hook_continuation(needs_session_reset, user_stopped=_stop_pressed(turn)):
        _hook_reasons = parse_hook_continuations(_stop_hook_out)
        # No block decision -> nothing to queue; skip the cap load and
        # arithmetic on the common empty path (also what the old
        # `_hook_reasons and _nudge_cap` short-circuit did).
        if _hook_reasons:
            _nudge_cap = (await asyncio.to_thread(KiroCrewConfig.load)).agent.max_stop_hook_nudges
            # Config loading yields to the event loop. Recheck the Stop
            # boundary before mutating the queue so a Stop that lands during
            # that await cannot be bypassed by the stale outer guard.
            if not should_queue_hook_continuation(
                needs_session_reset, user_stopped=_stop_pressed(turn)
            ):
                _hook_reasons = []
        else:
            _nudge_cap = 0
        # The cap bounds TOTAL consecutive continuation turns, and one Stop
        # event can carry several block reasons, so clamp to the remaining
        # budget rather than checking depth once and queueing all of them.
        # _hook_continuation_depth only counts turns that have RUN, so also
        # subtract continuations already sitting in the queue from an earlier
        # multi-reason event: they will run and add depth, and ignoring them
        # lets each event recompute room from depth alone and overshoot.
        _pending = [
            _it["content"]
            for _it in slot._queue
            if is_synthetic_recovery_item(_it)
            and _it["content"].startswith(HOOK_CONTINUATION_RECOVERY_PREFIX)
        ]
        # A hook that asks again before its instruction ran has asked once.
        _asked = [f"{HOOK_CONTINUATION_RECOVERY_PREFIX}\n{_r}" for _r in _hook_reasons]
        _hook_nudges = [_nudge for _nudge in _asked if _nudge not in _pending]
        _room = (
            len(_hook_nudges)
            if not _nudge_cap
            else max(0, _nudge_cap - slot._hook_continuation_depth - len(_pending))
        )
        # A provider-budget or no-reply recovery may already be queued at the head. It
        # finishes the interrupted answer before Stop-hook instructions, and an
        # instruction asked for again keeps its place ahead of the new ones.
        _hook_insert_index = 0
        _no_reply_id = replays_of(slot).entry_id(ReplayFamily.NO_REPLY)
        for _index, _item in enumerate(slot._queue):
            if (
                _item["id"] == _no_reply_id
                or has_recovery_provenance(_item, RecoveryProvenance.PROVIDER_BUDGET_ARTIFACT)
                or (is_synthetic_recovery_item(_item) and _item["content"] in _asked)
            ):
                _hook_insert_index = _index + 1
        # queue_insert at one fixed position prepends, so insert in reverse to
        # keep several hooks' instructions in firing order.
        for _nudge in reversed(_hook_nudges[:_room]):
            _queue_recovery(turn, _hook_insert_index, _nudge, kind=SYNTHETIC_RECOVERY_KIND)
        if _room < len(_hook_nudges):
            # The run reached the cap: some (or all) reasons were refused.
            # Surface an inject row (renders as a halt card carrying the
            # reached depth) but dispatch nothing for the excess. This is the
            # backstop against a buggy always-block hook looping an
            # unattended session. `0` disables the cap entirely.
            _dropped = len(_hook_nudges) - _room
            slot.append(
                "inject",
                f"{HOOK_HALTED_RECOVERY_PREFIX} #{slot._hook_continuation_depth}\n"
                f"A Stop hook asked to continue, but this run reached "
                f"agent.max_stop_hook_nudges = {_nudge_cap} "
                f"(depth {slot._hook_continuation_depth}); {_dropped} nudge(s) "
                f"were dropped and the run was halted. Raise or disable the "
                f"cap in config to allow more.",
                "msg msg-inject",
            )
            state.push_slots_update()

    # ── Tool-refusal recovery (FALLBACK) ───────────────────────────────
    # The primary path already ran: each deny steered its reason into this
    # turn before answering the permission request, so a model on a
    # steer-capable backend has been told and no extra turn is owed. This
    # continuation covers what that could not reach — a backend without
    # mid-turn steer, or a notice the backend never echoed as folded in
    # (the turn died before a model-inference boundary). Then hand the
    # reason back so the model can adapt — an allowed alternative, a
    # different tool, or a reasoned stop — instead of stalling for the user.
    # Skipped on a user stop or when a session reset is already re-queuing.
    # No turn cap by design: the model decides when to stop, and the user's
    # Stop button stays the hard breaker. The dequeue loop in _run_chat's
    # finally picks this up and dispatches it.
    #
    # `answered` decides WHICH body is sent. A turn that produced its own
    # answer despite the block did not end early, so telling it to "continue
    # where you left off" makes it answer the same question a second time —
    # once per blocked call, each a full billed turn. The reason still has to
    # be delivered (without steer this turn is its only channel), so the
    # answered variant carries it as awareness and forbids the restatement
    # instead of suppressing the turn. `_answer_text` is the turn's own answer
    # with backend control notices removed; `_produced_visible_output` covers
    # the paths that reset `assistant_text` after emitting (steer cut,
    # compaction, clear, agent switch) — the same pair the other "did this turn
    # say anything" checks in _turn_settle_answer and _turn_ending_chain use.
    # That pair alone is NOT enough here, because unlike those checks this one
    # can be reached with the answer BEFORE the block: the model answers, then
    # calls a tool, and the tool boundary flushes the answer out of
    # `assistant_text` (_on_tool_call / _on_permission_request) while the user
    # has already read it on screen. `_turn_flushed_visible_text` carries that
    # third case, so the ordering answer-then-block gets the same awareness
    # body as block-then-answer instead of being told to continue and
    # re-deriving what is already on screen.
    #
    # The user-cancel input is the host's live Stop signal, not the wire
    # stop reason: on codex the ONLY reject option a command approval
    # advertises is `cancel`, which aborts the turn with stopReason
    # "cancelled" -- the refusal's own consequence, not a Stop press, and
    # this continuation is the only channel that still reaches its model.
    #
    # Only the refusals still owed a recovery: a transport refusal past the
    # recovery cap stays in ``_refusal_reasons`` so no other retry takes the turn
    # for an empty one, and owes nothing here.
    _owed_reasons = _owed_refusal_reasons(turn)
    if should_queue_refusal_recovery(
        _owed_reasons,
        needs_session_reset,
        user_stopped=_stop_pressed(turn),
        notices_sent=len(_refusal_notices) + _refusal_notices_settled,
        notices_pending=len(_refusal_notices),
    ):
        _recovery_hint = ""
        for _r_title, _r_reason in _owed_reasons:
            _recovery_hint = await _credential_tool_hint_for(_r_reason, DENY_CAUSE_POLICY, _r_title)
            if _recovery_hint:
                break
        # The hint lookup above yields to the event loop. Re-read the Stop
        # signal before the queue write, exactly as the hook-continuation
        # gate does after its config load: a Stop that lands during that
        # await must not be bypassed by the outer gate's earlier read.
        _recovery_body = (
            ""
            if _stop_pressed(turn)
            else build_refusal_recovery_prompt(
                _owed_reasons,
                credential_tool_hint=_recovery_hint,
                answered=(
                    bool(_answer_text.strip())
                    or turn._produced_visible_output
                    or _turn_flushed_visible_text
                ),
                # The backend ended the blocked turn as cancelled: it will
                # tell the model the user interrupted, so the body must say
                # otherwise.
                turn_aborted=(_stop_reason == STOP_REASON_CANCELLED),
                causes=turn._refusal_causes,
            )
        )
        if _recovery_body:
            _queue_recovery(
                turn,
                0,
                f"{REFUSAL_RECOVERY_PREFIX}\n{_recovery_body}",
                kind=SYNTHETIC_RECOVERY_KIND,
                payload=RecoveryPayload.CONTINUATION,
            )

    # ── Bidirectional sync: mirror response to linked Slack thread ──
    # Gated on the SAME audience fence as the channel-neutral leg below. Slack is
    # a cross-surface audience like any other: it resolves its thread owner live
    # (`get_session_for_thread`) and carries supersession handling precisely
    # because a relink can land mid-turn, so a peer steer admitted against an
    # unlinked target can have its reply published here to a conversation the
    # authorization never saw. Fencing only the non-Slack leg would leave the
    # busier surface open. The destination is the thread cached at turn start,
    # not the live binding, so it is judged as the room it is
    # (`slack_publication_withheld`) beside the live comparison.
    #
    # Publish the turn's WHOLE answer, not the post-last-tool remnant in
    # `turn.assistant_text`: a tool boundary flushes and resets that
    # accumulator, so a turn that answers before its last tool call would
    # otherwise mirror a fragment or nothing. The gate reads the full text
    # too, so an answer fully flushed before the last tool (empty
    # `assistant_text`) still publishes.
    #
    # kiro-cli's [STEERING steer-…] ack is protocol. The reply row keeps it for
    # the dashboard's chip; the thread gets the answer without it, so a reply
    # that is only the ack publishes nothing. The blank lines an ack leaves at
    # either end go with it; the first line keeps its indentation.
    _mirror_reply_text, _mirror_final_segment = (
        strip_steering_markers(_text).lstrip("\n").rstrip() for _text in _turn_full_reply_text(turn)
    )
    if not _mirror_reply_text.strip() and turn._terminal_directive_applied:
        # A quiet end (``nothing_to_do``) is the turn's answer. The dashboard
        # shows it on the tool card, but the thread's only trace would be a task
        # step folded inside the collapsed stream, so a quiet patrol cycle reads
        # there as one that never ran. Post the outcome line as the reply. It
        # asks nothing, so no options control is minted from it.
        _mirror_reply_text = turn._terminal_directive_text
        _mirror_final_segment = ""
    _mirror_paused_in_wait = False
    if _mirror_reply_text and _mirror_thread and _mirror_chan and not state.slack_client:
        # A reconnect took the client: wait for it, then re-read the pause as turn start does.
        await wait_for_slack_reconnect(state)
        _mirror_paused_in_wait = slack_mirror_is_paused(state, session_key)
    if (
        _mirror_reply_text
        and _mirror_thread
        and _mirror_chan
        and not cross_surface_withheld(state, slot)
        and not slack_publication_withheld(state, slot, _mirror_chan, _mirror_thread)
        and not _mirror_paused_in_wait
        and slack_reply_client(state, session_key, _mirror_chan, turn=turn)
    ):
        try:
            from kiro_crew.slack.format import (  # circular: slack.format -> dashboard.state -> chat
                build_options_blocks,
                extract_options,
            )
            from kiro_crew.slack.no_stream_reply import post_reply_text

            # Extract the OPTIONS tag from the RAW text, before rendering.
            # It is a plain-text marker, so pulling it off after conversion
            # means whatever conversion did to the tail decides whether the
            # controls render at all -- and a >39,000-char turn loses the tag
            # entirely to to_slack_mrkdwn's self-truncation.
            #
            # Actionable choices come from the FINAL segment alone -- the
            # newest reply row -- matching the dashboard, which reads only the
            # last assistant row. Reading the newest row rather than
            # `turn.assistant_text` keeps a final OPTIONS ask whose row was
            # flushed before a text-less last tool call, which empties
            # `turn.assistant_text`. The mirrored BODY joins every reply row,
            # so a marker in an earlier segment is stripped from it too (a
            # single extract_options over the join takes the first and leaves
            # the rest as literal text) -- but it never becomes a control:
            # minting one for an earlier segment's choices, or for a question
            # the turn moved past and ended without a marker, puts stale
            # buttons on the thread whose click sends a superseded answer
            # back to the session.
            _, _mirror_options = extract_options(_mirror_final_segment)
            _mirror_body = _mirror_reply_text
            while True:
                _mirror_body, _these_options = extract_options(_mirror_body)
                if not _these_options:
                    break

            # The answer starts here: a step list renewed from now on would open
            # under it, so the renewal timer stops first.
            await _stop_mirror_stream_renewal(turn)
            # The "Thinking…" placeholder (still up on a turn that ran no tool)
            # goes before the answer lands.
            turn._mirror_thinking_ts = await _retire_mirror_thinking(
                state.slack_client, _mirror_chan, turn._mirror_thinking_ts
            )
            # Local images, before any split, through the gates every mirror leg
            # shares (``_cross_surface_images``) and Slack's own renderer budgets
            # and upload step. A picture that is not sent is named, never pathed.
            from kiro_crew.slack.files import UPLOAD_LIMITS as _slack_upload_limits
            from kiro_crew.slack.files import upload_outbound_files as _slack_upload

            _mirror_body, _mirror_files, _mirror_notes = await _cross_surface_images(
                state, session_key, "slack", _mirror_body, _slack_upload_limits
            )

            if _mirror_body or not _mirror_files:
                await post_reply_text(
                    state.slack_client, _mirror_chan, _mirror_body, _mirror_post_ts
                )
            if _mirror_files:
                for _failed in await _slack_upload(
                    state.slack_client, _mirror_chan, _mirror_post_ts or "", _mirror_files
                ):
                    _mirror_notes.append(
                        f"Warning: Couldn't upload: {_local_file_name(_failed.dest)}"
                    )
            if _mirror_notes:
                await post_reply_text(
                    state.slack_client, _mirror_chan, "\n".join(_mirror_notes), _mirror_post_ts
                )
            if _mirror_options:
                # Keep the ts this posts: the control has to be spendable
                # later, and discarding the ts is what leaves a superseded
                # question clickable forever. build_options_blocks already
                # redacts each choice through redact_for_display, so nothing
                # extra is needed here.
                # The asker is THIS session, named explicitly. Resolving it
                # from the thread would name whoever owns the thread at mint
                # time, so a relink landing mid-turn would stamp the control
                # with a conversation that never asked the question.
                _mirror_token = await asyncio.to_thread(mint_options_token, state, session_key)
                _mirror_blocks = build_options_blocks(
                    _mirror_options, staleness_token=_mirror_token
                )
                # The thread's owner BEFORE the post. A relink landing while
                # post_blocks is in flight moves the conversation to another
                # session, and a control recorded under the key this turn
                # started with would be filed where that session's expiry
                # never looks -- and clickable into a conversation it does not
                # belong to. Same treatment the other two posting paths get.
                _pre_owner = (
                    state.sessions.get_session_for_thread(_mirror_thread) or session_key
                    if getattr(state, "sessions", None)
                    else session_key
                )
                _mirror_ts = await state.slack_client.post_blocks(
                    _mirror_chan,
                    _mirror_blocks,
                    "Options",
                    _mirror_post_ts,
                )
                if _mirror_ts:
                    _owner = (
                        state.sessions.get_session_for_thread(_mirror_thread) or session_key
                        if getattr(state, "sessions", None)
                        else session_key
                    )
                    remember_slack_options(
                        state,
                        _owner,
                        PostedOptions(
                            channel=_mirror_chan,
                            ts=_mirror_ts,
                            choices=tuple(_mirror_options),
                            blocks=tuple(_mirror_blocks),
                        ),
                    )
                    if _owner != _pre_owner:
                        # An owner change IS supersession: the question we just
                        # posted would be answered into a conversation that has
                        # moved on. Narrowed to OUR ts so a control the new
                        # owner recorded meanwhile survives.
                        await expire_slack_options(state, _owner, ts=_mirror_ts)
            # A turn answering a message routed from this thread speaks there too.
            await _speak_linked_reply(turn, _mirror_body)
        except Exception:
            # WARNING, not DEBUG: a swallowed failure here loses the turn's
            # reply on the linked thread with no other trace, and the lost
            # reply is user-visible.
            logger.warning("Failed to mirror response to Slack", exc_info=True)

    # Channel-neutral leg: deliver the completed reply to a linked non-Slack
    # proactive channel (e.g. Telegram) via Transport.send_message. Slack is
    # handled above by its dedicated streaming mirror. Only a slash command is
    # withheld: it has no mirrored question, whereas every requeue site runs
    # downstream of the user-message leg in _turn_dispatch_gates, so a recovery reply
    # always has a preceding question on the linked surface — withholding it would strand
    # that question unanswered. The audience fence is judged INSIDE the leg, on
    # the one binding read the send resolves its target from: asked here first,
    # the decision and the delivery would be two reads with the off-loop
    # mirror-link writer free to retarget between them. The text is the turn's
    # whole answer, as on the Slack leg: `turn.assistant_text` is only the
    # segment after the last tool call. It goes out without kiro-cli's
    # [STEERING steer-…] ack, as on the Slack leg. Each segment loses its ack
    # before the join, so an earlier segment's `[OPTIONS:]` trailer that an ack
    # followed is still its last line and is stripped with the other stale asks.
    if not _slash_withholds_mirror:
        _xs_reply = (
            _cross_surface_reply_text(
                [strip_steering_markers(_seg) for _seg in _turn_reply_segments(turn)],
                strip_steering_markers(turn.assistant_text),
            )
            .lstrip("\n")
            .rstrip()
        )
        if not _xs_reply.strip() and turn._terminal_directive_applied:
            # Same quiet end as the Slack leg above: the outcome line is the reply.
            _xs_reply = turn._terminal_directive_text
        await _deliver_cross_surface_reply(state, session_key, _xs_reply, slot=slot)


async def _fallback_turn_project(
    turn_project: str, session_cwd: Any, session_key: str, backend_override: str | None
) -> str:
    """The folder a turn runs in when its start fell back from a hidden scratch folder.

    The chat keeps storing the earlier run's scratch folder, so the turn's own project
    still names it while the session runs in the default folder. Returns that folder,
    or ``""`` when the turn's project is the one the session runs in. *session_key*
    and *backend_override* are the ones the turn's claim started the session with.
    """
    if not turn_project or not isinstance(session_cwd, str) or not session_cwd:
        return ""
    if session_cwd == turn_project:
        return ""
    from kiro_crew.session_allocation_parts.get_or_create import _stored_cwd_is_hidden_scratch

    if await asyncio.to_thread(
        _stored_cwd_is_hidden_scratch, turn_project, None, session_key, backend_override
    ):
        return session_cwd
    return ""


def _surface_startup_notice(state: DashboardState, slot: _ChatSlot, provider: Any) -> None:
    """Show a start problem the provider recorded, once, as a transcript error row.

    The start went on (a failed reopen started a new sandbox), but something the
    user had was not reopened, so it is an error, not routine news. ``meta.kind``
    names it, so the error card shows the localized sentence; the text is the
    channel fallback.
    """
    notice = getattr(provider, "startup_notice", None)
    if not isinstance(notice, tuple) or len(notice) != 2:
        return
    token, text = notice
    provider.startup_notice = None
    from kiro_crew.session_allocation_parts.get_or_create import HIDDEN_SCRATCH_CWD_NOTICE

    if token == HIDDEN_SCRATCH_CWD_NOTICE:
        # The chat's stored folder is left as it is, so every fresh start of this
        # chat falls back again: say so once per chat per gateway run, in memory.
        if slot._hidden_scratch_notice_shown:
            return
        slot._hidden_scratch_notice_shown = True
    append_and_surface(state, slot, "error", text, "msg msg-err", meta={"kind": token})
