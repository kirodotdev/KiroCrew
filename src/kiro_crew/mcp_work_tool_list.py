"""The tool catalogue of the ``kirocrew-work`` MCP server, and the server's declaration.

What ``tools/list`` returns and what ``initialize`` says about the server. Nothing here
imports a tool handler: an agent engine holds a session's first prompt until every MCP
server has listed its tools, so this is all the server loads before it answers
(``kiro_crew.mcp_shared_listing``), and what the gateway relays for it
(``kiro_crew.mcp_listing_relay``). The handlers stay in ``kiro_crew.mcp_work``, which
reads every name here as its own.
"""

from __future__ import annotations

import copy
from typing import Any

from kiro_crew import work_preview
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.mcp_shared_listing import StdioServer
from kiro_crew.work_vocab import (
    ACCEPTANCE_SHAPES,
    WORK_ASK_LABEL_CHARS,
    WORK_ASK_MAX_OPTIONS,
    WORK_ASK_OUTCOME_CHARS,
    WORK_ASK_WHAT_CHARS,
    WORK_ASK_WHY_CHARS,
    WORK_CONDUCTOR_RETIRE_REASONS,
    worker_statuses,
)

SERVER_NAME = "kirocrew-work"
SERVER_VERSION = "1.0.0"


#: What ``work_report``'s description says about ``reply`` while
#: ``work_ledger.remote_dispatch`` is on. With it off the description is unchanged.
_REPLY_WAKES = "'blocked', 'question', 'reply' and 'done' wake it"
_REPLY_SENTENCE = (
    " 'reply' answers a follow-up the conductor sent you: it wakes the conductor, "
    "needs no evidence and claims nothing finished."
)


#: The runtime fabric's arguments, by tool. Off, each tool lists as main's: these are
#: left out, each description is main's (on, the trunk's, ``fabric_texts``), and ``concurrency_cap``
#: keeps the store's own bound (``work_ledger_records.MAX_GOAL_CONCURRENCY_CAP``; on,
#: ``FABRIC_MAX_GOAL_CONCURRENCY_CAP``: both pinned by ``test_work_ledger_tools``).
_FABRIC_ARGS = {
    "work_ledger_read": ("summary", "limit", "after"),
    "accept_eval": ("settle", "close_workers"),
}


def _with_fabric(tools: list[dict[str, Any]], on: bool) -> list[dict[str, Any]]:
    """*tools* as the runtime fabric's switch says (:data:`_FABRIC_ARGS`)."""
    for tool in tools:
        props = tool["inputSchema"]["properties"]
        if not on:
            for name in _FABRIC_ARGS.get(tool["name"], ()):
                props.pop(name, None)
            continue
        # The trunk's texts, by the one chooser the model-facing texts use. Imported on,
        # so an off list loads no more than main's.
        from kiro_crew import fabric_texts

        for k, d in [("", tool), *((f".{a}", p) for a, p in props.items() if "description" in p)]:
            d["description"] = fabric_texts.text(f"desc:{tool['name']}{k}", d["description"])
        if "concurrency_cap" in props:
            cap = props["concurrency_cap"]
            cap["maximum"] = 1_000_000
            cap["description"] = cap["description"].replace(
                "default 32, the store's own bound.", "default none.", 1
            )
    return tools


def _tool_definitions(remote_dispatch: bool = False) -> list[dict[str, Any]]:
    """The tool surface this server advertises.

    *remote_dispatch* is ``work_ledger.remote_dispatch``: on, ``work_report`` also
    offers ``reply``; off (the default), every definition is the one from before it.
    """
    tools = _base_tool_definitions()
    if remote_dispatch:
        report = next(t for t in tools if t["name"] == "work_report")
        status = report["inputSchema"]["properties"]["status"]
        status["enum"] = list(worker_statuses(True))
        status["description"] = "Where the work stands, in one of five values."
        report["description"] = (
            report["description"]
            .replace("'blocked', 'question' and 'done' wake it", _REPLY_WAKES, 1)
            .replace(" Write facts and pointers", _REPLY_SENTENCE + " Write facts and pointers", 1)
        )
    return tools


def _base_tool_definitions() -> list[dict[str, Any]]:
    """The tool surface with the remote-dispatch preview off, and the runtime fabric's
    part as its switch says, read per call (:func:`_with_fabric`)."""
    tools = _ledger_tool_definitions() + copy.deepcopy(_CHECK_TOOL_DEFINITIONS)
    return _with_fabric(tools, runtime_fabric_on())


def _ledger_tool_definitions() -> list[dict[str, Any]]:
    """The worker and conductor ledger tools."""
    return [
        {
            "name": "work_brief",
            "description": (
                "Read the ONE work item this session was dispatched for: its title, its "
                "acceptance condition, the round it belongs to, the conductor's latest "
                "decision, your own last reported status, and your session_key. Call it "
                "before starting work and treat title + acceptance as the definition of "
                "done. Takes no arguments — which item you are bound to is resolved from "
                "your own session, not supplied. It does not return the conductor's goal "
                "or any sibling item: you have neither. Answers 'not_bound' when no item "
                "is bound to this session: the message you were given is then your whole "
                "task."
            ),
            "inputSchema": {"type": "object", "properties": {}},
        },
        {
            "name": "work_report",
            "description": (
                "Report your status against your own work item, as data the conductor "
                "reads without interpreting it. Call it at each real milestone rather "
                "than on a timer. 'progress' is informational; 'blocked' means an "
                "external dependency stopped the work; 'question' means the conductor's "
                "own decision is needed (the two differ by who must act). THIS IS THE "
                "ONLY THING THAT WAKES YOUR CONDUCTOR: 'blocked', 'question' and 'done' "
                "wake it, 'progress' does not, and a turn that ends without a report "
                "wakes nobody — so before you stop, say why you stopped. A pause on "
                "something outside your conductor (CI, a time, another PR, a person) is "
                "a 'progress' report: it records where you stopped and spends your "
                "conductor no turn. When that pause lasts "
                "until a known time, set wake_at to it: the item is not flagged stale "
                "before then; a wait longer than a day is a 'blocked' report. A finished "
                "step whose next step is your conductor's own command is a 'done' report "
                "naming what the step produced in artifacts; report 'progress' again "
                "when the next step arrives. On 'blocked' "
                "or 'question', set reason when only a person can move it: 'approval' "
                "when a tool approval timed out or is waiting, 'needs_human' only for "
                "an ask case (a)-(e) in your CRITICAL RULES; leave "
                "it unset for a build or service. A choice you can recommend is "
                "'question' without needs_human, naming your recommendation and why. A "
                "ledger whose open items all wait on a person holds the conductor's "
                "patrol until something changes. 'done' claims "
                "the acceptance condition is met — put the evidence in artifacts and any "
                "pull-request number in pr. A 'done' with neither is refused "
                "done_without_evidence; a check that could not run is still recorded "
                "as an artifact that says so. A 'done' is a claim the conductor verifies, "
                "never an acceptance: nothing here can write a verdict. Write facts and "
                "pointers to what you produced, not requests. Send this call alone, in "
                "a step after the calls that prove what it reports have returned. "
                "Which item this lands on "
                "is resolved from your own session — there is no item parameter."
                " The whole report must fit one 64 KB crew-log line as JSON (a non-ASCII "
                "character can cost twelve bytes) or it is refused work_entry_too_large; "
                "keep it to what a reader needs. An item whose committed acceptance is "
                "itself wider than a line is refused work_item_too_large: no shorter "
                "report cures it, only the conductor's accept."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "status": {
                        "type": "string",
                        "enum": list(worker_statuses(False)),
                        "description": "Where the work stands, in one of four values.",
                    },
                    "summary": {
                        "type": "string",
                        "description": (
                            "Your own account of where the work is, <= 500 chars. Facts "
                            "and artifact pointers. A longer one is accepted and cut to "
                            "the cap, not refused: the stored value and the reply both "
                            "say how much was dropped, so write it to fit."
                        ),
                    },
                    "artifacts": {
                        "type": "object",
                        "description": (
                            "String->string pointers to what you produced (pr, commit, "
                            "branch, paths). <= 16 keys, key <= 64, value <= 512."
                        ),
                    },
                    "pr": {
                        "type": "integer",
                        "description": (
                            "A pull-request number you produced. A CLAIM only: the "
                            "conductor promotes it into the acceptance bar explicitly, "
                            "so naming a number does not move your own bar."
                        ),
                    },
                    "reason": {
                        "type": "string",
                        "enum": ["approval", "needs_human"],
                        "description": (
                            "On 'blocked' or 'question': the person this waits on. Refused "
                            "with 'progress' or 'done'. Each report replaces it."
                        ),
                    },
                    "wake_at": {
                        "type": "string",
                        "description": (
                            "On 'progress': when you will resume, an ISO-8601 time with a "
                            "zone, ahead of now by at most 24 hours. Refused with any other "
                            "status. Each report replaces it."
                        ),
                    },
                    "discussion": {
                        "type": "object",
                        "description": (
                            "Only when hosting a discussion: its whole state for the "
                            "Board; fields and caps in docs/work-ledger.md."
                        ),
                    },
                },
                "required": ["status", "summary"],
            },
        },
        {
            "name": "work_ledger_read",
            "description": (
                "Read the work ledger this conductor session owns: the conductor "
                "record, every item with all its fields, each item's derived 'orphaned', "
                "'stale', 'acceptance_concrete', 'unpatrolled', 'pending_overdue' and "
                "'report_undelivered' flags, the newest events per item, and "
                "a ready-to-pipe 'accept_batch' document for the goal-conductor skill's "
                "accept_eval.py. The ledger is your own. With no arguments that is the "
                "whole board, each item with its last 20 events; every argument NARROWS "
                "it. compact=true is the cheap patrol read: per item only item_id, title, "
                "state, created_at, status, reason, summary, decision, verdict, pr, worker_session_key, "
                "last_report_at and the six flags — no events, acceptance or "
                "accept_batch. item_id=<id> reads one item in full; state= and since= "
                "select rows (accept_batch is always the whole board); events=<n> "
                "shortens the tails. A reply over the tool-result budget is trimmed to "
                "valid JSON with truncated=true: event tails emptied, then oversized "
                "acceptances elided, then rows dropped (closed first, then open "
                "oldest-created; the newest open item is kept), each step named in "
                "dropped_events_for / elided_acceptance_for / omitted_items. accept_batch "
                "is built from each item's acceptance ALONE and deliberately ignores a "
                "worker's claimed pr, so a worker cannot point your bar at someone else's "
                "green pull request. It also leaves out every terminal item, and any "
                "item whose bar is not concrete yet — an unknown kind, or a placeholder ('TBD', blank) or wrong type in a "
                "field the evaluator reads for that kind, such as a pr_checks pr that is "
                "not a positive integer — because accept_eval.py can only answer 'error' "
                "to those; a placeholder in a field it never reads costs an item nothing. "
                "For an open item, its 'acceptance_concrete' flag is why it is missing, and an "
                "'accept' write puts it back. Each entry carries that item's status so you can "
                "apply your own 'done only' filter without a second lookup; the batch is "
                "not filtered for you. An item is stale only when it has gone quiet AND "
                "its session is not running AND its last report still left the move with "
                "the worker, so a worker in a long build is never flagged and neither is "
                "a 'done' item waiting on you — though a 'done' item you ruled "
                "verdict=fail on and left open counts again, since that hands the retry "
                "back to the worker. A worker session that has closed after at least one "
                "report counts as quiet at once, without waiting out the window. "
                "An item is pending_overdue once its acceptance has read 'pending' for "
                "24 hours on end (never for a human_approval bar): the first time, write "
                "its bar again with action=accept, which starts a fresh run, and say so; "
                "the second time, close it abandoned. report_undelivered is {tool, at} while the worker's "
                "last work_report or work_brief call failed before reaching the ledger "
                "(the harness could not deliver it) and no work tool call has got through since: the "
                "worker tried to report, so check its session_status and pull request "
                "and tell the person it couldn't send its report, rather than calling it "
                "stalled. Answers 'no_ledger' when this session owns "
                "none yet."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "events": {
                        "type": "integer",
                        "minimum": 0,
                        "maximum": 20,
                        "description": "Newest events per item (default and max 20).",
                    },
                    "item_id": {
                        "type": "string",
                        "description": "Return only this item (it_<8 hex>).",
                    },
                    "state": {
                        "type": "string",
                        "enum": ["open", "accepted", "rejected", "abandoned"],
                        "description": "Return only items in this state.",
                    },
                    "since": {
                        "type": "string",
                        "description": (
                            "ISO-8601 stamp; only items created, reported on or closed "
                            "at or after it."
                        ),
                    },
                    "compact": {
                        "type": "boolean",
                        "description": (
                            "Status columns and the orphaned / stale / "
                            "acceptance_concrete / unpatrolled / pending_overdue / "
                            "report_undelivered flags "
                            "only — no events, acceptance or accept_batch."
                        ),
                    },
                    "summary": {
                        "type": "boolean",
                        "description": (
                            "Counts for the whole board and one page of the open items "
                            "that need you. The patrol read for a board of any size."
                        ),
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 200,
                        "description": "With summary=true: rows per page (default 50).",
                    },
                    "after": {
                        "type": "string",
                        "description": "With summary=true: the next_after of the page before.",
                    },
                },
            },
        },
        {
            "name": "work_ledger_rebuild",
            "description": (
                "Rebuild the work ledger this conductor session owns from the crew log: "
                "every accepted write was recorded there, so the ledger files are a cache "
                "of that record. Rewrites the conductor record, every item and its events "
                "from the crew log and removes any item file the record does not know. Use "
                "it when the ledger reads as damaged or missing. Takes no arguments -- the "
                "ledger is your own. Refuses when the crew log is off."
            ),
            "inputSchema": {"type": "object", "properties": {}},
        },
        {
            "name": "work_ask_record",
            "description": (
                "Record, in the same turn you relay an item's question to the person, "
                "what the item needs from them (what), why only they can move it (why), "
                "each option with what choosing it leads to (options, the same labels "
                "as your [OPTIONS:] row), and the label you recommend with its reason "
                "(pick, pick_why). The person's welcome shows it as written; a later "
                "write replaces it, and decide or close clears it. Caps refuse rather "
                "than truncate, naming the field."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "item_id": {"type": "string", "description": "The item's it_<8 hex> id."},
                    "what": {"type": "string", "maxLength": WORK_ASK_WHAT_CHARS},
                    "why": {"type": "string", "maxLength": WORK_ASK_WHY_CHARS},
                    "options": {
                        "type": "array",
                        "maxItems": WORK_ASK_MAX_OPTIONS,
                        "items": {
                            "type": "object",
                            "properties": {
                                "label": {"type": "string", "maxLength": WORK_ASK_LABEL_CHARS},
                                "outcome": {
                                    "type": "string",
                                    "maxLength": WORK_ASK_OUTCOME_CHARS,
                                },
                            },
                            "required": ["label"],
                        },
                    },
                    "pick": {"type": "string", "maxLength": WORK_ASK_LABEL_CHARS},
                    "pick_why": {"type": "string", "maxLength": WORK_ASK_OUTCOME_CHARS},
                },
                "required": ["item_id", "what", "why", "options"],
            },
        },
        {
            "name": "work_ledger_record",
            "description": (
                "Write one conductor-owned field set on your own ledger. Send this call "
                "alone, in a step after the calls that prove what it records have "
                "returned. One action per "
                "call, because the field sets are disjoint: 'goal' sets the goal and "
                "round (and opens the ledger); 'create' mints an item from title + "
                "acceptance; 'bind' attaches a worker session key to an item — do this "
                "BEFORE seeding that session, so the worker never starts unbound. A "
                "session holds one OPEN item at a time: binding a session whose item is "
                "still open is refused worker_already_dispatched, while a session whose "
                "items are all closed can be bound to a new one, and its work_brief and "
                "work_report then resolve to that new item. When "
                "your session has no active loop (none, or one the system stopped), a "
                "bind also arms a default work-ledger patrol on it; a loop a person "
                "stopped is kept. The reply always ends 'patrol=<armed|existing|"
                "refused|unsupported> (<reason>)', plus what to do when none runs; your "
                "own monitor_start replaces that default; "
                "'decide' records what you decided and why (the one field a worker reads "
                "as an instruction); 'verdict' records accept_eval's verdict and the "
                "fail count; 'accept' promotes a worker's claimed pr into the item's "
                "acceptance once you have checked it; 'close' stamps a terminal state, "
                "and when the item's worker session is still open the reply warns that "
                "its report channel is now cut (bind a new item to it to restore it). "
                "A close that carries verdict records it first, then closes: settle "
                "a pass with action=close state=accepted verdict=pass. If the verdict "
                "write is refused the item stays open. 'retire' frees your crew-bound item "
                "for another crew; owner-sent turns only. "
                "Caps refuse rather than truncate, naming the field. A write that does "
                "not fit one 64 KB crew-log line as JSON (non-ASCII counts up to twelve "
                "bytes) is refused work_entry_too_large. An older item whose acceptance "
                "is wider than a line is refused work_item_too_large until an accept "
                "with a smaller acceptance records it whole."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": [
                            "create",
                            "bind",
                            "decide",
                            "verdict",
                            "close",
                            "goal",
                            "accept",
                            "retire",
                        ],
                        "description": "Which write to perform.",
                    },
                    "item_id": {
                        "type": "string",
                        "description": (
                            "The server-minted it_<8 hex> id from a create, for every "
                            "action but create and goal."
                        ),
                    },
                    "title": {
                        "type": "string",
                        "description": "create: what the item is, <= 200 chars.",
                    },
                    "acceptance": {
                        "type": "object",
                        "description": (
                            "create / accept: the condition object accept_eval judges, "
                            "stored verbatim. " + ACCEPTANCE_SHAPES
                        ),
                    },
                    "worker_session_key": {
                        "type": "string",
                        "description": "bind: the worker session's key from session_create.",
                    },
                    "decision": {
                        "type": "string",
                        "description": (
                            "decide / close: what you decided and why, <= 2000 chars. The "
                            "worker reads this as an instruction."
                        ),
                    },
                    "verdict": {
                        "type": "string",
                        "enum": ["pass", "fail", "pending", "refused", "error"],
                        "description": ("verdict, or close: accept_eval's own five-value answer."),
                    },
                    "state": {
                        "type": "string",
                        "enum": ["accepted", "rejected", "abandoned"],
                        "description": (
                            "close: the terminal disposition; accepted needs a pass "
                            "verdict recorded first."
                        ),
                    },
                    "goal": {
                        "type": "string",
                        "description": "goal: the goal this ledger serves, <= 2000 chars.",
                    },
                    "round": {
                        "type": "integer",
                        "description": "goal / decide / create: the patrol round counter.",
                    },
                    "fails": {
                        "type": "integer",
                        "description": (
                            "verdict, or a close with verdict: acceptance attempts "
                            "that came back fail."
                        ),
                    },
                    "concurrency_cap": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 32,
                        "description": (
                            "goal: a bound the user set on how many items this goal "
                            "may hold open at once; default 32, the store's own bound. "
                            "A create past it is refused goal_concurrency_cap_reached: "
                            "wait for an item to land, never ask to raise it."
                        ),
                    },
                    "new_goal": {
                        "type": "boolean",
                        "description": (
                            "goal: true only when the user gave a NEW goal; starts its "
                            "item count again. Needs `goal`. Rewording keeps the count."
                        ),
                    },
                    "reason": {"type": "string", "enum": list(WORK_CONDUCTOR_RETIRE_REASONS)},
                    "pending_wake_at": {
                        "type": "string",
                        "description": (
                            "verdict=pending only: when to recheck, an ISO-8601 time with "
                            "a zone, in the future and at most 24 hours ahead. Your patrol "
                            "wakes you once at its first tick at or after it while the item "
                            "is still done and pending. Every verdict replaces it."
                        ),
                    },
                },
                "required": ["action"],
            },
        },
    ]


#: The fixed check's definition, appended after the ledger tools.
_CHECK_TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "accept_eval",
        "description": (
            "Run the goal-conductor acceptance evaluator (scripts/accept_eval.py) and "
            "return its results JSON: one {id, verdict, evidence} per item, verdict "
            "pass|fail|pending|refused|error. Call it with NO arguments to check "
            "every item on your own ledger whose worker reported done, or with "
            "item_id for one of them: it reads each bar itself, so you need no "
            "work_ledger_read first and copy no document. An item that is not "
            "done is never evaluated. A done item it cannot judge is listed under "
            "'skipped' with the reason. Each answer read from the ledger also "
            "carries what that read would show: 'reported' (the worker's own "
            "summary and claimed pr, a claim, never the bar), 'fails' so far, "
            "'worker_session_key', 'pending_overdue' with your 'decision' when "
            "set, and the stored 'acceptance' of an overdue item or of a bar that is "
            "not concrete. To evaluate a document of your own instead, pass "
            "accept_batch entries as items, after keeping only the entries whose "
            "status is done. Same "
            "kinds and refusals as the script: pr_checks, pr_merged, file, "
            "human_approval, edition_check, git_commit; a 'cmd' kind is refused. No argument "
            "names a command or a path to run. Read-only: settle a pass with "
            "work_ledger_record action=close state=accepted verdict=pass, and record "
            "any other answer with action=verdict, in a later step."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "items": {
                    "type": "array",
                    "maxItems": 256,
                    "items": {"type": "object"},
                    "description": (
                        "Only to evaluate a document of your own: accept_batch "
                        'items, [{"id": "it_...", "accept": '
                        '{"kind": "pr_checks", "pr": 123, "repo": "owner/name"}, '
                        '"status": "done"}].'
                    ),
                },
                "item_id": {
                    "type": "string",
                    "description": ("Without items: check only this ledger item (it_<8 hex>)."),
                },
                "settle": {
                    "type": "boolean",
                    "description": (
                        "Ledger only: record each verdict, close each pass accepted and "
                        "count a fail in fails."
                    ),
                },
                "close_workers": {
                    "type": "boolean",
                    "description": (
                        "With settle: also close each accepted item's worker chat. Off "
                        "for a worker you will bind to its next step."
                    ),
                },
            },
        },
    },
]


def _list_tools() -> list[dict[str, Any]]:
    """The tool surface, unconditionally.

    Reaching this process at all means an agent spec referenced this server, so
    the assignment already happened. What a caller may DO with a tool is decided
    by what it resolves to at call time, not by hiding half the list: a
    second-level conductor legitimately reaches all five, and a list that varied
    by identity would make a worker's missing conductor tools look like a broken
    install rather than a refusal it can read.
    """
    return _tool_definitions(work_preview.remote_dispatch())


def _redeem_pickup() -> None:
    """Redeem an enforced harness's one-time pickup, when this process carries one.

    As ``kirocrew-cron`` does (``mcp_cron_tool_list._redeem_pickup``): such a harness
    withholds the gateway secret, so without it every work tool is refused, and the
    listing already reads this session's tool policy from the gateway.
    """
    from kiro_crew.agent_ipc_client import redeem_server_pickup

    redeem_server_pickup()


#: The server as ``initialize`` describes it. ``kiro_crew.mcp_work.run_mcp_server``
#: passes the loop these same values, so the answers written before the handlers load
#: and the ones the loop writes after cannot differ.
SERVER = StdioServer(
    name=SERVER_NAME,
    version=SERVER_VERSION,
    list_tools=_list_tools,
    advertise_caller_identity=True,
    # One process serves every session's ledger calls: each runs off the tool
    # thread (``mcp_shared_calls.OnStepPool``).
    reports_inflight=True,
    offload_calls=True,
    before_first_request=_redeem_pickup,
)
