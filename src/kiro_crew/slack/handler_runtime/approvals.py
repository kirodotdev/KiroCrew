"""The tool-approval prompts the native Slack path posts and what a click on one means.

The Block Kit prompt, the pending and linked-slot registry entries a click resolves, the
durable Trust a linked dashboard card may grant and the dashboard prompt that mirrors a
Slack one, and the linked-click and late-Trust branches of ``handle_interaction``. The
registries themselves are module state of :mod:`kiro_crew.slack.handler`, and the
functions that answer the wire (``_request_approval``, ``_reject_orphaned_tool``,
``_steer_host_deny``, ``handle_interaction``) stay there because
``test_messaging_deny_notice`` reads every ``reject_tool`` site and its steer window in
that file.

Composed onto :mod:`kiro_crew.slack.handler`; see
:mod:`kiro_crew.slack.handler_runtime`.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from kiro_crew.slack.handler import (
        _ACTION_APPROVE,
        _ACTION_REJECT,
        _ACTION_TRUST,
        _SLACK_SECTION_TEXT_LIMIT,
        _TRUNCATION_MARKER,
        LLMEvent,
        LLMProvider,
        SessionManager,
        SlackClientOps,
        Stats,
        _dashboard_state,
        _linked_approvals,
        add_trusted_session,
        effective_session_key,
        escape_mrkdwn,
        is_allowed_user,
        logger,
        mcp_identity_line,
        redact_credentials,
        redact_exfiltration_urls,
        sel,
        trust_permitted,
        trusted_mcp_identity,
    )


class _PendingApproval:
    """A native tool-approval prompt awaiting its click.

    ``requester`` is the Slack user whose turn asked; a shared user may answer only
    a prompt whose requester they are, Trust included (empty: only the owner may
    answer it).
    """

    __slots__ = (
        "provider",
        "request_id",
        "session_key",
        "future",
        "requester",
        "one_time",
        "failed_yes",
        "answer_failed",
    )

    def __init__(
        self,
        provider: LLMProvider,
        request_id: str | int,
        session_key: str = "",
        requester: str = "",
        one_time: bool = False,
        failed_yes: dict[str, str] | None = None,
    ) -> None:
        self.provider = provider
        self.request_id = request_id
        self.session_key = session_key
        self.requester = requester
        #: A start held for a backend guard (``subagent_backend_guards``): a Trust
        #: press on it approves this call only and grants nothing.
        self.one_time = one_time
        #: The reject's keywords when an Approve or Trust press fails before it is sent.
        self.failed_yes = failed_yes
        #: Such a press failed: the "rejected" the future takes is not the person's.
        self.answer_failed = False
        self.future: asyncio.Future[str] = asyncio.get_running_loop().create_future()


class _LinkedApproval:
    """A tool-approval prompt posted to Slack on behalf of a *linked dashboard
    slot*.

    Unlike :class:`_PendingApproval`, this entry does NOT own the ACP backend
    answer. For a Slack-linked dashboard session the consumer that actually
    calls ``approve_tool`` / ``reject_tool`` is the dashboard's ``_on_permission_prompt``
    (``chat_turn/permission_prompt.py``), parked on the slot's approval *future*. A Slack
    button click here must therefore ONLY resolve that future (via
    ``state.resolve_slot_approval``); the dashboard loop then answers the backend
    exactly once. Calling ``approve_tool`` from here too would answer the
    JSON-RPC request twice.

    ``slot_key`` and ``future`` name the one request the prompt mirrors. A request
    id is the agent's own per-process counter, so two slots can each hold one under
    the same id; the click settles this future on this slot, and an entry without a
    slot settles nothing.

    ``trust_grantable`` carries the server-side durable-grant proof that was true
    of the dashboard card when the prompt was mirrored (see
    :func:`_linked_trust_grantable`). It defaults to False so an entry built
    without it -- and therefore every path that never established the proof --
    cannot grant Trust.

    ``requester`` is the shared user whose Slack message opened the turn that asked
    (:mod:`kiro_crew.slack.turn_requester`); they may answer this prompt too, Trust
    included (still only where ``trust_grantable`` holds). Empty: only the owner may
    answer it.
    """

    __slots__ = ("request_id", "session_key", "trust_grantable", "slot_key", "future", "requester")

    def __init__(
        self,
        request_id: str | int,
        session_key: str,
        trust_grantable: bool = False,
        slot_key: str = "",
        future: asyncio.Future[str] | None = None,
        requester: str = "",
    ) -> None:
        self.request_id = request_id
        self.session_key = session_key
        self.trust_grantable = trust_grantable
        self.slot_key = slot_key
        self.future = future
        self.requester = requester


class _LinkedApprovalEvent:
    """Minimal event shim for :func:`_build_approval_blocks`.

    The dashboard's permission event (``AcpEvent``) and the Slack-native
    ``LLMEvent`` have different shapes, so adapt the few fields the block
    builder reads: ``request_id``, ``title``, ``tool_input``, ``tool_purpose``,
    and the MCP identity with the flag that says whether it is proven.
    """

    __slots__ = (
        "request_id",
        "title",
        "tool_input",
        "tool_purpose",
        "mcp_server_name",
        "tool_name",
        "mcp_identity_trusted",
    )

    def __init__(
        self,
        request_id: str | int,
        title: str,
        tool_input: str = "",
        *,
        mcp_server_name: str = "",
        tool_name: str = "",
        mcp_identity_trusted: bool = False,
    ) -> None:
        self.request_id = request_id
        self.title = title
        self.tool_input = tool_input
        self.tool_purpose = ""
        self.mcp_server_name = mcp_server_name
        self.tool_name = tool_name
        self.mcp_identity_trusted = mcp_identity_trusted


def _linked_slots_for(session_key: str) -> list[Any]:
    """Every live dashboard slot whose turns run on *session_key*.

    Keyed by the slot's EFFECTIVE session key, the one derivation the dashboard's
    own trust resolver uses: a linked cron/workflow or channel-surfaced slot runs
    under its ``linked_session_key``, not under ``dashboard:{key}``, so matching on
    the raw slot key would miss exactly the slots this Slack mirror serves.

    Empty when there is no dashboard state, no slots, or no match — every caller
    treats that as "cannot act on this session".
    """
    slots = getattr(_dashboard_state, "_slots", None) if _dashboard_state is not None else None
    if not slots:
        return []
    return [slot for slot in list(slots.values()) if effective_session_key(slot) == session_key]


def _linked_trust_grantable(session_key: str, request_id: str | int) -> bool:
    """Whether the dashboard card behind a linked approval may grant durable Trust.

    ``chat_runner`` stamps ``trust_grantable`` onto a pending permission card only
    when the call is unredacted and its grant scope is fully derivable, precisely so
    an alternate approval surface cannot offer a durable grant merely because it
    received a pending card; the dashboard resolver refuses a grant whose card lacks
    the bit (``pattern_underivable``). This Slack mirror IS such a surface, so it
    re-derives the same server-side proof from the owning slot's card rather than
    treating the click as authority.

    Fail-closed: no dashboard state, no owning slot, no card, or any raise -> no
    Trust, leaving the prompt allow-once/reject exactly as before.
    """
    try:
        # Reuse the dashboard resolver's own card reader, so the two surfaces cannot
        # disagree about what a card says. Imported at call time: chat_handlers ->
        # chat_runner -> this module, so a module-level import would close a cycle
        # (same reason as ``_run_chat`` below).
        from kiro_crew.dashboard.chat_handlers import _get_pattern_from_pending

        for slot in _linked_slots_for(session_key):
            if _get_pattern_from_pending(slot, str(request_id), "trust_grantable") == "1":
                return True
    except Exception:
        logger.warning(
            "Could not derive linked trust proof (session=%s req=%s); withholding Trust",
            session_key,
            request_id,
            exc_info=True,
        )
    return False


def _grant_linked_trust(linked_entry: _LinkedApproval, sessions: SessionManager | None) -> bool:
    """Grant durable session Trust for a linked slot. True only on a REAL grant.

    All three halves, or none. A linked slot's own tool approvals are re-decided per
    event by ``chat_runner._slot_is_trusted``, which reads ``slot._trust``; the
    session ``approval_policy`` is the half a spawned subagent inherits, and
    ``chat_runner`` rewrites it from ``_persistable_session_policy(slot, ...)`` on
    every session create/resume — so a policy-only write would be erased at the next
    turn and a ``_trust``-only write would never reach subagents. The third is the
    shared ``messaging.session_trust`` mapping, which the channel ``TurnDriver``
    reads: a channel-born slot's own Slack thread is driven by
    ``slack/transport_dispatch``, not by the dashboard chat runner, so without it a
    Slack-typed follow-up re-prompts for every tool. Written under the slot's
    EFFECTIVE session key, the same key the dashboard resolver grants under.

    Fail-closed, and deliberately in the opposite order to the dashboard resolver
    (which writes ``_trust`` first and lets a raise become a 500): the fallible
    policy write goes FIRST — via the shared grant's ``strict`` mode, which undoes
    its own in-memory half and re-raises — so a failure leaves no slot silently
    trusted while the caller reports the click as denied. Returns False — no grant
    at all — when the card carries no durable-grant proof, when there is no session
    manager to hold the subagent half, when no live slot owns the session, or on any
    raise.
    """
    if not linked_entry.trust_grantable or sessions is None:
        return False
    try:
        slots = _linked_slots_for(linked_entry.session_key)
        if not slots:
            return False
        # Through the shared channel-neutral grant, which owns BOTH the mapping the
        # channel driver reads and the parent approval_policy a subagent reads --
        # the same seam every other trust path in this module goes through, rather
        # than poking `set_approval_policy` here. The mapping half is not optional:
        # a CHANNEL-BORN slot's turns run on the channel's own session key, and its
        # thread is deliberately absent from ``_slack_to_slot`` (see
        # ``state.get_or_create_slot``), so a Slack-typed follow-up is driven by
        # ``slack/transport_dispatch`` -- whose TurnDriver gates auto-approval on
        # ``is_session_trusted``, never on the session policy. Without it the user
        # is re-prompted for every tool on the very thread they granted Trust from.
        #
        # ``strict`` is what keeps this fail-closed: the policy write is the
        # fallible half, and the default grant swallows its failure, which would
        # report a partial grant to the clicker as "Trusted".
        add_trusted_session(linked_entry.session_key, sessions, strict=True)
        for slot in slots:
            slot._trust = True
            slot._trust_owner_set = False
            # A person chose this slot's mode: its creator's changes stop reaching it.
            slot._posture_inherited = False
    except Exception:
        logger.warning(
            "Failed to grant linked session trust (session=%s)",
            linked_entry.session_key,
            exc_info=True,
        )
        return False
    return True


def grant_own_trust(
    sessions: SessionManager | None,
    session_key: str,
    user_id: str,
    channel: str,
    thread_ts: str,
    pressed_on: Any = None,
) -> bool:
    """Grant a shared user's Trust press: their own turns on *session_key*, nothing else.

    The grant that person's ``!trust`` makes, through the same code
    (``thread_trust.grant_from_card``): it covers no other sender's turn and writes
    no approval policy, so the owner's turns, another shared user's and a spawned
    subagent still ask. ``!trust status`` shows it, ``!trust off`` removes it, and it
    ends when ``!trust``'s does. It is made only where ``!trust`` grants a shared
    user one.

    False, with nothing granted, everywhere else and on any raise; the caller then
    approves the one tool. Never awaits, so a caller that found its prompt live
    grants before anything else can answer it. A caller that awaits between the
    press and the grant passes *pressed_on*, the ``thread_trust.session_binding`` it
    read at the press: a session replaced since then gets no grant.
    """
    from kiro_crew.slack import thread_trust

    if not session_key:
        return False
    try:
        return thread_trust.grant_from_card(
            _dashboard_state, sessions, session_key, channel, thread_ts, user_id, pressed_on
        )
    except Exception:
        logger.warning("Failed to grant a shared user's own Trust", exc_info=True)
        return False


async def post_linked_approval(
    slack: SlackClientOps,
    channel: str,
    thread_ts: str | None,
    request_id: str | int,
    session_key: str,
    title: str,
    tool_input: str = "",
    *,
    mcp_server_name: str = "",
    tool_name: str = "",
    mcp_identity_trusted: bool = False,
    slot_key: str = "",
    future: asyncio.Future[str] | None = None,
    channel_trust: bool = False,
    thread_trust: bool = False,
    offer_trust: bool = True,
    requester: str = "",
    withdrawn: Callable[[], bool] | None = None,
) -> str | None:
    """Mirror a dashboard tool-approval prompt into a linked Slack thread.

    Posts Approve / Reject buttons threaded under ``thread_ts`` and registers a
    :class:`_LinkedApproval` keyed by ``channel:ts`` so a button click resolves
    the dashboard slot's approval future (see :func:`handle_interaction`).
    *slot_key* and *future* are the slot that asked and the future it parked on:
    the click settles that future and no other. *requester* is the shared user who
    may answer it besides the owner (``""``: the owner alone).
    ``thread_ts=None`` posts top-level: a Slack Code channel's own session
    replies in the channel itself, so its prompts go there too.

    ``channel_trust`` (a Slack Code channel's own session) adds a secondary
    "Trust this channel" button, answered by
    :mod:`kiro_crew.slack.code_channels.approval_picker` with that module's
    owner gates; this function grants nothing for it. With ``thread_trust`` too
    (a Conductor thread's conductor) the button reads "Trust this thread". With
    ``offer_trust`` False (Approve already covers the session) neither is drawn.

    A post Slack refuses with a 429 waits and is sent again (:func:`retry.post_card`),
    unless *future* is answered or *withdrawn* says not to ask in the thread any more.

    Returns the Slack message ts on success, or ``None`` if no card was posted.
    The caller (``_on_permission_prompt`` in chat_turn/permission_prompt.py) treats ``None``
    as "delivery failed" and surfaces it rather than silently parking on an unanswerable prompt.

    *mcp_server_name*, *tool_name* and *mcp_identity_trusted* are the permission event's
    own identity fields, passed as they are: the card names the server only when the
    flag proves the pair (:func:`trusted_mcp_identity`), as the native card does.

    Trust ("Trust session") is offered only when BOTH hold:

    * the mirror target is a DM (``channel`` starts with ``D``) — the native path's
      blast-radius rule, since trust escalates the whole session; and
    * the dashboard card carries the server's durable-grant proof
      (:func:`_linked_trust_grantable`).

    Without both, the prompt stays Approve / Reject, which is still enough to
    guarantee it is answerable from Slack.

    The verdict is recorded on the registry entry and re-consulted at click time
    (:func:`_grant_linked_trust`), so the grant rests on what this process derived
    when it rendered the prompt — never on the ``action_id`` the Slack payload
    carries, which a rendered button does not make authoritative.
    """
    # title / tool_input are LLM-generated (the tool-use request). Slack is an
    # external surface, so scrub them the same way every other outbound LLM
    # string is scrubbed before posting — the dashboard path already redacts
    # these via perm_meta, but this Slack mirror must do its own redaction.
    title, _ = redact_exfiltration_urls(title)
    title, _ = redact_credentials(title)
    tool_input, _ = redact_exfiltration_urls(tool_input)
    tool_input, _ = redact_credentials(tool_input)
    event = _LinkedApprovalEvent(
        request_id,
        title,
        tool_input,
        mcp_server_name=mcp_server_name,
        tool_name=tool_name,
        mcp_identity_trusted=mcp_identity_trusted,
    )
    # A Conductor thread's card (even in a DM) offers the thread's own Trust, which
    # reaches its workers, never the per-session one.
    trust_grantable = (
        not thread_trust
        and channel.startswith("D")
        and _linked_trust_grantable(session_key, request_id)
    )
    # _build_approval_blocks is typed for AcpEvent but only reads the
    # attributes the shim provides.
    blocks = _build_approval_blocks(
        event,  # type: ignore[arg-type]
        is_dm=trust_grantable,
        channel_trust=channel_trust and not trust_grantable,
        thread_trust=thread_trust,
        offer_trust=offer_trust,
    )
    from kiro_crew.slack.retry import post_card

    def _unwanted() -> bool:
        return (future is not None and future.done()) or (withdrawn is not None and withdrawn())

    try:
        approval_ts = await post_card(
            lambda: slack.post_blocks(channel, blocks, "Manual approval required", thread_ts),
            unwanted=_unwanted,
        )
    except Exception:
        logger.warning(
            "Failed to post linked approval prompt to Slack (session=%s req=%s)",
            session_key,
            request_id,
            exc_info=True,
        )
        return None
    if approval_ts is None:
        return None
    _linked_approvals[f"{channel}:{approval_ts}"] = _LinkedApproval(
        request_id, session_key, trust_grantable, slot_key, future, requester
    )
    return approval_ts


def resolve_linked_approval(channel: str, approval_ts: str) -> None:
    """Drop a linked-approval registry entry (after the dashboard resolved it)."""
    _linked_approvals.pop(f"{channel}:{approval_ts}", None)


def mcp_identity_text(server: str, tool: str) -> str:
    """The mrkdwn line naming the MCP server and tool a card asks about, or ``""``.

    The channel-neutral :func:`kiro_crew.messaging.renderer.mcp_identity_line` with
    Slack's styling: each name bold and mrkdwn-escaped after the shared scrub and
    bound, so a name cannot carry a ``<!channel>``. Every Slack approval card draws
    its identity line here, the transport card too.
    """
    return mcp_identity_line(server, tool, lambda name: f"*{escape_mrkdwn(name)}*")


def _build_approval_blocks(
    event: LLMEvent,
    is_dm: bool = True,
    source: str = "",
    *,
    channel_trust: bool = False,
    thread_trust: bool = False,
    offer_trust: bool = True,
    notice: str = "",
) -> list[dict]:
    """Build Block Kit blocks for tool approval prompt.

    Args:
        event: The permission-request event from the LLM provider.
        is_dm: True when posting to a DM (adds Trust button).
        source: Optional label for background agents (e.g. "subagent",
            "cron").  Prefixed to the header so users can tell main-agent
            approvals apart from background ones.
        channel_trust: A Slack Code channel's own session: adds a secondary
            "Trust this channel" button between Approve and Reject (Approve
            stays the one primary button).
        thread_trust: With *channel_trust*, a Conductor thread's conductor: the
            button reads "Trust this thread" and its dialog names the thread.
        offer_trust: False for a card whose Approve covers its kind for the session
            (``dashboard/session_approvals.py``): it has no Trust button.
        notice: The host's warning line above the buttons (a held irreversible
            cloud command's high-risk line, ``person_ask.soft_card_line``).

    Shows the full command text (from tool_input) in a code block so users
    can see exactly what will run before approving.  Falls back to the
    truncated title when tool_input is unavailable.  A call whose MCP identity
    is proven also names its server beside the title (:func:`mcp_identity_text`).

    In DMs: Approve / Trust / Reject
    In group channels: Approve / Reject only (Trust excluded
    to limit blast radius — it escalates permissions for the session), except a
    Slack Code channel's own session (``channel_trust``), whose channel IS the
    session: it adds the owner-only "Trust this channel".
    YOLO is owner-only via ``!yolo on`` command — no button.
    """
    # Slack Block Kit requires button `value` to be a string. ACP backends
    # (e.g. claude-agent-acp) issue integer JSON-RPC request ids, so coerce —
    # an int value makes Slack reject the whole post with `invalid_blocks`.
    # The interactive handler matches on channel:msg_ts and acts on the stored
    # `_PendingApproval.request_id`, so the button value itself is display-only.
    req_value = str(event.request_id)
    buttons: list[dict] = [
        {
            "type": "button",
            "text": {"type": "plain_text", "text": "Approve"},
            "style": "primary",
            "action_id": _ACTION_APPROVE,
            "value": req_value,
        },
    ]
    if is_dm and offer_trust:
        buttons.append(
            {
                "type": "button",
                "text": {"type": "plain_text", "text": "Trust session"},
                "action_id": _ACTION_TRUST,
                "value": req_value,
            },
        )
    elif channel_trust and offer_trust:
        from kiro_crew.slack.code_channels.approval_picker import (
            TRUST_CALL_ACTION_ID,
            TRUST_CALL_CONFIRM,
            TRUST_CALL_LABEL,
            TRUST_THREAD_CONFIRM,
            TRUST_THREAD_LABEL,
        )

        buttons.append(
            {
                "type": "button",
                "text": {
                    "type": "plain_text",
                    "text": TRUST_THREAD_LABEL if thread_trust else TRUST_CALL_LABEL,
                },
                "action_id": TRUST_CALL_ACTION_ID,
                "value": req_value,
                # It reaches the whole room and its running workers: ask first.
                "confirm": TRUST_THREAD_CONFIRM if thread_trust else TRUST_CALL_CONFIRM,
            },
        )
    buttons.append(
        {
            "type": "button",
            "text": {"type": "plain_text", "text": "Reject"},
            "style": "danger",
            "action_id": _ACTION_REJECT,
            "value": req_value,
        },
    )

    blocks: list[dict] = []

    tag = f"[{source}] " if source else ""
    title_safe, _ = redact_exfiltration_urls(event.title)
    title_safe, _ = redact_credentials(title_safe)
    from kiro_crew.slack.format import escape_mrkdwn

    def _esc(text: str) -> str:
        # Agent-authored text must not carry <!channel>/<@U…> entities into any
        # card, a DM's included, as approval_card.py's cards already escape.
        return escape_mrkdwn(text)

    footer = f":lock: {tag}*{_esc(title_safe)}*"
    if event.tool_purpose:
        purpose, _ = redact_exfiltration_urls(event.tool_purpose)
        purpose, _ = redact_credentials(purpose)
        footer += f" — {_esc(purpose)}"

    # When full tool_input is available, show a simple header and the
    # complete command in a code block below.
    # When tool_input is missing, fall back to the truncated title.
    if event.tool_input:
        blocks.append(
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": f"🔐 *{tag}Tool approval requested:*"},
            },
        )
        # Security: scan for exfiltration URLs and credentials before posting
        sanitized, _ = redact_exfiltration_urls(event.tool_input)
        sanitized, _ = redact_credentials(sanitized)
        # A code channel's card shows the command once: the readable command
        # line, then the other arguments as JSON only when there are any.
        command, extra = None, None
        if channel_trust:
            from kiro_crew.slack.format import command_and_rest

            command, extra = command_and_rest(sanitized)
        parts = [command, extra] if command is not None else [sanitized]
        from kiro_crew.slack.approval_card import input_hidden_block, input_is_hidden

        for part in parts:
            if part is None:
                continue
            if command is not None:
                # Decoding the JSON can turn escapes back into the plain text the
                # redactors ran on above, so each rebuilt part is redacted again.
                part, _ = redact_exfiltration_urls(part)
                part, _ = redact_credentials(part)
            if input_is_hidden(part):
                blocks.append(input_hidden_block())
                continue
            # The input can close the code fence itself, so its entities are
            # escaped too, not only the footer's.
            part = _esc(part)
            # A literal fence in the input would end the code block, and the
            # rest would render as formatted text styled like the card's own.
            from kiro_crew.slack.format import CODE_FENCE_STAND_IN

            part = part.replace("```", CODE_FENCE_STAND_IN)
            # Truncate with marker if exceeds Slack limit
            if len(part) > _SLACK_SECTION_TEXT_LIMIT:
                part = (
                    part[: _SLACK_SECTION_TEXT_LIMIT - len(_TRUNCATION_MARKER)] + _TRUNCATION_MARKER
                )
            blocks.append(
                {
                    "type": "section",
                    "text": {"type": "mrkdwn", "text": f"```{part}```"},
                },
            )
        if command is not None:
            from kiro_crew.slack.format import title_restates_command

            if title_restates_command(title_safe, command):
                # The command is on the card already: the lock line keeps only
                # the purpose, and goes when there is none. Any other title (an
                # UNVERIFIED warning above all) stays.
                footer = f":lock: {tag}{_esc(purpose)}" if event.tool_purpose else ""

    from kiro_crew.slack.approval_card import approval_notice_blocks

    blocks.extend(approval_notice_blocks(notice))
    blocks.append({"type": "actions", "elements": buttons})
    # A code channel's card drops an empty lock line; the identity line stays.
    footer_elements = [{"type": "mrkdwn", "text": footer}] if footer else []
    identity = mcp_identity_text(*trusted_mcp_identity(event))
    if identity:
        footer_elements.append({"type": "mrkdwn", "text": identity})
    if footer_elements:
        blocks.append({"type": "context", "elements": footer_elements})
    return blocks


def _resolve_linked_click(
    linked_entry: _LinkedApproval,
    key: str,
    action_id: str,
    user_id: str,
    sessions: SessionManager | None,
) -> str:
    """Resolve a click on a linked dashboard slot's prompt; return the action it took.

    The dashboard's ``_on_permission_prompt`` (chat_turn/permission_prompt.py) owns the ACP
    answer (it is parked on the slot's approval future), so this resolves ONLY that future, through
    ``state.resolve_slot_approval`` on the entry's own slot, and never calls ``approve_tool`` /
    ``reject_tool``: that would answer the JSON-RPC request twice. Anything that isn't an explicit
    reject approves THIS call; a Trust click additionally widens the session, and only
    a widening that actually took counts as an approval.
    """
    approved = action_id != _ACTION_REJECT
    trusted = False
    if action_id == _ACTION_TRUST and not trust_permitted():
        # A ``permission_mode`` deny of ``trust``: the press approves this one tool,
        # as every other Trust button does, and grants nothing.
        sel().log_api_access(
            caller=user_id,
            operation="slack.interactive.trust_linked",
            outcome="denied",
            source="slack",
            resources=linked_entry.session_key,
            error="trust_disabled_by_policy",
        )
    elif action_id == _ACTION_TRUST:
        trusted = _grant_linked_trust(linked_entry, sessions)
        # A Trust click that could not grant must NOT be quietly downgraded to
        # a one-shot approve and labelled "Trusted": that reports a security
        # state the session does not have. Deny instead, so the user sees the
        # escalation fail and retries.
        approved = trusted
        if trusted:
            logger.info("Trust mode ON (linked) for session %s", linked_entry.session_key)
        else:
            logger.warning("Refusing linked trust click for session %s", linked_entry.session_key)
            from kiro_crew.dashboard.session_approvals import note_failed_yes

            note_failed_yes(linked_entry.future)
        sel().log_api_access(
            caller=user_id,
            operation="slack.interactive.trust_linked",
            outcome="allowed" if trusted else "denied",
            source="slack",
            resources=linked_entry.session_key,
            error="" if trusted else "trust_grant_unavailable",
        )
    if action_id == _ACTION_APPROVE:
        # The prompt says what a yes covers for the session; a Trust press is no such yes.
        from kiro_crew.dashboard.session_approvals import note_session_yes

        note_session_yes(linked_entry.future)
    resolved = False
    slot = (getattr(_dashboard_state, "_slots", None) or {}).get(linked_entry.slot_key)
    if _dashboard_state is not None and slot is not None:
        try:
            resolved = bool(
                _dashboard_state.resolve_slot_approval(  # type: ignore[attr-defined]
                    slot,
                    str(linked_entry.request_id),
                    approved,
                    expected_future=linked_entry.future,
                )
            )
        except Exception:
            logger.warning(
                "Failed to resolve linked approval (req=%s)",
                linked_entry.request_id,
                exc_info=True,
            )
    _linked_approvals.pop(key, None)
    sel().log_api_access(
        caller=user_id,
        operation="slack.interactive.approval_linked",
        outcome="allowed" if approved else "denied",
        source="slack",
        resources=linked_entry.session_key,
        error="" if resolved else "future_not_found",
    )
    if approved:
        Stats().inc_tool_approval()
    else:
        Stats().inc_tool_denial()
    if trusted:
        return _ACTION_TRUST
    return _ACTION_APPROVE if approved else _ACTION_REJECT


async def _grant_late_trust(
    channel: str,
    thread_ts: str,
    user_id: str,
    slack: SlackClientOps | None,
    sessions: SessionManager | None,
) -> str | None:
    """Grant Trust for a thread whose approval was already resolved, or refuse.

    Replicates handle_message's session-key derivation (the thread, then a linked
    dashboard session's override), and grants only to an allowed user who owns the
    thread: a shared user's Trust needs the live prompt their turn posted, so their
    late click is refused before this. Returns ``_ACTION_TRUST`` on a grant and ``None`` on every refusal, each
    audited.
    """
    if not is_allowed_user(user_id):
        logger.warning("Rejecting late trust click from non-owner %s", user_id)
        sel().log_api_access(
            caller=user_id,
            operation="slack.interactive.trust_late",
            outcome="denied",
            source="slack",
            error="unauthorized user",
        )
        return None
    # Verify clicking user owns this thread (prevents privilege escalation)
    if not slack:
        logger.warning(
            "Rejecting late trust click: cannot verify thread ownership (no slack client)"
        )
        sel().log_api_access(
            caller=user_id,
            operation="slack.interactive.trust_late",
            outcome="denied",
            source="slack",
            error="no_slack_client",
        )
        return None
    try:
        msgs = await slack.fetch_thread_replies(channel, thread_ts, limit=1)
        thread_owner = msgs[0].get("user", "") if msgs else ""
    except Exception:
        logger.warning("Failed to verify thread ownership for %s", thread_ts, exc_info=True)
        sel().log_api_access(
            caller=user_id,
            operation="slack.interactive.trust_late",
            outcome="denied",
            source="slack",
            error="thread_ownership_check_failed",
        )
        return None
    if not thread_owner or thread_owner != user_id:
        logger.warning("Rejecting late trust click: user %s is not thread owner", user_id)
        sel().log_api_access(
            caller=user_id,
            operation="slack.interactive.trust_late",
            outcome="denied",
            source="slack",
            error="not_thread_owner",
        )
        return None
    # Imported at call time on purpose: tests patch
    # ``kiro_crew.session.SessionMap`` to drive the fail-closed path, and
    # only a call-time rebind observes that patch.
    from kiro_crew.session import SessionMap

    session_key = thread_ts
    try:
        session_map = SessionMap()
        if session_map.bindings_unknown():
            # A failed load leaves an empty map: no link found would not mean unlinked.
            raise OSError("the session map could not be read or parsed")
        linked = session_map.get_session_for_thread(thread_ts)
        if linked:
            session_key = linked
    except Exception:
        logger.warning(
            "SessionMap lookup failed for thread %s; refusing to grant trust",
            thread_ts,
            exc_info=True,
        )
        sel().log_api_access(
            caller=user_id,
            operation="slack.interactive.trust_late",
            outcome="denied",
            source="slack",
            error="session_map_lookup_failed",
        )
        return None
    # Through the shared grant, which owns BOTH halves: the in-memory
    # mapping the driver reads and the parent approval_policy a subagent
    # reads (see subagent.py). Poking the container directly would let a
    # revoke clear one half and leave the other, so the two are not
    # separable at a call site.
    if not trust_permitted():
        # A ``permission_mode`` deny of ``trust``: the late press grants nothing.
        sel().log_api_access(
            caller=user_id,
            operation="slack.interactive.trust_late",
            outcome="denied",
            source="slack",
            resources=session_key,
            error="trust_disabled_by_policy",
        )
        return None
    add_trusted_session(session_key, sessions)
    logger.info("Trust mode ON (late click) for session %s", session_key)
    sel().log_api_access(
        caller=user_id,
        operation="slack.interactive.trust_late",
        outcome="allowed",
        source="slack",
        resources=session_key,
    )
    return _ACTION_TRUST
