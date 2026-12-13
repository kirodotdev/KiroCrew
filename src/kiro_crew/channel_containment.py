"""The tool names a multi-agent channel's agent may never call.

:mod:`kiro_crew.channel` matches them against a rendered permission request
(``_blocked_tool_named``) and the MCP dispatch guard reads the same list;
:mod:`kiro_crew.channel` re-exports both. The dispatch verbs are owned by
:mod:`kiro_crew.channel_dispatch_verbs`. Data only.
"""

from __future__ import annotations

# The dispatch verbs have one owner, ``channel_dispatch_verbs``, a leaf the core
# server's containment gate reads without loading the channel runtime.
from kiro_crew.channel_dispatch_verbs import CHANNEL_AGENT_BLOCKED_DISPATCH_TOOLS

# Direct-to-user messaging tools a channel agent may never invoke — channel
# agents communicate exclusively through channel posts.  send_notification
# reaches the user like send_message does (notification feed publish, badge,
# and sound), so both sit
# behind the same containment boundary.  All THREE session-control tools sit
# behind it, in both directions: stopping one of the user's dashboard sessions
# reaches the user through that session's transcript, and READING one pulls a
# private dashboard conversation into a channel other humans can see.  The read
# tool mutates nothing, but containment here is about what crosses the boundary,
# not about who writes — so the exfiltration direction is blocked alongside the
# control one.  CREATE is blocked for a different reason than the other two: it
# writes nothing into an existing conversation, but a session it opened would be
# one the channel agent then owns and may act on, which is exactly the
# containment this list exists to hold.  SEND is the sharpest of the four: stop
# only cancels and read only exfiltrates, but send delivers text that the target
# session RUNS as a turn — so external channel content would execute inside a
# private dashboard conversation.
# The dispatch verbs above are appended rather than respelled here, so the
# interactive guard and the MCP-dispatch guard read ONE list.
# Matched against the rendered
# permission-request text/title via _blocked_tool_named() (boundary-aware,
# not naive substring — "Editing send_notification.py" must NOT match).
CHANNEL_AGENT_BLOCKED_TOOLS: tuple[str, ...] = (
    "send_message",
    "send_notification",
    "dismiss_notification",
    "session_stop",
    # Ending another session's wait moves that turn forward on a schedule the
    # channel's thread text would then be choosing; same containment reason.
    "session_end_wait",
    # Re-running a turn spends the target's model and tools on work a channel
    # message did not ask for; same containment reason as stop.
    "session_retry",
    # Continuing a thread spends the target's model and tools the same way.
    "session_continue",
    # Changing a session's model decides what the user's next turn there runs
    # on and spends; same containment reason as stop.
    "session_set_model",
    # Recoloring a session acts on a session the channel agent would name from
    # thread text other people wrote; same containment reason as stop.
    "session_set_color",
    "session_set_note",  # writes into another session's next turn; same reason as stop
    # Reload relaunches another session's agent process; same reason as stop.
    "session_reload",
    # Renaming relabels a session in the person's sidebar, named from thread text
    # other people wrote; same containment reason as the tree verbs below.
    "session_rename",
    # Retitling spends a model call and relabels a session in the person's
    # sidebar; same containment reason as stop.
    "session_generate_title",
    "session_send",
    "session_read_message",
    # A digest of the same transcript `session_read_message` returns, so it is
    # blocked for the same exfiltration reason.
    "session_summary",
    # Reads another tracked channel's messages, which a channel agent would relay
    # into a thread other people read; same exfiltration reason.
    "read_slack_history",
    # Reads and reorders a worker's queued instructions; same exfiltration reason.
    "session_queue",
    # Stops a running turn and chooses what the target runs next, so it carries
    # `session_stop`'s containment reason and `session_send`'s together.
    "session_run_queued",
    # The fan-out verb, blocked for the reason `session_send` is and then some: one
    # call with `all: true` reaches every session the caller created, so a channel agent acting on
    # words from a thread other people are in would relay them into the user's
    # whole worker fleet at once.
    "session_broadcast",
    # The roster verb. It returns other sessions' keys and TITLES, so a channel
    # agent calling it puts the names of the user's private work in front of
    # whoever is in that thread -- the same exfiltration `session_read_message` is
    # blocked for, one step shallower.
    "session_status",
    # The remote-crew roster (crew names, their agents) and the worker lookup
    # (MCP server names): the same exfiltration reason as session_status.
    "crew_list",
    "worker_capabilities",
    "session_create",
    # Creates, opens, binds and seeds a worker in one call: session_create's and
    # session_send's containment reasons together.
    "work_dispatch",
    # Adds MCP servers to a running worker and writes a decide on its item:
    # work_dispatch's containment reason.
    "work_grant_mcp",
    "session_fork",
    "session_close",
    # The tree verbs, blocked on the containment reason the rest share: a channel
    # agent acts on words from a thread other people are in, and these two rearrange
    # what the person sees in their sidebar -- an adoption takes a session and its
    # whole subtree under another one.
    "session_adopt",
    "session_release",
    # Moves who may drive a session, decided from thread text other people wrote.
    "session_handoff",
    # Pinning belongs with the tree verbs: it moves another session to or from
    # the top of the person's sidebar, and a channel agent names that session
    # from thread text other people wrote. This entry covers the permission
    # prompt; the chat_session_pin handler in mcp_dashboard_tag_runs.py refuses
    # a ``channel:`` caller at dispatch, which is what holds for auto-approval.
    "chat_session_pin",
    # The board-column writes, on the same reason as pinning: they rearrange
    # the person's own sidebar board. The handlers in mcp_dashboard_tag_runs.py
    # also refuse a ``channel:`` caller at dispatch, for auto-approved calls.
    # ``chat_tag_column_list`` stays available: the layout names no session.
    "chat_tag_column_create",
    "chat_tag_column_move",
    # Moving a card between board columns retags another session, which a
    # channel agent would name from thread text; the handler also refuses a
    # ``channel:`` caller at dispatch.
    "session_move_to_column",
    # Reordering pins is the same containment case: it rewrites the person's
    # sidebar order, and its handler refuses a ``channel:`` caller at dispatch.
    "chat_session_pin_move",
    "session_revive",
    # Renaming a folder changes the person's sidebar the same way, and a channel
    # caller reaches the endpoint with the person's folder authority. The
    # chat_folder_update handler refuses a ``channel:`` caller at dispatch.
    "chat_folder_update",
    # Lists archived session titles and keys: a channel thread other people
    # read is not where the person's closed-session history belongs.
    "session_history_list",
    # The kirocrew-work tools: a channel agent has no dispatch relationship, so it
    # is neither a conductor nor a bound worker. A brief would pull a private bar
    # into a channel others see; a report or record writes a conductor's record.
    # The check conducts, and the evaluator's file kind probes paths.
    "work_brief",
    "work_report",
    "work_ledger_read",
    "work_ledger_record",
    "work_ask_record",
    "work_ledger_rebuild",
    "accept_eval",
) + CHANNEL_AGENT_BLOCKED_DISPATCH_TOOLS
