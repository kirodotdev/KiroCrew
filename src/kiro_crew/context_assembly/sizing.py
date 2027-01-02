"""How a turn sizes its request: the rule it carries, and the decision model's first read.

Part of ``turn_message.build_message``. :func:`size_rule` picks the paragraph that tells
the agent to size the request, and gives none to a turn that can hand no part of its work
out. With a decision model on, ``work.size`` is asked whether the request has parts that
can run at the same time, and a clear answer becomes one line right above the request
(:func:`size_line`). An unsure answer, a refusal and a turn that has no request in it add
nothing: the agent then sizes the request by the rule alone, as it does with no decision
model at all.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from kiro_crew.context_assembly import session_tools as _session_tools
from kiro_crew.context_assembly import turn as _turn
from kiro_crew.context_assembly import turn_message_skills as _turn_message_skills

logger = logging.getLogger("kiro_crew.context")

#: How a session sizes a request before it starts, and what the size decides: how many
#: sub-agents or workers it opens at once. It stands right above the request for the reason
#: ``turn.SLOW_WORK_GUIDANCE`` does, and before that one, because the split comes first. The
#: words name no kind of session: a chat, a worker and a job hand parts to sub-agents, a
#: conductor and a Bot to workers, and each has only the tools of its own kind.
_SIZE_FIRST = (
    "\n\n(Size first: before you start a request, judge its size in your own tool calls, not a "
    "person's hours. If its words do not show it, look at the files, issue or failing run. "
    "Count the parts that can run at the same time: none needs another's result or writes the "
    "same file, and each is long: about ten tool calls, or hundreds of lines to write. Join "
    "shorter ones. Fewer than two: do not split. Two or more: start them all together, one "
    "sub-agent or worker per part, told all it needs, as many as the host has room for"
)

#: The rule as a turn that goes on while its helpers run carries it. Such a session does one
#: part itself: it would only wait for them, and its own part needs no start and no check.
#: It asks for no word on the split: the base prompt has a chat report what it started, and
#: a Bot keeps how it splits its work to itself.
SIZE_FIRST_GUIDANCE = _SIZE_FIRST + "; with sub-agents, do one part yourself meanwhile.)"

#: The rule as a turn carries it whose reply is its whole result: a run no person reads, and
#: a chat that runs one API turn. It waits for its helpers in the same turn: the reply of a
#: job that ended its turn to wait would be posted as the result, and one more for every
#: helper that finished. It says what the tool does and not its name: a chat on the
#: ``kas_subagents`` preview has the engine's own tool in place of ``spawn_sub_agents``.
SIZE_FIRST_UNATTENDED = (
    _SIZE_FIRST + ", with the sub-agent tool that waits for the results, so this turn has them.)"
)

#: The sub-agent tool whose call ends with the results, and every tool that hands a part out.
_WAITING_TOOLS = (("kirocrew-core", "spawn_sub_agents"),)
_HAND_OUT_TOOLS = (
    *_WAITING_TOOLS,
    ("kirocrew-core", "spawn_run"),
    ("kirocrew-dashboard", "work_dispatch"),
)

#: Both lines leave the last word to the work itself, which the model has not seen.
SPLIT_LINE = (
    "[Size estimate from the decision model: parts of this request can run at the same time. "
    "Look at the work to count them and to see how long each is, then start the long ones all "
    "together. If the work shows only one, or only short ones, go by the work.]\n"
)
WHOLE_LINE = (
    "[Size estimate from the decision model: this request is one piece of work. Do not split "
    "it, unless the work itself shows long parts that can run at the same time.]\n"
)

#: The lines the gateway writes above a message's own words: who sent it (``session_send``),
#: or that nobody is at the dashboard (``kirocrew chat --headless``). Both writers defang a
#: look-alike in the text they are given, so one of these at the start is theirs.
_GATEWAY_LINES_RE = re.compile(r"(?:\[(?:sent by session|headless run) [^\]\n]*\]\n\n)+")

#: How a webhook turn starts that carries its hook's saved context, which the gateway puts
#: in front of the payload (``hooks_webhook_intake._with_restored_context``).
_RESTORED_CONTEXT = "=== Restored Context (from prior session) ===\n"


def _own_words(text: str) -> str:
    """*text* without the gateway's lines above it.

    They say nothing about the work, and a small model takes them for part of it: with the
    sender's line in front, Laya called 3 of 24 several-part requests what they are, and 10
    of the same 24 without it.
    """
    lines = _GATEWAY_LINES_RE.match(text)
    return text[lines.end() :] if lines else text


def _agent_hands_out(
    agent: str | None,
    session_key: str,
    *,
    waits: bool,
    provider_type: str | None,
    project: str | None,
) -> bool:
    """Whether *agent* has a tool that hands a part of its work out in this session.

    Where the turn *waits* for the results, only the tool that brings them back in the same
    call counts. A conductor has none: it gives its work to sessions, which report later. A
    Bot's conductor has the session tools in the Bot's own thread alone. Kiro Crew's other
    default agents carry both sub-agent tools, and any other agent is read from its spec.
    """
    from kiro_crew.agent_files import TOOL_LESS_AGENT_NAMES, is_kirocrew_default_agent
    from kiro_crew.crew_mode import conductor_agents
    from kiro_crew.mate_worker import MATE_CONDUCTOR_AGENT
    from kiro_crew.members import is_member_session_key

    if agent in TOOL_LESS_AGENT_NAMES:
        return False
    if agent == MATE_CONDUCTOR_AGENT:
        return not waits and is_member_session_key(session_key)
    if not agent or is_kirocrew_default_agent(agent):
        return True
    if agent in conductor_agents():
        return not waits
    tools = _WAITING_TOOLS if waits else _HAND_OUT_TOOLS
    return _session_tools.session_mounts_tool(session_key, agent, provider_type, project, tools)


def size_rule(
    self: Any,
    *,
    interactive: bool,
    session_key: str | None,
    agent: str | None,
    can_split: bool,
    provider_type: str | None,
    project: str | None,
    execution: Any,
) -> str:
    """The size paragraph this turn carries, or ``""`` when it can hand no part out.

    *self* is the ``ContextBuilder``, *can_split* what the caller knows, and the other values
    are ``build_message``'s own. Beside *can_split*, a turn can hand nothing out when its
    agent has no tool for it (:func:`_agent_hands_out`) and when the gateway refuses what it
    starts (``start_rungs.starts_refused``): it runs on the owner's remote credential, or a
    Dashboard card wrote it.

    Where the reply is the whole result, which is a run no person reads and a chat that runs
    one API turn, the results of the parts have to be in it, so that turn's paragraph tells it
    to wait. It carries none while a sub-agent it asks for would need a person's yes
    (``start_rungs.starts_unasked``): nobody is there, and the whole turn would wait for it.
    """
    from kiro_crew.remote_turn import is_one_turn
    from kiro_crew.subagent_manager.admission.start_rungs import starts_refused, starts_unasked

    key = session_key or ""
    if not can_split or starts_refused(key):
        return ""
    waits = not interactive or is_one_turn(key)
    try:
        if not _agent_hands_out(
            agent, key, waits=waits, provider_type=provider_type, project=project
        ):
            return ""
        if not waits:
            return SIZE_FIRST_GUIDANCE
        return (
            SIZE_FIRST_UNATTENDED
            if starts_unasked(getattr(self, "dashboard_state", None), key, execution)
            else ""
        )
    except Exception:  # noqa: BLE001 - a paragraph is never worth a failed turn
        logger.debug("no size paragraph: what this turn can start is unreadable", exc_info=True)
        return ""


def request_words(text: str, asked: str | None, user_text_range: tuple[int, int]) -> str:
    """The words of *text* somebody wrote as this turn's request.

    *asked* is the caller's own answer (``build_message``'s ``skill_trigger_text``), ``""``
    for a turn made of Kiro Crew's own words, such as a finished sub-agent's report. With
    none, it is the person's part of *text*: a turn they stopped, which a channel puts in
    front of their next message, is not in it. A webhook that goes on with saved work asks
    for nothing new: its payload is news on that work, such as a finished deploy.
    """
    words = _turn.recall_query(text, user_text_range) if asked is None else asked
    return "" if words.startswith(_RESTORED_CONTEXT) else _own_words(words)


def person_waits(
    self: Any, session_key: str | None, *, interactive: bool, person_sent: bool, bot_sent: bool
) -> bool:
    """Whether a person may wait for this turn's answer: yes, unless something says nobody does.

    Nobody waits for a turn that is not *interactive*, for the answer to a trusted bot's
    post, for a turn whose trigger names a machine (``usage_attrs.MACHINE_TRIGGERS``), or for
    a turn another session sent, such as a worker's first message. *person_sent* is what the
    builder's caller knows: a send from the dashboard, a person's Slack message. A turn whose
    start nothing names counts as a person's, because some of theirs look like that: a queued
    card they run after a restart, a message through a channel server. So does one Kiro Crew
    itself started: a button whose words it writes. Whether the session is open in a dashboard
    tab says nothing about it: a channel's conversation is, by default.
    """
    from kiro_crew.metrics.usage_attrs import MACHINE_TRIGGERS, current_trigger

    if not interactive or bot_sent:
        return False
    return person_sent or not (
        current_trigger() in MACHINE_TRIGGERS or _another_session_sent(self, session_key)
    )


def _another_session_sent(self: Any, session_key: str | None) -> bool:
    """Whether the words the chat on *session_key* answers now are other sessions' alone."""
    from kiro_crew.memory_origin_gate import TURN_AGENT, classify_turn
    from kiro_crew.shared_crew.memory_changes import slot_for_session

    slot = slot_for_session(getattr(self, "dashboard_state", None), session_key or "")
    turn = getattr(slot, "_running_turn", None)
    # A message names its sender, and its turn can still be a person's: Regenerate answers
    # it again for them. Such a turn is not marked as automation.
    if turn is None or turn._turn_is_automation is not True:
        return False
    # A turn from the queue is judged entry by entry, as ``opener_is_outside`` judges it: the
    # one row of a second attempt, or of several messages run together, names no sender.
    sent: list[Any] = [{**entry, "role": "user"} for entry in turn._queued_entries]
    return all(
        classify_turn(message) == TURN_AGENT
        for message in sent or [getattr(slot, "_turn_row", None)]
    )


def size_line(
    self: Any,
    *,
    request: str,
    session_key: str | None,
    exclude_last_n: int,
    waited_for: bool,
) -> str:
    """The line for this turn, or ``""``.

    *self* is the ``ContextBuilder``, *request* what :func:`request_words` found,
    *waited_for* what :func:`person_waits` said; the other values are those of
    ``build_message``, which calls this only on a turn that carries a size paragraph
    (:func:`size_rule`). Not asked with no request. The bounded wait is paid on this thread,
    which is an executor worker (``run_in_embed_pool``).
    """
    from kiro_crew.decisions.points import work_size

    if not request:
        return ""

    size = work_size.estimate(
        request,
        session_key=session_key,
        loop=self._decisions_loop,
        person_waits=waited_for,
        history_source=_turn_message_skills.prior_turns_reader(self, session_key, exclude_last_n),
    )
    return {work_size.SPLIT: SPLIT_LINE, work_size.WHOLE: WHOLE_LINE}.get(size or "", "")
