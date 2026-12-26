"""A code channel's runtime slash commands: ``/summarize``, ``/wrap-up``, ``/create-pr``.

Slack lets the channel's agent register its own commands at runtime
(``agents.conversations.setCommands``, a full replacement of THIS app's set) and
delivers an invocation like a manifest slash command; over Socket Mode it arrives
as a ``slash_commands`` envelope, so ``slack/events.py`` hands it to
:func:`handle_slash` before its own ``/kirocrew`` routing.

**What is registered** (:func:`desired_commands`): ``/summarize`` and
``/wrap-up`` always; ``/create-pr`` only while the CHANNEL can open a pull
request (:func:`pr_capability`: the channel has a git worktree, its remote is
a GitHub repository this install may reach, and ``gh`` is signed in for that
host). The gate is deliberately not the bound agent's own tool set: a conductor
that never edits files is offered ``/create-pr`` too, and its prompt lets it
dispatch a worker on the channel's own worktree and branch. The set is
re-checked at every turn start, off the turn's path, and sent only when it
changed.

**What an invocation does.** Each command becomes a prompt for the bound
session, delivered the way a message typed in the channel is: the sender is
authorized against the channel's ORIGIN conversation first (allowed user, origin
still admits the bot), then the edition's message gate is asked
(:func:`~kiro_crew.slack.message_gate.turn_admitted`), and every decision is
SEL-audited. ``/wrap-up`` also arms the wrap-up fallback (:mod:`.wrapup`). Slack
may deliver one invocation twice; a repeat (same ``trigger_id``) is dropped with
no side effect.

``/kirocrew agent [<name>]`` and ``/kirocrew approval [<normal|reads|trust>]`` -- the
app's manifest command, typed in a code channel -- arrive here too and are
answered by :mod:`.agent_picker` and :mod:`.approval_picker` after the same
gates; they are never delivered to the session as a prompt.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import time
import weakref
from collections.abc import Awaitable, Callable
from typing import Any

from kiro_crew import slack_manifest
from kiro_crew.slack.code_channels import notices, surface, tabs
from kiro_crew.slack.code_channels.binding import code_channels_on, live_config
from kiro_crew.slack.code_channels.models import UNAVAILABLE_ERRORS, CodeChannelApiError
from kiro_crew.slack.code_channels.store import Binding, store
from kiro_crew.slack.code_channels.surface_store import get_async as surface_get
from kiro_crew.slack.code_channels.surface_store import update_async as surface_update
from kiro_crew.slack.code_channels.workspace import core, publishing
from kiro_crew.slack.message_gate import turn_admitted

logger = logging.getLogger(__name__)

SUMMARIZE = "summarize"
WRAP_UP = "wrap-up"
CREATE_PR = "create-pr"
#: ``/kirocrew agent [<name>]``: a sub-command of the app's manifest command,
#: not a registered channel command (see :mod:`.agent_picker`).
AGENT = "agent"
#: ``/kirocrew approval [<normal|reads|trust>]`` (see :mod:`.approval_picker`).
APPROVAL = "approval"
#: The ``/kirocrew`` sub-commands a code channel answers itself.
_APP_SUBCOMMANDS = frozenset({AGENT, APPROVAL})
#: Each sub-command's denial reason on the ``slack.code_channel.command`` row.
_REFUSED_REASON = {AGENT: "agent change refused", APPROVAL: "approval mode change refused"}

_COMMANDS: dict[str, dict[str, str]] = {
    SUMMARIZE: {
        "name": SUMMARIZE,
        "description": "Summarize this session: what changed and what is still open",
    },
    WRAP_UP: {
        "name": WRAP_UP,
        "description": "Finish up and post a summary with an Archive button",
        "argument_hint": "[anything to add]",
    },
    CREATE_PR: {
        "name": CREATE_PR,
        "description": "Open a pull request for this channel's branch",
        "argument_hint": "[title]",
    },
}

#: Answers that mean this channel cannot take commands at all: stop asking.
#: Only channel-specific codes are stored; an install-wide answer
#: (``UNAVAILABLE_ERRORS``) is the client's to latch and clears on reconnect.
#: ``is_archived`` is not here: an unarchive undoes it, so storing it would leave
#: an unarchived channel without its commands for good (the next sync retries).
_DISABLING = frozenset({"not_agent_channel", "channel_not_found", "not_authorized"})

#: How long a ``gh`` sign-in answer is trusted, by outcome.
_GH_OK_TTL = 600.0
_GH_FAIL_TTL = 120.0
_gh_cache: dict[str, tuple[bool, float]] = {}

#: Weak: a lock goes once nobody holds or awaits it.
_locks: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()
_tasks: set[asyncio.Future[Any]] = set()

_seen: Any = None

NOT_A_CODE_CHANNEL_TEXT = "That command works only in a Kiro Crew code channel."
NOT_AUTHORIZED_TEXT = "⛔ You are not authorized to use this command here."
ARCHIVED_TEXT = "This channel is archived."
NO_PR_TEXT = {
    "not_a_repo": "This session's project is not a git repository, so there is no branch to open a pull request from.",
    "broken_gitfile": "This session's project has a `.git` file that points at a git directory that is missing or invalid, so there is no branch to open a pull request from.",
    "git_dubious_ownership": "git refuses this session's project because another user owns it (see git's `safe.directory` setting), so there is no branch to open a pull request from.",
    "git_permission_denied": "git cannot read this session's project (permission denied), so there is no branch to open a pull request from.",
    "git_probe_failed": "git could not open this session's project as a repository, so there is no branch to open a pull request from.",
    "no_github_remote": "This repository has no GitHub remote, so I can't open a pull request for it.",
    "host_not_allowed": "This repository's GitHub host isn't one this Kiro Crew may reach.",
    "gh_not_signed_in": "The GitHub CLI isn't signed in on this machine (`gh auth login`), so I can't open a pull request.",
}
ACK_TEXT = "Running `/{name}`…"
WRAP_UP_FAILED_TEXT = (
    "I couldn't start `/wrap-up` just now. Nothing was run; try again in a moment."
)
#: How the prompt names a command the context bar ran.
ACTION_LABELS = {CREATE_PR: "Create PR"}


def _lock(channel_id: str) -> asyncio.Lock:
    lock = _locks.get(channel_id)
    if lock is None:
        lock = _locks[channel_id] = asyncio.Lock()
    return lock


def _spawn(coro: Awaitable[Any]) -> None:
    task = asyncio.ensure_future(coro)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def drain() -> None:
    """Wait for background command syncs (tests, shutdown)."""
    # Only the running tasks: a finished one leaves the set on a later loop pass,
    # and gathering only finished tasks never yields (3.12+), so this would spin.
    while pending := [task for task in _tasks if not task.done()]:
        await asyncio.gather(*pending, return_exceptions=True)


# ── Capability ────────────────────────────────────────────────────────────


async def _gh_signed_in(host: str) -> bool:
    cached = _gh_cache.get(host)
    now = time.monotonic()
    if cached is not None and cached[1] > now:
        return cached[0]
    ok = False
    try:
        from kiro_crew.dashboard.source_providers import runner

        user = await runner._run_json("gh", "api", "user", host=host)
        ok = isinstance(user, dict) and bool(user.get("login"))
    except Exception as exc:
        logger.info("code channel: gh sign-in check for %s failed: %s", host, exc)
    _gh_cache[host] = (ok, now + (_GH_OK_TTL if ok else _GH_FAIL_TTL))
    return ok


async def pr_capability(binding: Binding) -> tuple[bool, str]:
    """``(can_open, reason)``: whether the bound session can open a pull request."""
    from kiro_crew.slack.code_channels.workspace import git_ops
    from kiro_crew.slack.code_channels.workspace.pr import _github_host_allowed
    from kiro_crew.slack.code_channels.workspace.remote import parse_remote
    from kiro_crew.slack.code_channels.workspace.store import WorkspaceStore

    try:
        record = await asyncio.to_thread(WorkspaceStore().get, binding.team_id, binding.channel_id)
        tree = record.worktree if record is not None else ""
        if not tree or not await asyncio.to_thread(os.path.isdir, tree):
            # The bind's record of git refusing the project, when that is why.
            skipped = record.worktree_skipped if record is not None else ""
            return False, skipped if skipped in NO_PR_TEXT else "not_a_repo"
        repo = parse_remote(await asyncio.to_thread(git_ops.remote_url, tree))
    except Exception:
        logger.debug("code channel PR capability unreadable", exc_info=True)
        return False, "not_a_repo"
    if repo is None:
        return False, "no_github_remote"
    if not _github_host_allowed(repo.host):
        return False, "host_not_allowed"
    if not await _gh_signed_in(repo.host):
        return False, "gh_not_signed_in"
    return True, ""


def desired_commands(can_open_pr: bool) -> list[dict[str, str]]:
    names = [SUMMARIZE, WRAP_UP] + ([CREATE_PR] if can_open_pr else [])
    return [dict(_COMMANDS[n]) for n in names]


def _digest(commands: list[dict[str, str]]) -> str:
    body = json.dumps(commands, sort_keys=True)
    return hashlib.sha256(body.encode()).hexdigest()


# ── Registration ──────────────────────────────────────────────────────────


async def sync_commands(binding: Binding) -> None:
    """Register the channel's command set when it changed (never raises).

    Admitted at the stop fence: a Stop during its reads sends nothing."""
    channel = binding.channel_id
    token = surface.admit()
    try:
        if surface.channel_stopped(channel):
            return  # stopped earlier in this turn: the next turn syncs
        if not code_channels_on(live_config()) or await surface.is_archived(binding):
            return
        if not await surface.outbound_permitted():
            return
        if surface.channel_policy_refusal(
            channel, operation="slack.code_channel.commands", caller="slack_code_channel"
        ):
            return  # no gh probe and no store write for a refused channel
        async with _lock(channel):
            record = await surface_get(channel)
            if surface.channel_policy_refusal(
                channel, operation="slack.code_channel.commands", caller="slack_code_channel"
            ):
                return  # again after the lock and the read, before the gh probe
            # An install-wide code stored by an older build is not about this
            # channel: ignore it so the record recovers.
            if (
                record is not None
                and record.commands_off
                and record.commands_off not in UNAVAILABLE_ERRORS
            ):
                return
            can_pr, _ = await pr_capability(binding)
            commands = desired_commands(can_pr)
            digest = _digest(commands)
            if record is not None and record.commands_digest == digest:
                return
            client = surface.client()
            if client is None:
                return
            if await surface.write_refusal(channel, binding, activation=True):
                return  # refused right before the write; the next turn start re-syncs
            try:
                # Asked again at the client's commit point, after its own await.
                with surface.send_fence(
                    lambda: surface.write_refusal_now(channel, binding, activation=True)
                ):
                    await client.set_commands(channel, commands)
            except CodeChannelApiError as exc:
                if exc.code in _DISABLING and surface.commit_if_not_stopped(channel):
                    await surface_update(channel, commands_off=exc.code)
                    logger.info("code channel %s: commands off (%s)", channel, exc.code)
                    from kiro_crew.slack.code_channels.notices import notify_refusal

                    await notify_refusal(channel, exc.code, session_key=binding.session_key)
                else:
                    logger.info("code channel %s: commands not set: %s", channel, exc.code)
                return
            # Stopped during the send: the next turn's sync records it instead.
            if surface.commit_if_not_stopped(channel):
                await surface_update(channel, commands_digest=digest)
    except Exception:
        logger.warning("code channel %s: command sync failed", channel, exc_info=True)
    finally:
        surface.release(token)


async def forget_refusals(team_id: str, channel: str, *, required: bool) -> None:
    """Drop what Slack refused a channel that is about to be adopted (again).

    The refusals were about the binding the channel lost, so the next sync and the
    next context bar ask Slack once more, and a channel still refused stores its
    code (and tells its people) again. Under the locks the writers of those codes
    hold. *required* (all but a channel we just opened): a failure raises, so the bind is
    not written over a kept refusal and the next message tries again. Else it is logged.
    """
    try:
        # First: it waits out a bar write under way, whose notice then goes below.
        if (service := core.service()) is not None:
            await publishing.forget_refusal(service, team_id, channel)
        tabs.forget(channel)  # the watch may never have seen the channel unbound
        async with _lock(channel), notices.lock(channel):
            record = await surface_get(channel)
            stored = record is not None and (
                record.commands_off or record.commands_digest or record.notices
            )
            if stored and surface.commit_if_not_stopped(channel):
                await surface_update(channel, commands_off="", commands_digest="", notices=())
    except Exception:
        if required:
            raise
        logger.warning("code channel %s: refusals not cleared", channel, exc_info=True)


async def on_turn_start(binding: Binding, _event: Any) -> None:
    """Turn-start hook: re-check the command set without holding up the turn."""
    _spawn(sync_commands(binding))


# ── Invocation ────────────────────────────────────────────────────────────


def _first_delivery(payload: dict[str, Any]) -> bool:
    """False for a repeat of an invocation already handled."""
    key = str(payload.get("trigger_id") or "")
    if not key:
        # No id: a redelivery cannot be told from a deliberate repeat, so run it.
        return True
    global _seen
    if _seen is None:
        from kiro_crew.slack.events import SeenCache

        _seen = SeenCache()
    return not _seen.check_and_add("code_channel_command:" + key)


async def _pr_target(binding: Binding) -> tuple[str, str]:
    """``(worktree, branch)`` the channel's pull request is opened from ("" unknown)."""
    from kiro_crew.slack.code_channels.workspace.store import WorkspaceStore

    try:
        record = await asyncio.to_thread(WorkspaceStore().get, binding.team_id, binding.channel_id)
    except Exception:
        logger.debug("code channel PR target unreadable", exc_info=True)
        return "", ""
    if record is None:
        return "", ""
    return record.worktree, record.branch


def _prompt(
    name: str,
    user: str,
    text: str,
    *,
    worktree: str = "",
    branch: str = "",
    tag: str = "",
    via: str = "command",
) -> str:
    if via == "action":
        asked = f"<@{user}> pressed {ACTION_LABELS.get(name, name)} on this Slack code channel's context bar."
    else:
        asked = f"<@{user}> ran /{name} in this Slack code channel."
    if tag:
        asked += f" ({tag})"
    extra = f"\nThey added: {text}" if text else ""
    if name == SUMMARIZE:
        body = (
            "Summarize this session for the people in the channel: what was asked, what "
            "you did, what changed (files, branch, pull request, CI) and what is still "
            "open. Keep it short and reply here."
        )
    elif name == CREATE_PR:
        title = f' Title it "{text}".' if text else ""
        where = (
            f" The channel's branch is `{branch}`, checked out in the worktree `{worktree}`."
            if worktree and branch
            else ""
        )
        # The gate is the channel's capability (worktree + GitHub remote + gh), not
        # the bound agent's tools: a conductor that never edits or runs anything
        # itself still gets the command, and hands the work to a worker. The worker
        # must stay on the channel's own branch, or the context bar never sees the PR.
        body = (
            "Open a pull request for this channel's branch now: commit the finished work, "
            "push the branch and create the pull request with `gh pr create` (ready for "
            f"review unless asked otherwise).{where} If you do not edit files or run "
            "commands yourself (for example you orchestrate workers), dispatch one worker "
            "to do it in that same worktree on that same branch, not a new worktree or "
            "branch, so the channel's context bar picks the pull request up."
            f"{title} Reply here with its link once it is open."
        )
        extra = ""
    else:
        body = (
            "Wrap up this session: finish or set aside what is in flight, then call the "
            "code_channel_wrap_up tool with a short summary of what changed, the branch, "
            "the pull request and its CI, and anything left open. Do not archive the "
            "channel yourself: the people here archive it with the button the summary "
            "carries."
        )
    return f"{asked}\n{body}{extra}"


async def handle_slash(
    orch: Any, payload: dict[str, Any], respond: Callable[[str], Awaitable[None]]
) -> bool:
    """Handle a code-channel command; False when it is not one (normal routing runs).

    Besides the channel's runtime commands, the app's own ``/kirocrew`` command
    is answered here for its ``agent`` and ``approval`` sub-commands
    (:mod:`.agent_picker`, :mod:`.approval_picker`); any other ``/kirocrew``
    text is not ours.
    """
    command = str(payload.get("command") or "").strip().lower().lstrip("/")
    text = str(payload.get("text") or "").strip()
    configured = getattr(getattr(live_config(orch), "slack", None), "command", "")
    # The app's own command: the configured or shown name, or any
    # /kirocrew[-<alias>] the manifest registers (what ``events._handle_slash`` answers).
    app_command = ""
    if slack_manifest.is_app_command(
        f"/{command}", str(getattr(orch, "slack_command", "") or "").lower(), configured
    ):
        app_command = command
        # The same split ``events._handle_slash`` routes sub-commands by.
        parts = text.split(maxsplit=1)
        if not parts or parts[0].lower() not in _APP_SUBCOMMANDS:
            return False
        command, text = parts[0].lower(), (parts[1].strip() if len(parts) > 1 else "")
    if (command not in _COMMANDS and command not in _APP_SUBCOMMANDS) or not code_channels_on(
        live_config(orch)
    ):
        return False
    channel = str(payload.get("channel_id") or "")
    user = str(payload.get("user_id") or "")
    if command in _APP_SUBCOMMANDS and (
        not channel or await asyncio.to_thread(store().get_binding, channel) is None
    ):
        # `/kirocrew agent` / `approval` anywhere but a code channel is the app's
        # own command: left to it, before any gate or side effect here.
        return False
    if not _first_delivery(payload):
        logger.info("code channel command /%s redelivered in %s; ignored", command, channel)
        return True
    await run_command(
        orch,
        command=command,
        channel=channel,
        user=user,
        team=str(payload.get("team_id") or ""),
        text=text,
        respond=respond,
        app_command=app_command,
    )
    return True


async def run_command(
    orch: Any,
    *,
    command: str,
    channel: str,
    user: str,
    team: str,
    text: str,
    respond: Callable[[str], Awaitable[None]],
    via: str = "command",
    app_command: str = "",
) -> None:
    """Every gate and effect of one channel command, after its de-duplication.

    *app_command* is the app's own slash command the owner typed (empty for a
    runtime command or an action); once authorized it becomes the shown name.

    The context bar's Create PR action (:mod:`.actions`) runs this same function
    with ``via="action"``, so a click is authorized, audited and delivered exactly
    as ``/create-pr`` is.
    """
    operation = "slack.code_channel.command"
    resources = f"channel={channel} command=/{command}" + (
        "" if via == "command" else f" via={via}"
    )
    if not surface.workspace_admitted(team):
        surface.audit(
            user, operation, "denied", f"{resources} team_id={team}", "enterprise_origin_mismatch"
        )
        return
    from kiro_crew.messaging.identity import channel_inbound_permitted
    from kiro_crew.slack.channel_policy import channel_refusal

    # The pair every Slack inbound gate makes (events.py, interactions.dispatch):
    # the channels ceiling and the per-channel one (allowed_channel_ids, audited
    # at the policy seam), both before any side effect.
    if not (
        await channel_inbound_permitted("slack")
        and not channel_refusal(channel, operation=operation, caller=user)
    ):
        # Dropped without a reply, as every other inbound gate drops: the
        # response_url is Slack egress, and the transport may be the one refused.
        surface.audit(user, operation, "denied", resources, "channels governance policy")
        return
    binding = await asyncio.to_thread(store().get_binding, channel) if channel else None
    if binding is None:
        surface.audit(user, operation, "denied", resources, "not a bound code channel")
        await respond(NOT_A_CODE_CHANNEL_TEXT)
        return
    if command in _APP_SUBCOMMANDS:
        # `/kirocrew agent` and `/kirocrew approval`: one owner gate, one handler
        # shape (``authorize`` / ``handle_command``), each module's own audit.
        from kiro_crew.slack.code_channels import agent_picker, approval_picker

        picker = agent_picker if command == AGENT else approval_picker
        refusal = await picker.authorize(
            orch, binding, user, team, f"channel={channel} user={user} via={via}"
        )
        if refusal is not None:
            surface.audit(user, operation, "denied", resources, _REFUSED_REASON[command])
            if refusal:
                await respond(refusal)
            return
        surface.audit(user, operation, "allowed", resources)
        if app_command:
            # The owner typed a name this app registered: shown from now on
            # (``events._handle_slash`` does the same).
            orch.slack_command = app_command
        if command == AGENT:
            await agent_picker.handle_command(orch, binding, user, text, respond, team=team)
        else:
            await approval_picker.handle_command(orch, binding, user, text, respond, team=team)
        return
    from kiro_crew.slack.code_channels.routing import (
        Gate,
        InboundResult,
        _origin_of,
        channel_and_origin_permit,
        deliver_directed,
    )
    from kiro_crew.slack.handler import is_allowed_user

    if not is_allowed_user(user):
        surface.audit(user, operation, "denied", resources, "unauthorized sender")
        await respond(NOT_AUTHORIZED_TEXT)
        return
    origin = _origin_of(channel, binding, None)
    # The code channel's own activation applies on top of its origin's, exactly
    # as on the message path (routing.inbound_gate).
    if not channel_and_origin_permit(live_config(orch), channel, origin):
        surface.audit(
            user,
            operation,
            "denied",
            f"{resources} origin={origin}",
            "channel or origin does not admit the bot",
        )
        await respond(NOT_AUTHORIZED_TEXT)
        return
    if await surface.is_archived(binding):
        surface.audit(user, operation, "denied", resources, "archived")
        await respond(ARCHIVED_TEXT)
        return
    target = ("", "")
    if command == CREATE_PR:
        can_pr, reason = await pr_capability(binding)
        if not can_pr:
            surface.audit(user, operation, "allowed", f"{resources} result={reason}")
            from kiro_crew.slack.code_channels.comments import _idle

            # The set offered /create-pr: correct it. After Slack's Stop only once
            # that turn is over (the slot idle), as a pass of its own a later Stop
            # still holds back; while it unwinds, the next turn start re-syncs.
            if not surface.channel_stopped(binding.channel_id):
                _spawn(sync_commands(binding))
            elif _idle(binding):
                with surface.own_pass():
                    _spawn(sync_commands(binding))
            await respond(NO_PR_TEXT.get(reason, NO_PR_TEXT["not_a_repo"]))
            return
        target = await _pr_target(binding)
    if surface.channel_policy_refusal(channel, operation=operation, caller=user):
        # Again at the commit point: the policy may have changed during the
        # awaits above, and nothing is armed or run until it still admits.
        await respond(NOT_AUTHORIZED_TEXT)
        return
    # Before the wrap-up is armed and the reply is sent, so a refused command can be repeated.
    entry = f"/{command}" if via == "command" else f"{via}:{command}"
    if not turn_admitted(orch, channel=channel, sender_id=user, thread_ts=None, entry=entry):
        return
    surface.audit(user, operation, "allowed", resources)
    from kiro_crew.slack.code_channels import wrapup

    # The gates above were read before awaits (the archive read, the PR check,
    # the reply): asked again live right before each act. A person's command is
    # not held back by Slack's Stop (it starts the next turn).
    refusals: list[str] = []

    async def admit(current: Binding | None) -> str:
        # deliver_directed asks it right before the route, after its own awaits
        # (a rebind, the session window's read), on the binding it routes to.
        code = await surface.act_refusal(channel, current, team=team, stop=False)
        if code:
            refusals.append(code)
        return code

    async def tell_refused(refusal: str, *, armed: bool) -> None:
        if armed:
            # This call's own request (its tag), before the reply's await: never
            # one another /wrap-up armed meanwhile.
            wrapup._forget_request(channel, tag)
        surface.audit(user, operation, "denied", resources, f"refused: {refusal}")
        if refusal == "channel_off":
            await respond(NOT_AUTHORIZED_TEXT)
        elif refusal == "archived":
            await respond(ARCHIVED_TEXT)

    delivered = False
    # This request's own tag, minted before any await: every cancel below
    # names it, so it never cancels a newer /wrap-up in the same channel.
    tag = wrapup.new_request_tag() if command == WRAP_UP else ""
    try:
        if command == WRAP_UP:
            refusal = await surface.act_refusal(channel, binding, team=team, stop=False)
            if refusal:
                await tell_refused(refusal, armed=False)
                return
            # Armed before delivery: the turn it starts may begin before the call returns.
            try:
                await wrapup.request_wrap_up(channel, user, tag)
            except Exception:
                # Not armed (request_wrap_up undid itself): say so, run nothing.
                logger.warning("code channel %s: /wrap-up not armed", channel, exc_info=True)
                surface.audit(user, operation, "error", resources, "wrap-up not recorded")
                await respond(WRAP_UP_FAILED_TEXT)
                return
        if via == "action":
            await respond(f"Running {ACTION_LABELS.get(command, command)}…")
        else:
            await respond(ACK_TEXT.format(name=command))
        event = {"channel": channel, "team": binding.team_id}
        delivered = await deliver_directed(
            orch,
            InboundResult(Gate.DIRECTED, binding=binding),
            event,
            _prompt(command, user, text, worktree=target[0], branch=target[1], tag=tag, via=via),
            user,
            admit=admit,
        )
        if refusals:
            # Refused: nothing was delivered, and an armed wrap-up is disarmed below.
            await tell_refused(refusals[-1], armed=command == WRAP_UP)
    except BaseException:
        # A raise or a cancel must not leave the request armed: the next
        # ordinary turn end would post a wrap-up nobody asked for.
        if command == WRAP_UP:
            try:
                await asyncio.shield(wrapup.cancel_wrap_up(channel, tag))
            except Exception:
                logger.warning("code channel %s: wrap-up disarm failed", channel, exc_info=True)
        raise
    if command == WRAP_UP and not delivered:
        await wrapup.cancel_wrap_up(channel, tag)
