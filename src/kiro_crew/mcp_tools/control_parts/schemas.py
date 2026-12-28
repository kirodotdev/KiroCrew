"""The control tools' advertisement half: each tool's name, description and input schema.

:func:`schemas` builds the descriptors ``tools/list`` answers from for the control domain.
The two config reads that shape a description -- the structured-arming preference and the
monitor runtime ceiling -- live beside it, and the steering sentences they choose between
are the constants below. The handlers that run these tools are the other half:
``kiro_crew.mcp_tools.control.HANDLERS`` maps each name advertised here to one of them.

This module is an owner of :mod:`kiro_crew.mcp_tools.control`, which serves every name
here and stays the import path and the patch seam: a patch through it reaches this module
too (:mod:`kiro_crew._facade_mirror`). It never imports the facade.
"""

from __future__ import annotations

import logging
from typing import Any

from kiro_crew.autonudge_judge_phrases import ending_phrase, screen_phrase
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.mcp_tools._limits import _MONITOR_DEFAULT_MAX_CYCLES
from kiro_crew.monitoring.limits import DEFAULT_RUNTIME_CEILING_SECS, runtime_ceiling_secs
from kiro_crew.monitoring.models import (
    MAX_MONITOR_AGENT_TURNS,
    MAX_MONITOR_ALSO_WAKE_ON,
    MAX_MONITOR_CADENCE_SECS,
    MAX_MONITOR_PROVIDER_ERRORS,
    MAX_MONITOR_TOKENS,
    MAX_MONITOR_WAKE_INSTRUCTIONS_CHARS,
    MIN_MONITOR_CADENCE_SECS,
)
from kiro_crew.monitoring.registry import (
    publicly_armable_kinds,
    publicly_armable_objectives,
)
from kiro_crew.session_directive import MAX_DIRECTIVE_CHARS
from kiro_crew.validation_parts.input_bounds import MAX_MEDIUM_STRING

#: The facade's logger: records from this owner keep the module name they always carried,
#: so log filters and captures keyed on it still match.
logger = logging.getLogger("kiro_crew.mcp_tools.control")

#: The one value ``watch`` accepts on ``monitor_start`` / ``monitor_update``, spelled as a
#: LITERAL for the same reason ``kiro_crew.probes`` and ``kiro_crew.validation`` each spell
#: it as one: this module builds the model-facing descriptors and must not import the
#: observation layer to advertise a string. It has to stay equal to
#: ``validation._WATCH_WORK_LEDGER`` (the schema's own allowed set) and to
#: ``probes.WORK_LEDGER`` (the kind the service resolves), which
#: ``test_the_watch_field_is_spelled_the_same_at_every_layer`` pins.
_WATCH_WORK_LEDGER = "work-ledger"

#: The message size ``monitor_start`` and ``monitor_update`` advertise. Their request
#: travels back inside their own tool result, which ``session_directive.encode`` caps at
#: ``MAX_DIRECTIVE_CHARS`` encoded characters together with the confirmation text and the
#: other arguments, so the field's own entry bound is far more than fits. Sized below the
#: smallest measured fit for instruction text: a gated monitor_start carrying a banner of
#: the longest allowed length (``MAX_BANNER_CHARS``).
#: ``test_directive_tool_size_limits.py`` fails if a message this long stops fitting.
_MONITOR_MESSAGE_BUDGET_CHARS = 1500

#: The card size ``suggest_followup`` advertises, counted as ``session_directive.encode``
#: escapes it; ``test_suggest_followup_card_budget.py`` pins it within ``MAX_DIRECTIVE_CHARS``.
_FOLLOWUP_CARD_BUDGET_CHARS = 2000

#: The sentences in the two monitoring descriptors that decide WHICH SIDE has to
#: justify itself before a supported pull request is armed.
#: ``monitoring.prefer_structured_arming`` picks one; nothing else in either
#: description moves, and neither tool is refused.
#:
#: The two positions are NOT two different routes. Both send evidence the typed
#: provider cannot observe -- comments, advisory review findings -- to the prompt
#: loop. What moves is the burden: off, the structured path is admissible only
#: once the caller has satisfied itself the objective is fully typed-decidable,
#: which is a judgement that leans to the loop whenever the caller is unsure; on,
#: a supported pull request is enough and the loop is the exception that needs its
#: own reason. Describing this as a swap of two defaults would be false, and the
#: help text does not.
#:
#: Both positions are spelled out in full rather than built from a shared stem.
#: The off text has to make a positive claim of its own, because a test can tell
#: "the flag was read and resolved off" from "the flag was never read" only when
#: the two positions say different things -- an off position that merely OMITS
#: the structured wording is indistinguishable from a read that never happened.
_ARMING_STEER_STRUCTURED_ON_CONDITION = (
    "Use monitor_watch for supported pull-request review readiness only when "
    "the objective is fully determined by typed provider facts. Use the prompt "
    "loop when comments or advisory review evidence must be interpreted. "
)
_ARMING_STEER_STRUCTURED_BY_DEFAULT = (
    "On a supported pull request this installation arms monitor_watch by "
    "default, and this prompt loop is the exception: take it when comments or "
    "advisory review evidence must be interpreted, which the typed provider "
    "cannot observe. "
)
#: Appended to ``monitor_watch``'s own description in the on position, so the
#: preference is stated on the tool it points AT and not only on the one it
#: points away from.
_WATCH_STEER_STRUCTURED_DEFAULT = (
    " This installation arms this path by default for a supported pull request."
)


def _prefers_structured_arming() -> bool:
    """Whether this installation arms the structured monitor by default.

    Read fresh on every descriptor build. That is what keeps a Settings change
    from needing a gateway restart: ``mcp_tools.build_tool_list`` rebuilds the
    descriptors per call and deliberately does not cache them. It does NOT
    reach a session that is already open, because kiro-cli caches a session's
    tool list for that session's life.

    Fails to the OFF position on any error: off is the shipped behaviour, and a
    config a gateway cannot parse must not silently re-point every arming
    decision it is about to advise on. The catch stays broad because this runs
    inside the tool-list build, where an escaping exception would withdraw EVERY
    tool rather than one sentence -- so the failure is logged instead of
    narrowed, which is what keeps a defect here discoverable rather than
    concealed.
    """
    try:
        return bool(KiroCrewConfig.load().monitoring.prefer_structured_arming)
    except Exception:
        logger.debug("monitoring.prefer_structured_arming unreadable; using off", exc_info=True)
        return False


def smart_notification_on() -> bool:
    """Whether Smart notification is on, read per descriptor build like the setting above
    and off on any error. Read here and not through ``notifications.inbox``: every chat's
    server would then keep the notification modules loaded for one setting."""
    try:
        return KiroCrewConfig.load().dashboard.smart_notification is True
    except Exception:
        logger.debug("dashboard.smart_notification unreadable; using off", exc_info=True)
        return False


def _ending_clause() -> str:
    """The one thing that ENDS a watch, capitalised to open a sentence."""
    return ending_phrase()


def _also_wake_on_property(lead: str) -> dict[str, Any]:
    """The ``also_wake_on`` property both structured-watch tools advertise."""
    return {
        "type": "array",
        "items": {"type": "string"},
        "maxItems": MAX_MONITOR_ALSO_WAKE_ON,
        "description": (
            lead + "Each wakes this session once when it merges, is closed, or is "
            "retired after max_provider_errors failed reads; it never ends the watch. "
            "Extras share this watch's budgets: for a slow one raise max_runtime_secs "
            "(counted from arming) and, for a long wait, max_provider_errors in the same "
            "call (a higher limit also slows retiring a mistyped one)."
        ),
    }


#: The ``ask_question`` text and fields that ask for a card the person can decide
#: from alone, away from the chat. Advertised only while Smart notification is on
#: (``schemas``); the handler accepts the fields either way (``validate_ask_brief``).
_ASK_BRIEF_SENTENCE = (
    "The person may read the card later in the notification center, "
    "away from this chat and with no context, and must be able to "
    "decide from the card alone: say what led here (background), why "
    "only they can decide (why_you), what each option leads to later "
    "(each option's consequence), and which option you recommend and "
    "why (recommended, recommended_reason). Leave out any you cannot "
    "say truthfully. "
)
_ASK_BRIEF_PROPERTIES: dict[str, Any] = {
    "background": {
        "type": "string",
        "description": (
            "Optional: what you were doing and what led to the "
            "question, for a reader with no context (max 1500 chars)"
        ),
    },
    "why_you": {
        "type": "string",
        "description": "Optional: why only the person can decide this (max 500 chars)",
    },
}
_ASK_BRIEF_QUESTION_PROPERTIES: dict[str, Any] = {
    "recommended": {
        "type": "string",
        "description": (
            "Optional: the exact label of the option you "
            "recommend; one that names no option is dropped"
        ),
    },
    "recommended_reason": {
        "type": "string",
        "description": "Optional: why you recommend it (max 500 chars)",
    },
}
_ASK_BRIEF_OPTION_PROPERTIES: dict[str, Any] = {
    "consequence": {
        "type": "string",
        "description": (
            "Optional: what choosing it leads to, including what it "
            "commits the person to later (max 500)"
        ),
    },
}


def schemas(*, names_only: bool = False) -> list[dict[str, Any]]:
    """Descriptors for the control tools.

    ``names_only`` is set by the in-process discovery read (via
    ``mcp_tools.build_tool_names``), which keeps only tool NAMES and discards
    every description. Under it the two reads that exist solely to shape a
    description -- the structured-arming preference and the monitor runtime
    ceiling, both config reads -- are skipped, so a names-only caller performs no
    on-loop disk work for text it throws away. The returned names and their order
    are unchanged. This is why neither read needs a ``get_running_loop`` guard of
    its own: the names path never reaches them, and the full-descriptor path (the
    stdio server serving a model) always wants the live values.
    """
    prefer_structured = False if names_only else _prefers_structured_arming()
    # The question card's brief is asked for only while Smart notification is on
    # (``notifications.inbox``), so with it off the tool reads as it always did.
    smart_brief = False if names_only else smart_notification_on()
    # A failed descriptive read must not withdraw every control tool, and the
    # actual invocation still validates the current policy at the mutation
    # boundary -- so a default here is safe. The names-only path skips the read
    # outright (its result would be discarded).
    runtime_ceiling = DEFAULT_RUNTIME_CEILING_SECS
    if not names_only:
        try:
            runtime_ceiling = runtime_ceiling_secs()
        except Exception:
            logger.debug("monitor runtime descriptor unavailable; using default", exc_info=True)
    return [
        {
            "name": "task_run",
            "description": (
                "Start the autonomous task runner from a spec file or inline content. "
                "Use when the user provides a task spec or says 'run this task', "
                "'start a task', or 'run a task'. "
                "For inline specs, prefix content with __inline__:"
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "spec": {
                        "type": "string",
                        "description": "Path to spec file, or inline content prefixed with __inline__:",
                    },
                    "name": {
                        "type": "string",
                        "description": "Human-readable task name (auto-derived from spec if omitted)",
                    },
                    "include_memory": {
                        "type": "boolean",
                        "description": "Unset follows agent.subagent_memory (on by default).",
                    },
                },
                "required": ["spec"],
            },
        },
        {
            "name": "wait",
            # No ``cmd &`` example: a session whose long commands move to background
            # jobs must not hold its turn on its own command. A session without jobs
            # is shown the ``until_pid`` recipe by ``config/prompt.md``.
            "description": (
                "Pause 60-1800s in this turn, keeping full session context, for an outside "
                "system such as CI, a review or a deployment; check it yourself afterwards. "
                "Not for a background job of your own or a sub-agent: each one's result "
                "reaches you by itself, so go on working or end your turn. It can end early "
                "(the user's End-wait button, a steer, a queued message or one of your jobs "
                "ending): read the returned end reason, and do not re-issue a wait that was "
                "ended deliberately. until_pid ends it within 5s of that process exiting; "
                "read its log."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "seconds": {
                        "type": "integer",
                        "description": "Seconds to wait (60-1800)",
                    },
                    "reason": {
                        "type": "string",
                        "description": "Why we are waiting (shown to user)",
                    },
                    "until_pid": {
                        "type": "integer",
                        "minimum": 2,
                        "description": "A pid from your own shell, not a connected computer",
                    },
                },
                "required": ["seconds", "reason"],
            },
        },
        {
            "name": "mcp_server_wait",
            # Short on purpose: it rides in every request of the agents that list
            # it as a job tool (``agent_sdk.tool_search.JOB_TOOLS``). The turn's
            # own ``[MCP SERVERS]`` block says when and how to use it.
            "description": (
                "Wait for one of this session's MCP servers that is still starting. "
                "Returns when it is connected, or says why it will not be. Call once."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {"server": {"type": "string"}},
                "required": ["server"],
            },
        },
        {
            "name": "route_crew",
            "description": (
                "Rank the crews whose triggers match a task, best first, and return each "
                "one's score, description and memory store. Use this when you want the "
                "same task to reach the same crew every time; use select_crew when you "
                "want the roster and intend to judge the fit yourself. Only when both "
                "`matches` and `unavailable` are empty does no crew claim the task; "
                "handle that case on the default crew. Report unavailable members and "
                "their reasons without substituting Global memory. Acting on a match means "
                "spawn_run(crew=<name>), which is what gives that run the crew's memory "
                "and template and keeps another crew's memory out of it."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "task": {
                        "type": "string",
                        "maxLength": MAX_MEDIUM_STRING,
                        "description": (
                            "The task to route. Usually the user's own words. "
                            f"HARD LIMIT: {MAX_MEDIUM_STRING} characters."
                        ),
                    },
                },
                "required": ["task"],
            },
        },
        {
            "name": "select_crew",
            "description": (
                "Orchestrator crew routing. Call with NO argument to get the roster of "
                "selectable crews (name + triggers) so you can decide whether a specialist "
                "crew fits the task better than handling it yourself. Call with `crew` set "
                "to a roster name to bind it: returns the crew's resolved {workspace, "
                "memory_store, kiro_agent, model}, which you then run via "
                "spawn_run(crew=<name>) -- `crew=`, NOT `agent=`: `agent` names a "
                "kiro-cli template, and passing a crew name there gives the run the "
                "DEFAULT memory store, silently, which is how one crew's work ends up "
                "in another's memory. Selection rules: (1) pick a crew ONLY when its "
                "triggers clearly and specifically match the task with high confidence; "
                "(2) if no crew is a strong match, do NOT route — fall back to the default "
                "crew (default_agent); (3) crews without triggers are omitted from the "
                "roster and are never auto-selected."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "crew": {
                        "type": "string",
                        "description": (
                            "Crew name to bind. Omit or leave empty to list the roster instead."
                        ),
                    },
                },
                "required": [],
            },
        },
        {
            "name": "register_hook",
            "description": (
                "Register a webhook listener so an external system can inject a message "
                "into a dedicated agent session later. Returns the webhook URL and session "
                "key. To wake THIS chat instead, use webhook_connection. Use this when you need to hand off to an external process (e.g. "
                "submit a code review, then wait for the review bot to call back with results). "
                "The external system POSTs to the returned URL with the results. "
                "Call it before ending a session whose ongoing workflow another "
                "system will call back on."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "hook_id": {
                        "type": "string",
                        "description": "Unique identifier for this hook (e.g. 'review:pr-123')",
                    },
                    "context_summary": {
                        "type": "string",
                        "maxLength": MAX_MEDIUM_STRING,
                        "description": (
                            "Summary of current work context for session resume. "
                            f"HARD LIMIT: {MAX_MEDIUM_STRING} characters."
                        ),
                    },
                },
                "required": ["hook_id", "context_summary"],
            },
        },
        {
            "name": "webhook_connection",
            "description": (
                "Let a script, a long job or another program on this computer wake THIS chat: "
                "create returns a url and token, and text POSTed there arrives here as a "
                "message. Prefer it to register_hook, which starts a separate session. A "
                "session keeps at most 5 and sees only its own."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["create", "list", "rotate", "remove"],
                        "description": "rotate replaces the token; remove ends the connection.",
                    },
                    "label": {
                        "type": "string",
                        "maxLength": 64,
                        "description": "create: who will call, e.g. 'nightly build'.",
                    },
                    "instruction": {
                        "type": "string",
                        "maxLength": 2000,
                        "description": "create: what to do when a message arrives.",
                    },
                    "expires_in_hours": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 720,
                        "description": "create: lifetime, 168 by default.",
                    },
                    "id": {
                        "type": "string",
                        "description": "rotate, remove: the connection's id.",
                    },
                    "overlap_seconds": {
                        "type": "integer",
                        "minimum": 0,
                        "maximum": 3600,
                        "description": "rotate: how long the old token still works, 0 by default.",
                    },
                },
                "required": ["action"],
            },
        },
        {
            "name": "autonudge_stop",
            "description": (
                "Stop the auto-nudge loop driving this session, e.g. when the goal is "
                "done, you are blocked on the user, or a STOP sentinel file says shut "
                "down. Removes a legacy loop; on a structured monitor this compatibility "
                "alias records a durable user-stop outcome and retains the record for "
                "inspection. Safe to call with no loop active."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "reason": {
                        "type": "string",
                        "description": "Why the loop is being stopped (logged for audit)",
                    },
                },
            },
        },
        {
            "name": "ask_question",
            "description": (
                "Ask the dashboard user 1-4 multiple-choice questions by posting a "
                "question card to the chat: the user clicks an option (or types a "
                "custom answer in the card's free-text field). In a dashboard "
                "session the call BLOCKS until the user responds and the answers "
                'are this tool\'s result, one \'"<question>" -> "<answer>"\' line per '
                "question — do NOT end your turn; continue with the answers. The "
                "result instead says when the user dismissed the card, did not "
                "answer in time, or replied in chat (then read their next message), "
                "or why no card could be shown (then ask in plain text). "
                "Use it when a decision is genuinely "
                "needed before the work can continue (which account, a sign-in, "
                "approval to delete someone else's work). Default to silence: "
                "decide everything you can read, run or infer yourself and say in "
                "one line what you picked; never ask just because a choice exists "
                "or to confirm a step you already recommend. "
                + (_ASK_BRIEF_SENTENCE if smart_brief else "")
                + "When you are ending "
                "your turn anyway a final [OPTIONS: a | b | c] tag is cheaper and "
                "renders on every channel — the card's advantage is several "
                "questions at once, multi-select and the free-text field. "
                "Dashboard sessions only: from another surface the call returns an "
                "[OPTIONS:] steer instead of a card."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    **(_ASK_BRIEF_PROPERTIES if smart_brief else {}),
                    "questions": {
                        "type": "array",
                        "description": ("1-4 questions to show in one card, each with 1-6 options"),
                        "items": {
                            "type": "object",
                            "properties": {
                                "question": {
                                    "type": "string",
                                    "description": "The question text (max 500 chars)",
                                },
                                "header": {
                                    "type": "string",
                                    "description": (
                                        "Short category badge shown before the "
                                        "question, e.g. 'SCOPE' (max 50 chars)"
                                    ),
                                },
                                "options": {
                                    "type": "array",
                                    "description": "The clickable choices",
                                    "items": {
                                        "type": "object",
                                        "properties": {
                                            "label": {
                                                "type": "string",
                                                "description": "Option text (max 200)",
                                            },
                                            "description": {
                                                "type": "string",
                                                "description": (
                                                    "Optional gloss shown next to "
                                                    "the label (max 500)"
                                                ),
                                            },
                                            **(_ASK_BRIEF_OPTION_PROPERTIES if smart_brief else {}),
                                        },
                                        "required": ["label"],
                                    },
                                },
                                "multiSelect": {
                                    "type": "boolean",
                                    "description": (
                                        "Allow selecting several options (default false)"
                                    ),
                                },
                                **(_ASK_BRIEF_QUESTION_PROPERTIES if smart_brief else {}),
                            },
                            "required": ["question", "options"],
                        },
                    },
                    # No timeout_secs: the gateway sets the wait window.
                },
                "required": ["questions"],
            },
        },
        {
            "name": "waiting_on_you",
            "description": (
                "Pin what you need from the person above the dashboard composer, when "
                "you are blocked on them: an action they must take ('post the scope "
                "override on #38289') or a decision with 1-6 options. The card stays "
                "on screen across turns, loop cycles and restarts. It is not blocking: "
                "this call returns at once and your turn continues. The ask ends when "
                "the person answers it or writes in the chat, when you call "
                "waiting_on_you_clear (do that as soon as the blocker resolves on its "
                "own), or after 7 days. Calling again with a pinned key replaces that "
                "ask in place. Each turn's [WAITING ON YOU] block lists your pinned "
                "asks and tells you, once, which were answered, dismissed or closed; "
                "declare again any closed ask that still stands. Limits: at most 4 "
                "asks per session; key is 1-40 of a-z, 0-9 and '-'; title at most 120 "
                "characters, one line; detail at most 1,000; option label at most 200, "
                "description at most 500; over-long text is refused, never cut. "
                "A label starting with '/' or '@' or holding a $name token is "
                "refused: write it as plain text. "
                "Plain dashboard chats only: a conductor chat or a Bot chat refuses "
                "it, and elsewhere ask in plain text or end with an [OPTIONS: a | b] "
                "tag. For a decision you need before this turn can continue, use "
                "ask_question instead."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "key": {
                        "type": "string",
                        "description": (
                            "Your handle for this ask, e.g. 'scope-override'. A pinned "
                            "key is replaced in place."
                        ),
                    },
                    "title": {
                        "type": "string",
                        "description": "What is needed, in one line (max 120)",
                    },
                    "detail": {
                        "type": "string",
                        "description": (
                            "Optional markdown: why, and what the person needs to act "
                            "(max 1,000)"
                        ),
                    },
                    "options": {
                        "type": "array",
                        "description": (
                            "0-6 choices for a decision; leave out for an action, "
                            "which the person answers with Done and optional text"
                        ),
                        "items": {
                            "type": "object",
                            "properties": {
                                "label": {
                                    "type": "string",
                                    "description": (
                                        "Option text, sent as the person's message "
                                        "when chosen (max 200)"
                                    ),
                                },
                                "description": {
                                    "type": "string",
                                    "description": "Optional gloss (max 500)",
                                },
                            },
                            "required": ["label"],
                        },
                    },
                },
                "required": ["key", "title"],
            },
        },
        {
            "name": "waiting_on_you_clear",
            "description": (
                "Remove asks you pinned with waiting_on_you: pass the ask's key, or "
                "all: true. Call it when a blocker resolves without the person (a "
                "review landed, a build turned green), so the card does not ask for "
                "something already done. An ask the person answered or dismissed is "
                "already gone. Returns the asks still pinned. Plain dashboard chats "
                "only, like waiting_on_you."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "key": {"type": "string", "description": "The pinned ask to remove"},
                    "all": {"type": "boolean", "description": "Remove every pinned ask"},
                },
            },
        },
        {
            "name": "nothing_to_do",
            "description": (
                "End this turn with NO reply. Turn-end contract: after tool calls a turn "
                "ends with closing text or with this call, never by just stopping after a "
                "tool. Call it when the tools found nothing the user needs to read: a "
                "quiet patrol cycle, a check with no change, a cron wake with nothing to "
                "report. It is TERMINAL: after it, write only the end token its result "
                "gives you, and call nothing. Never use it to skip a direct question, to "
                "end a turn the user is waiting on, or with work unfinished: the host "
                "REFUSES it on a turn a person opened, unless its own note allows it, and "
                "the normal empty-reply handling then runs. The user can see the optional "
                "note in the chat's steps pane, not as a chat reply; a linked thread may "
                "post it. Write it in your reply language."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "note": {
                        "type": "string",
                        "description": (
                            "Optional one-line reason there is nothing to report, "
                            "e.g. 'patrol: no new activity on the watched PRs'."
                        ),
                    },
                },
            },
        },
        {
            "name": "monitor_watch",
            "description": (
                "Watch a supported pull request with cheap provider probes. The owning session "
                "is woken when a new revision needs action and, while the pull request is "
                "pending (not ready and not blocked on its author), once when its checks finish "
                "green outside draft and, on GitHub, once each time a person other than its "
                "author comments or leaves a review with text; unchanged, retry, terminal and "
                "other pending probes use no agent turn. Available from dashboard, Slack, and "
                "Discord sessions. One structured monitor per session."
                + (_WATCH_STEER_STRUCTURED_DEFAULT if prefer_structured else "")
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": sorted(publicly_armable_kinds())},
                    "target": {"type": "string", "description": "Canonical provider PR URL"},
                    "objective": {"type": "string", "enum": sorted(publicly_armable_objectives())},
                    "interval_secs": {
                        "type": "integer",
                        "minimum": MIN_MONITOR_CADENCE_SECS,
                        "maximum": MAX_MONITOR_CADENCE_SECS,
                    },
                    "max_runtime_secs": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": runtime_ceiling,
                    },
                    "max_agent_turns": {
                        "type": "integer",
                        "minimum": 0,
                        "maximum": MAX_MONITOR_AGENT_TURNS,
                        "description": (
                            "How many times this watch may wake its session. Omit it, or "
                            "pass 0, for no wake ceiling: the watch is then retired by its "
                            "runtime, token and provider-error budgets instead. Pass a "
                            "positive number only when a count of wakes is itself the "
                            "thing you want bounded."
                        ),
                    },
                    "max_tokens": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": MAX_MONITOR_TOKENS,
                    },
                    "max_provider_errors": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": MAX_MONITOR_PROVIDER_ERRORS,
                    },
                    "wake_instructions": {
                        "type": "string",
                        "maxLength": MAX_MONITOR_WAKE_INSTRUCTIONS_CHARS,
                        "description": "Compact instructions used only on an actionable wake",
                    },
                    "wake_on_terminal": {
                        "type": "boolean",
                        "description": (
                            "Opt-in, default false. When true, this watch wakes its "
                            "own session once when the pull request merges or is "
                            "closed unmerged, carrying the reason and the merge "
                            "revision, then stops. Leave it unset to keep today's "
                            "behaviour: a terminal transition stops the watch with "
                            "no agent turn."
                        ),
                    },
                    "also_wake_on": _also_wake_on_property(
                        "Other pull requests (github_pull_request only) this watch also "
                        "waits on. "
                    ),
                },
                "required": ["kind", "target", "objective"],
            },
        },
        {
            "name": "monitor_inspect",
            "description": (
                "Inspect the monitor bound to your authenticated current session. "
                "Reports a structured monitor's full record, or a legacy timer "
                "loop's presence and cadence reading, whichever the session "
                "holds. Takes no session key or monitor id."
            ),
            "inputSchema": {"type": "object", "properties": {}},
        },
        {
            "name": "monitor_stop",
            "description": (
                "Durably stop the monitor on your current session. A structured "
                "monitor is retained with its terminal outcome for inspection; a "
                "legacy timer loop is stopped and leaves no record behind, so a "
                "later monitor_inspect reports it as not armed. When a loop's work "
                "is done, send the user ONE final report (what landed, what is "
                "left, links) first, and stop the loop in a later step. From a "
                "turn this loop woke, re-arm or revise it with monitor_update "
                "(dashboard, Slack, Discord), not monitor_stop then monitor_start "
                "or monitor_watch: on dashboard and Slack, once that turn stops "
                "the loop that woke it, the turn may not start a replacement, so "
                "nothing is watching until a new user message."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {"reason": {"type": "string"}},
            },
        },
        {
            "name": "monitor_start",
            "description": (
                "Start a prompt loop for repeated work on YOUR CURRENT session, "
                "including first-class self-session patrol by conductor agents. For "
                "monitoring targets, this is also the legacy fallback for targets, "
                "objectives, or required evidence unsupported by monitor_watch. "
                + (
                    _ARMING_STEER_STRUCTURED_BY_DEFAULT
                    if prefer_structured
                    else _ARMING_STEER_STRUCTURED_ON_CONDITION
                )
                + "Start a prompt loop on YOUR CURRENT session: every "
                "interval_secs the given message is re-injected into this same "
                "session as your next turn — same context, same tools, same "
                "conversation. The countdown is deadline-preserving: user "
                "messages defer a due fire until their turn ends but do NOT "
                "restart the interval, so checks stay on schedule even in an "
                "actively-used session. Works from dashboard chat, Slack "
                "threads, Discord DMs, and Webex conversations. Put the check instructions and "
                "the exit "
                "condition in the message, then reply with one line and END YOUR TURN — the "
                "loop wakes you on the "
                "interval. You decide when it is done: check live state yourself "
                "on each wake (e.g. gh pr view for a PR watch). When the exit "
                "condition is met (or the user says stop), first send the user ONE "
                "final report, then in a later step call monitor_stop (or "
                "autonudge_stop). A gated loop has no cycle cap unless you pass "
                "one; its runtime defaults to the configured ceiling, a runaway "
                "backstop, NOT a successful finish. From dashboard, Slack, or "
                "Discord, use monitor_update to revise or re-arm the instruction "
                "if what you are watching changes. On Webex, stop the loop and "
                "create a new finite one instead. One automation may occupy a "
                "session; monitor_start "
                "is create-only and refuses while an ACTIVE one exists (a "
                "system-stopped or expired automation — an approval stall, a "
                "spent cap or budget, a finished subject — is replaced by the "
                "new arm; manual pauses, user stops and retained tombstones "
                "are preserved). "
                "Survives gateway restarts. Every cycle appends a full turn to "
                "this same session, so keep per-cycle output small and report "
                "only real signals. "
                "COST: naming exactly ONE GitHub pull request BY ITS FULL URL "
                "(https://github.com/<owner>/<repo>/pull/<N>) makes the loop "
                "observe it each interval and re-inject your message only when "
                f"the tick needs you: {screen_phrase()}. Where the screen is "
                "available, progress that asks nothing of you raises no wake and "
                "costs no model turn -- one "
                "lane of many finishing, a pending count shrinking, a bot "
                "posting its own status -- and a raised wake is held briefly, "
                "so it lands up to about one interval after the tick that "
                f"observed it. {_ending_clause()} wakes you ONE last time, the "
                "turn opening with the result (e.g. 'PR owner/repo#N merged at "
                "<ts>, head <sha>'), then ends the watch; report from that turn. "
                "max_cycles then counts the turns actually "
                "DELIVERED to you -- wakes, plus the periodic delivery that "
                "breaks a long quiet streak and any tick that could not observe "
                "the subject -- rather than intervals elapsed. If your loop must "
                "run every "
                "interval regardless -- it acts while the subject is quiet, e.g. "
                "refreshing a heartbeat -- do not name a single pull request, or "
                "pass gate=false."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "message": {
                        "type": "string",
                        "description": (
                            "The recurring instruction to re-inject each cycle, "
                            "including what to check and when to stop. Keep it under "
                            f"about {_MONITOR_MESSAGE_BUDGET_CHARS:,} characters of plain "
                            "text: the request returns inside this tool's result, capped "
                            f"at {MAX_DIRECTIVE_CHARS:,} encoded characters shared with the "
                            "confirmation, the banner and the judge brief, and a non-ASCII "
                            "character takes six or more. A longer request is refused and "
                            "nothing is armed, so put a long plan in a file and point the "
                            "message at it"
                        ),
                    },
                    "interval_secs": {
                        "type": "integer",
                        "description": (
                            "Seconds between cycles, counted from the loop's "
                            "last cycle (its own turn's end) toward a fixed "
                            "deadline. User messages defer a due fire to their "
                            "turn's end without restarting the countdown. A "
                            "cycle whose own work runs long still pushes the "
                            "next deadline out, so real cadence is at least "
                            "interval_secs + turn time (15-86400, default 300)"
                        ),
                    },
                    "gate": {
                        "type": "boolean",
                        "description": (
                            "Default true. Pass false to opt this loop OUT of "
                            "observation-gating, so it is re-injected every "
                            "interval even when the tick needs nothing from you. "
                            "Use it for a loop whose duty is to act "
                            "WHILE the subject is quiet -- refresh a heartbeat "
                            "file, chase a reviewer who still has not replied, "
                            "keep a branch rebased on a moving base -- since the "
                            "screen reads the pull request and continued "
                            "silence is invisible to it. Pass it too for a loop "
                            "that must see lanes land one at a time, since "
                            "per-lane progress raises no wake unless your own "
                            "wake criteria ask for it -- though a check that goes "
                            "red, or a branch that starts conflicting, since the "
                            "loop last delivered a turn always wakes it whatever "
                            "the judge says. A gated loop is "
                            "never starved (it is delivered anyway after enough "
                            "quiet intervals) so reach for this only when every "
                            "interval genuinely has work"
                        ),
                    },
                    "max_cycles": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 1000,
                        "description": (
                            "Optional safety cap on delivered cycles. Default: none "
                            "on a gated loop; "
                            f"{_MONITOR_DEFAULT_MAX_CYCLES} when the loop re-injects "
                            "every interval (gate=false, or nothing to observe)"
                        ),
                    },
                    "max_runtime_secs": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": runtime_ceiling,
                        "description": (
                            "Runtime budget in seconds (awake time while the "
                            "gateway runs; a restart counts the time since "
                            "created_ts on the wall clock), measured from when "
                            "the loop is armed (default and configured max "
                            f"{runtime_ceiling}). "
                            "Unlike max_cycles this "
                            "bounds running TIME, so a loop with slow turns or "
                            "a long interval still stops on schedule. The "
                            "budget gates when turns START and re-checks the "
                            "moment a turn ends — an already-running turn is "
                            "never cancelled, so the loop can overshoot by at "
                            "most one turn (itself bounded by the per-turn "
                            "transport timeout). When the budget is spent the "
                            "loop deactivates and the user is notified"
                        ),
                    },
                    "banner": {
                        "type": "string",
                        "description": (
                            "Optional SHORT line shown in the transcript row "
                            "instead of the full message (max 500 chars). It shares "
                            f"the {MAX_DIRECTIVE_CHARS:,}-character result cap with `message`, "
                            "and a non-ASCII character takes six or more. The "
                            "model still receives `message` whole every cycle — "
                            "this changes only what is stored and displayed. Set "
                            "it whenever `message` is long: a long "
                            "instruction is otherwise re-stored and re-broadcast "
                            "as a transcript row on every single cycle. "
                            'Something like "watching PR #123 for CI" is '
                            "enough. Omit it for a short message, and omit it on "
                            "a channel-bound loop (`slack:`/`discord:`/`webex:`) "
                            "— a banner there is refused with a 400, since only "
                            "the dashboard transcript renders it"
                        ),
                    },
                    "judge": {
                        "type": ["object", "boolean"],
                        "description": (
                            "Optional WAKE JUDGE: say in plain words what is worth "
                            "waking this session for, and a cycle with nothing new "
                            "costs no turn at all. Before each cycle the evidence "
                            "your watched targets produced since the last one — a "
                            "watched session's new assistant lines, a watched pull "
                            "request's typed state and check tallies — is read and "
                            "answered against these two sentences. Reach for it "
                            "whenever what decides the answer is PROSE no typed "
                            "check can evaluate: worker transcripts you are "
                            "patrolling, or your own criterion applied to a pull "
                            "request's state. It never ends "
                            "the loop and it never silences one indefinitely — after "
                            "a run of quiet cycles one fires anyway — so a wrong "
                            "answer costs a late turn, not a missed one. It also "
                            "cannot keep you from a typed blocker you have not been "
                            "shown: on a pull-request watch, a check that was not "
                            "failing when the loop last delivered a turn, or a branch "
                            "that has just started conflicting with its base, wakes "
                            "the loop whatever these sentences say -- a brief can hold "
                            "a red check you already saw quiet, but not a new one. You "
                            "do not "
                            "have to pass it: once the evidence scope is granted, a "
                            "gated loop is screened on every cycle under a default "
                            "brief that asks whether the subject needs its owner, and "
                            "these two sentences REPLACE that default with your own. "
                            "Pass `false` to bypass the judge entirely; a `gate=false` "
                            "loop is never screened, since its duty is to act while "
                            "its subject is quiet"
                        ),
                        "properties": {
                            "wake_when": {
                                "type": "string",
                                "description": (
                                    "What genuinely needs this session's attention, "
                                    'in one sentence, e.g. "a worker line starts '
                                    'with RULING or BLOCKED" or "a reviewer asked '
                                    'for a change"'
                                ),
                            },
                            "quiet_when": {
                                "type": "string",
                                "description": (
                                    "What is progress not worth a turn, in one "
                                    'sentence, e.g. "workers report WORKING with '
                                    'no new status" or "checks are still running"'
                                ),
                            },
                            "targets": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": (
                                    "Optional. What to read evidence from: dashboard "
                                    "chat keys (`chat-...`) and pull-request URLs. "
                                    "Omit it and the ones named in `message` are "
                                    "used, which is usually what you want"
                                ),
                            },
                        },
                    },
                    "watch": {
                        "type": "string",
                        "enum": [_WATCH_WORK_LEDGER],
                        "description": (
                            "Optional. Name the SUBJECT this loop observes, for the one "
                            "subject your instruction cannot name. Pass "
                            f'"{_WATCH_WORK_LEDGER}" to gate this loop on YOUR OWN work '
                            "ledger: a cycle where no worker you dispatched said "
                            "anything you must act on costs no turn, and a worker's "
                            "report of 'blocked', 'question' or 'done' pulls the next "
                            "cycle forward to within seconds instead of "
                            "waiting out interval_secs. A silent worker gets a "
                            "reason=stall wake when a patrol check finds it "
                            "stale. A report of "
                            "'progress', a worker ending its turn and a worker's session "
                            "closing leave the interval as it is. A wake names only the "
                            "item it is about, so read the whole board every turn. Once every item is closed and your "
                            "turn has ended with no new item, the gateway ends the "
                            "watch itself: send your final report in the turn that "
                            "closes the last item, and open the next item in that "
                            "same turn to keep it. For a conductor patrolling "
                            "dispatched workers this is the field to use, and it fixes "
                            "interval_secs at the 300 s patrol interval -- the timer is "
                            "the liveness fallback, not the delivery path. Omit it and the "
                            "subject is inferred from `message`, which is how a pull "
                            "request is named. Gating does not need `gate` as well: "
                            "naming a watch gates the loop on its own"
                        ),
                    },
                },
                "required": ["message"],
            },
        },
        {
            "name": "monitor_update",
            "description": (
                "Revise the monitoring loop already running on YOUR CURRENT "
                "session — change the recurring instruction, the interval, or "
                "the cycle cap without tearing the loop down and losing its "
                "cycle count. Use when what you are watching has moved on and "
                "the instruction you armed is now stale (the PR advanced past "
                "the blocker you described, the check you were told to run "
                "changed, the exit condition needs tightening). Only ever "
                "touches your own session's loop. To stop the loop entirely, "
                "use autonudge_stop instead."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "message": {
                        "type": "string",
                        "description": (
                            "Replacement instruction for future cycles. Keep it under "
                            f"about {_MONITOR_MESSAGE_BUDGET_CHARS:,} characters of plain "
                            "text: the update returns inside this tool's result, capped at "
                            f"{MAX_DIRECTIVE_CHARS:,} encoded characters, and a non-ASCII "
                            "character takes six or more. A longer update is refused and "
                            "nothing changes, so put a long plan in a file and point the "
                            "message at it. Omit to leave it unchanged"
                        ),
                    },
                    "interval_secs": {
                        "type": "integer",
                        "description": (
                            "New IDLE gap between cycles, measured from when "
                            "your turn ENDS (15-86400). Omit to leave unchanged"
                        ),
                    },
                    "max_cycles": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 1000,
                        "description": (
                            "New cap on delivered cycles; raise it when a loop "
                            "is close to its cap but the work is still live. "
                            "Omit to leave unchanged"
                        ),
                    },
                    "max_runtime_secs": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": runtime_ceiling,
                        "description": (
                            "New runtime budget in seconds (awake time while the "
                            "gateway runs; a restart counts the time since "
                            "created_ts on the wall clock), measured from "
                            f"when the loop was first armed (configured max {runtime_ceiling}). "
                            "Omit to leave unchanged"
                        ),
                    },
                    "target": {
                        "type": "string",
                        "description": (
                            "New canonical PR/MR URL of the same provider kind "
                            "as the structured monitor"
                        ),
                    },
                    "objective": {"type": "string", "enum": sorted(publicly_armable_objectives())},
                    "max_agent_turns": {
                        "type": "integer",
                        "minimum": 0,
                        "maximum": MAX_MONITOR_AGENT_TURNS,
                        "description": (
                            "New wake ceiling for a structured monitor. 0 removes the "
                            "ceiling, leaving the runtime, token and provider-error "
                            "budgets as the watch's only bounds."
                        ),
                    },
                    "max_tokens": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": MAX_MONITOR_TOKENS,
                    },
                    "max_provider_errors": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": MAX_MONITOR_PROVIDER_ERRORS,
                    },
                    "wake_instructions": {
                        "type": "string",
                        "maxLength": MAX_MONITOR_WAKE_INSTRUCTIONS_CHARS,
                        "description": "Replacement actionable-wake instructions",
                    },
                    "also_wake_on": _also_wake_on_property(
                        "REPLACES the other pull requests a structured github_pull_request "
                        "watch also waits on; [] clears them. Allowed while a wake is in "
                        "flight. "
                    ),
                    "banner": {
                        "type": "string",
                        "description": (
                            "Replacement SHORT transcript row for future cycles "
                            "(max 500 chars; it shares the "
                            f"{MAX_DIRECTIVE_CHARS:,}-character result cap with `message`, and "
                            "a non-ASCII character takes six or more); the model "
                            "still receives `message` "
                            'whole. Pass "" to CLEAR it and go back to showing '
                            "the full message. Omit to leave it unchanged. A "
                            "non-blank banner on a channel-bound loop "
                            "(`slack:`/`discord:`/`webex:`) is refused with a 400"
                        ),
                    },
                    "judge": {
                        "type": ["object", "boolean"],
                        "description": (
                            "Revise the WAKE JUDGE on this loop, or arm one on a loop "
                            "that has none. Pass the two sentences again to replace "
                            "them; pass "
                            '`{"wake_when": "", "quiet_when": ""}` to drop your own '
                            "criteria, after which a gated loop runs under the "
                            "default brief (an empty object means the same, but "
                            "some clients drop it before it reaches the server); "
                            "pass `false` to bypass the judge entirely: a gated "
                            "pull-request loop then costs no turn while its reading "
                            "is unchanged and fires once on a change, and a loop "
                            "with nothing to read fires every cycle. Omit it "
                            "to leave the current brief untouched. Revising resets "
                            "the quiet-cycle count and the read positions, because "
                            "both describe the brief you are replacing"
                        ),
                        "properties": {
                            "wake_when": {
                                "type": "string",
                                "description": (
                                    "What genuinely needs this session's attention, "
                                    "in one sentence"
                                ),
                            },
                            "quiet_when": {
                                "type": "string",
                                "description": (
                                    "What is progress not worth a turn, in one " "sentence"
                                ),
                            },
                            "targets": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": (
                                    "Optional. What to read evidence from: dashboard "
                                    "chat keys (`chat-...`) and pull-request URLs. "
                                    "Omit it and the ones named in `message` are used"
                                ),
                            },
                        },
                    },
                    "watch": {
                        "type": "string",
                        "enum": [_WATCH_WORK_LEDGER],
                        "description": (
                            "Optional. Point this loop's observation at YOUR OWN work "
                            f'ledger by passing "{_WATCH_WORK_LEDGER}", on a loop that '
                            "was armed as a plain timer -- without tearing it down and "
                            "losing its cycle count. After it, a cycle where no worker "
                            "said anything actionable costs no turn, and a worker's "
                            "report of 'blocked', 'question' or 'done' pulls the next "
                            "cycle forward. Closing every item wakes you once and "
                            "leaves the watch armed. Omit it to leave the "
                            "loop's current subject alone"
                        ),
                    },
                },
            },
        },
        {
            "name": "set_project",
            "description": (
                "Set the calling chat slot's project directory. The directory scopes "
                "file search, @-mention auto-complete, the [PROJECT] context line, "
                "and project-level .kiro/steering/**/*.md. "
                "\n\n"
                "Use after a skill scaffolds a new working tree (e.g. a new workspace), "
                "or after you run `git worktree add` or clone a checkout you will "
                "edit in, so the session retargets to the new source instead of the "
                "old one. "
                "Also use when the user asks you to work on a specific repository or "
                "project folder — calling set_project ensures the session's CWD is "
                "updated and future tool calls (file reads, bash commands) default to "
                "the correct location. "
                'To clear the project, pass path="" with clear=true. '
                "\n\n"
                "Restrictions: headless callers (cron jobs, subagents, task "
                "runners) are rejected — a cron turn can run on a user's "
                "dashboard slot and a subagent shares its parent's slot, so "
                "they must not retarget it. A turn another session sent (for "
                "example via session_send) is refused too: only a turn a person "
                "started may move the project. Sensitive paths (~/.aws, ~/.ssh, "
                "etc.) are blocked by the underlying endpoint. "
                "\n\n"
                "The session is reset on the NEXT turn boundary (not inline) so this "
                "tool returns cleanly without killing its own caller."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": (
                            "Absolute path to the new project directory. "
                            "Must be non-empty unless clear=true."
                        ),
                    },
                    "clear": {
                        "type": "boolean",
                        "description": "Set true to clear the project scope (path must be empty).",
                    },
                },
                "required": ["path"],
            },
        },
        {
            "name": "reset_conversation",
            "description": (
                "Give the calling chat session a clean context: the next message "
                "starts a fresh conversation with no memory of this one. The tab "
                "stays open and the TRANSCRIPT IS NOT TOUCHED — earlier messages "
                "remain visible and on disk, so this drops the model's memory, not "
                "the user's record."
                "\n\n"
                "Use when a session walks a list of independent items one at a time "
                "(reviewing a queue, triaging tickets) and carrying item N's context "
                "into item N+1 buys nothing but tokens. Also use when a long-lived "
                "conversation has drifted off the thing it was about."
                "\n\n"
                "Do NOT use to escape a context you still need: anything not written "
                "down somewhere durable — a file, a ticket, a memory — is gone from "
                "the model's view after the reset, even though the user can still "
                "read it in the tab. Record what carries forward BEFORE calling this."
                "\n\n"
                "Restrictions: headless callers (cron jobs, subagents, task runners) "
                "are rejected — a cron turn can run on a user's dashboard slot and a "
                "subagent shares its parent's slot, so neither may wipe it. A turn "
                "the gateway starts itself, such as a bot's heartbeat, a goal "
                "check-in or a worker report, is rejected because no person sent "
                "it. A "
                "monitor wake is rejected too, unless this session runs a goal or "
                "ledger conductor and the wake comes from its own live loop, which it "
                "armed itself, with no question card or tool approval pending."
                "\n\n"
                "The reset lands at a turn BOUNDARY, not inline, so this tool returns "
                "cleanly without tearing down its own caller mid-write. Normally that "
                "is the end of this turn, so the next message starts fresh. It waits, "
                "however, for anything whose work the teardown would destroy: a turn "
                "still in flight on the session, or sub-agents running, queued, or "
                "delivering a result. So it can land a turn or more later than the "
                "next message, and the rest of the current turn always still sees the "
                "full conversation."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {},
            },
        },
        {
            "name": "chat_tag",
            "description": (
                "Tag THIS chat session on the dashboard board so a human scanning "
                "many sessions can see what each one needs. Use to move your own "
                "conversation between workflow states (e.g. flip it to Review when "
                "there is nothing left for you to do and it awaits the user), and to "
                "add or remove non-state labels."
                "\n\n"
                "Arguments (at least one required): set_state=<state tag id> sets the "
                "single mutually-exclusive workflow state (planned / todo / "
                "implementation / review / done), replacing whichever state tag the "
                "session currently carries; add=[ids] adds non-state labels; "
                "remove=[ids] removes labels. Each entry may be a tag id or a "
                "tag's display name; both resolve case-insensitively against "
                "the board's vocabulary (an id wins when a name collides with "
                "a different tag's id). A name two tags share is refused "
                "(ambiguous_tag_name): pass the id."
                "\n\n"
                "PERMISSION: each tag carries an agent policy — a tag the human "
                "reserved for themselves is refused (tag_policy_denied), an "
                "add-only tag can be added but not removed, and workflow states "
                "are agent-writable by default on a fresh install or when newly "
                "created as status tags (an upgraded install starts with every "
                "tag human-only until granted: a set_state that meets a custom "
                "status tag with no protected record is refused "
                "status_identity_unprotected, and the dashboard owner restores it "
                "by choosing Set up agent permissions on that tag in the tag "
                "manager, then choosing Agent: add & remove). "
                "tag_grants_unavailable means the grants store itself is "
                "unreadable or was quarantined at boot (for example after a "
                "token-key rotation), not that a human reserved the tag: tell the "
                "user, who re-grants it from the tag manager. Your result only confirms "
                "the request: the board outcome (the resulting tags, or one of these "
                "refusals) is applied after this tool returns and never comes back to "
                "you; a dashboard chat shows it to the person on this call's row. To "
                "read your current tags, use the [BOARD] line of a slot-backed session's "
                "turn context: it lists the tags with a permission record and which are "
                "agent-writable; no line means none, or that the tags could not be read. "
                "A standalone channel session with no slot gets no [BOARD] line."
                "\n\n"
                "Restrictions: slot-backed sessions only (a dashboard chat, or a "
                "messaging thread bound to a dashboard slot) — a standalone channel "
                "session with no slot is refused. Headless callers "
                "(cron jobs, subagents) are refused — a cron turn can run on a user's "
                "slot and a subagent shares its parent's, so neither may retag it. "
                "The change applies when this turn's result is processed."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "set_state": {
                        "type": "string",
                        "description": (
                            "A workflow-state tag id (planned / todo / implementation "
                            "/ review / done). Replaces any state tag the session "
                            "currently carries — the states are mutually exclusive."
                        ),
                    },
                    "add": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Tag ids to add (non-state labels only; a workflow-state id is refused — use set_state).",
                    },
                    "remove": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Tag ids to remove.",
                    },
                },
            },
        },
        {
            "name": "chat_rename",
            "description": (
                "Rename THIS chat session's sidebar title. Use it when the person "
                "asks you to, or when their own instructions say how sessions should "
                "be named. It renames only the session you are running in, and it is "
                "not available in a conductor mode chat or a Bot's own chat; to rename "
                "another session, use session_rename."
                "\n\n"
                "The new title is final, like a manual rename: the automatic titler "
                "stops refreshing it. The person can still rename it or choose "
                "Regenerate title. You may replace an automatic title, a Bot "
                "thread's name, or one you set earlier, but never a title someone set "
                "by hand (a sidebar rename, a "
                "channel /title, session_rename, or a name given when the session was "
                "created): that call is refused, and the person can rename it "
                "themselves or choose Regenerate title, after which you may."
                "\n\n"
                "Title rules: surrounding whitespace is stripped; it must be 1 to 200 "
                "characters on one line, with no control, text-direction or hidden "
                "characters; credential-shaped text is redacted while credential "
                "redaction is on."
                "\n\n"
                "Restrictions: refused for a turn a person did not send (cron jobs, "
                "subagents, task runs, monitor wakes, messages an app sent), a turn a "
                "channel opened, a turn another session, an app or a channel steered a "
                "message into, a channel session with no dashboard slot, a channel's "
                "own tab, a conductor mode chat, a Bot's own chat, "
                "and a scheduled-run, app-scoped, channel-linked or "
                "channel-mirrored session. Incognito and temporary sessions can rename "
                "themselves. The change applies when this turn's result is processed."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "title": {
                        "type": "string",
                        "description": "The new sidebar title, at most 200 characters.",
                    },
                },
                "required": ["title"],
            },
        },
        {
            "name": "section_marker",
            "description": (
                "Record a labelled section end in the calling chat session's "
                "transcript: a row carrying your label. The dashboard draws it "
                "only when the user turns on Show section markers."
                "\n\n"
                "Use when a session walks a list of independent items one at a "
                "time (reviewing a queue, triaging tickets) and you have just "
                "finished one. The boundary is an assertion only you hold — "
                "nothing in the transcript records where item N ended, and no "
                "reader can infer it afterwards."
                "\n\n"
                "A marker SEPARATES TURNS, not regions within a turn. It is "
                "appended at a turn boundary, normally the end of this turn, so "
                "it lands after your closing message for the item just finished "
                "and before anything for the next one. If one turn walks several "
                "items, every marker it emits clumps at that turn's end, so "
                "call this once per turn."
                "\n\n"
                "This changes only the transcript. It does not touch the "
                "model's memory: use reset_conversation for that, and the two "
                "compose — mark the section for the view, reset the conversation "
                "for the context."
                "\n\n"
                "Restrictions: dashboard chat sessions only, because the effect "
                "is a transcript row — a messaging-channel turn has no dashboard "
                "transcript to hold it. Headless producers (cron "
                "jobs, sub-agents, task runners) are refused too, and refused "
                "EVEN when the session has an open dashboard tab: such a turn can "
                "run on a user's slot and inherit a surface it did not open, and "
                "writing a structural row into a human's transcript requires that "
                "a human asked for it."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "label": {
                        "type": "string",
                        "description": (
                            "Short heading for the section that is ENDING, e.g. "
                            "the item id or name you just finished. The row "
                            'stores it as "End of section: <label>", so write '
                            "the bare id and let the row supply the direction — "
                            'do not write "End of" yourself. Max 120 chars. Omit '
                            'to write a generic "End of section" row instead.'
                        ),
                    },
                },
            },
        },
        {
            "name": "suggest_followup",
            "description": (
                "Offer the user up to 3 follow-up items as a card below the chat "
                "composer in the CURRENT dashboard session. Each item shows a title, "
                "a description and the first three lines of your prompt, with a "
                "'Show prompt' toggle for the rest, and three buttons: 'Start in a "
                "separate copy' (creates a git worktree off origin/HEAD, or the "
                "project's current HEAD when that does not resolve, opens a new chat "
                "session scoped to it, and pre-fills its composer with your prompt), "
                "'Add to this session' (pre-fills this session's composer with your "
                "prompt), and 'Skip'. Both non-skip buttons PRE-FILL a composer and "
                "the user still presses send, so nothing runs without their consent. "
                "Only when the user has turned on 'Send follow-ups with one click' in "
                "Settings does Start SEND your prompt as the new session's first "
                "message instead, so one click starts a turn that runs it in the "
                "background while the user stays in this session; the "
                "button then reads 'Run in a separate copy' ('Run in new chat'). "
                "When the session has no project directory, or its project directory "
                "is not a git repository (or is only a folder inside a repository "
                "rooted higher up), the first button is 'Start in new chat' "
                "instead: it opens a new chat session in the same project directory "
                "and sidebar folder, with no worktree and no git call, and hands it "
                "your prompt the same way; 'Add to this session' always works."
                "\n\n"
                "Call this at the END of a turn when you have finished the requested "
                "work and see concrete next steps worth doing. Do NOT call it to ask a "
                "clarifying question you need answered to continue (just ask), and do "
                "not call it every turn — silence is the correct default when there is "
                "no substantive follow-up."
                "\n\n"
                "The 'prompt' field is the real payload: write a COMPLETE, standalone "
                "handoff instruction for the next agent, which may have none of this "
                "session's context. Name the files, paths, constraints, and acceptance "
                "criteria explicitly. Start may send it verbatim, so write it to be "
                "safe to run as written. 'title'/'description' are only the human-facing "
                "label. Prefer 'branch' + the worktree route for work that should not "
                "share this session's working tree."
                "\n\n"
                "Restrictions: dashboard sessions only, AND only a turn a person "
                "sent. Slack has no card surface; cron, sub-agent, and task-runner "
                "turns are rejected even when they ride a user's slot with an open "
                "dashboard tab, because only a human-sent turn may post a card. One "
                "card at a time per slot: a new call replaces any card the user has "
                "not yet acted on."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "items": {
                        "type": "array",
                        "maxItems": 3,
                        "description": (
                            "Follow-up suggestions, most valuable first. Keep all items' "
                            f"text together under about {_FOLLOWUP_CARD_BUDGET_CHARS:,} "
                            "characters, counting each non-ASCII code point as six (twelve "
                            "past U+FFFF, as most emoji are; a combined emoji is several) and a "
                            "quote, backslash, tab or line break as two: the card "
                            "returns inside this tool's result, capped at "
                            f"{MAX_DIRECTIVE_CHARS:,} encoded characters. A longer card is "
                            "refused and nothing is shown, so put a long handoff in a file "
                            "and point the prompt at it."
                        ),
                        "items": {
                            "type": "object",
                            "properties": {
                                "title": {
                                    "type": "string",
                                    "description": (
                                        "Short imperative label, e.g. "
                                        "'Add rate limiting to the upload endpoint'."
                                    ),
                                },
                                "description": {
                                    "type": "string",
                                    "description": (
                                        "One or two sentences on what this does and why "
                                        "it is worth doing. Shown under the title."
                                    ),
                                },
                                "prompt": {
                                    "type": "string",
                                    "description": (
                                        "The expanded, self-contained instruction handed "
                                        "to the next agent. Assume no shared context."
                                    ),
                                },
                                "branch": {
                                    "type": "string",
                                    "description": (
                                        "Optional git branch name for the worktree route "
                                        "(e.g. 'feat/upload-rate-limit'). Derived from the "
                                        "title when omitted."
                                    ),
                                },
                            },
                            "required": ["title", "description", "prompt"],
                        },
                    },
                },
                "required": ["items"],
            },
        },
    ]
