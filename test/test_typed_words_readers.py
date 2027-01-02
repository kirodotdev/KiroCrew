"""Every server-side reader that takes a turn's text as the person's typed words is listed.

A turn's text is the person's own words, or text they did not type: a launch, a
Dashboard card's reply, a gateway prompt. ``_text_injected`` marks the second kind
(``TEXT_INJECTED_META_KEY`` on a row or queue entry, ``text_injected`` on a
delivery call). A few signals say a turn's text is the person's: its typed form
(``user_typed_message``, ``user_typed_len``), what the person asked without the
runner's prepends (``_jev_route_text``), the runner's word that the message is
typed (``_message_is_typed``), the hand-over to a KAS session's MCP sign-in
trigger (``note_user_message``), the linked-thread echo's allowlist
(``_prompt_typed_in_dashboard``), a drained entry or a steer kept as typed
(``deliver_as_typed``, ``_shown_as_typed``), the prompt segment the prompt
builder upgrades (``prompt_segments.SOURCE_USER``), and the user segment a retry of
an API request carries (``_carried_user_segment``).

Each use of one of them in ``src/`` is a row here, by file and function. A use
under a check of the mark (an ``if`` test or a boolean expression that reads it)
is counted from the code; every other use is listed with the reason it needs no
check. A new reader, or one that loses its check, fails until it is listed. The
counts say only that a check is there: the tests beside each fix say what it does
(``test_launch_text_as_context.py``, ``test_chat_runner_mcp_sign_in_ask.py``,
``test_slack_shared_turn_owner_data.py``, ``test_steer_supersedes_approval.py``).

Text typed in a linked channel (Slack, Telegram) is read by that channel's own
ingress, which a dashboard launch never reaches, and display redaction for the
dashboard's own reader (``queue_entry_is_user_origin``) changes no turn: neither
is listed. shortcut: a use that moves within its function, keeping that
function's counts, is not seen; keying rows by line would see it, at the cost of
an edit here for every unrelated line shift.
"""

from __future__ import annotations

import ast
from collections import Counter
from pathlib import Path
from typing import NamedTuple

SRC = Path(__file__).resolve().parent.parent / "src"

SIGNALS = frozenset(
    {
        "user_typed_message",
        "user_typed_len",
        "_jev_route_text",
        "_message_is_typed",
        "note_user_message",
        "_prompt_typed_in_dashboard",
        "deliver_as_typed",
        "_shown_as_typed",
        "_carried_user_segment",
    }
)
#: ``SOURCE_USER`` counts only as ``kiro_crew.prompt_segments``'s: a config module has its own.
SEGMENT_SIGNAL = "SOURCE_USER"
SEGMENTS_MODULE = "prompt_segments"
MARKS = frozenset({"_text_injected", "text_injected", "TEXT_INJECTED_META_KEY"})


class Reader(NamedTuple):
    uses: dict[str, int]
    gated: int
    reason: str = ""


_EVERY_USE_GATED = "every use sits under the mark check, so a turn marked injected skips it"
_PUT_BACK = "carries the flag to a sign-in put-back, whose entry keeps the turn's mark"
_CARRIES_THE_SEGMENT = (
    "carries an API request's last user message to its retry, whose one reader is "
    "`_turn_dispatch_prep`; it grants nothing"
)

READERS: dict[str, Reader] = {
    "src/kiro_crew/acp/prompt_blocks.py::_user_spans": Reader(
        {"SOURCE_USER": 1},
        0,
        "the picture upgrade reads the user segments, and `_segment_user_span` leaves a "
        "turn marked injected none",
    ),
    "src/kiro_crew/apps/chat_slot_sdk.py::ChatSlotSDK.send": Reader(
        {"_message_is_typed": 1},
        0,
        "an app chat's send passes whether its own composer was typed in; the turn is the "
        "app's (`_turn_actor`), which the sign-in gate already refuses",
    ),
    "src/kiro_crew/cli_chat_spec_hooks.py::start": Reader(
        {"SOURCE_USER": 1},
        0,
        "writes the user segment of the CLI chat's own typed prompt; no dashboard turn",
    ),
    "src/kiro_crew/dashboard/chat_delivery.py::steer_into_running_turn": Reader(
        {"_shown_as_typed": 3},
        1,
        "the other two pick the row's display form for the dashboard's own reader; the "
        "approval rejection is gated",
    ),
    "src/kiro_crew/dashboard/chat_regenerate.py::api_chat_slot_regenerate": Reader(
        {"_carried_user_segment": 1, "_message_is_typed": 1},
        1,
        "passes False: a regenerate re-sends a stored row and hands nothing over; it "
        "also carries an API request's last user message from that row, only for a "
        "row marked injected",
    ),
    "src/kiro_crew/dashboard/chat_runner.py::_run_chat": Reader(
        {
            "_carried_user_segment": 2,
            "_message_is_typed": 3,
            "note_user_message": 1,
            "user_typed_message": 1,
        },
        3,
        "the sign-in hand-over is gated; the other two hand the flag to the turn, and "
        "it hands the turn the user segment a retry of an API request carries",
    ),
    "src/kiro_crew/dashboard/chat_runner.py::_sent_text_names_a_picture": Reader(
        {"SOURCE_USER": 1},
        0,
        "reads the user segments `_segment_user_span` made, and a turn marked injected " "has none",
    ),
    "src/kiro_crew/dashboard/chat_turn/prompt_assembly.py::_turn_build_prompt": Reader(
        {"SOURCE_USER": 1, "_jev_route_text": 2, "user_typed_len": 2, "user_typed_message": 1},
        0,
        "the typed span the context build marks as the user segment, which "
        "`_segment_user_span` replaces for a turn marked injected, narrowed to the one "
        "user segment of a message its producer marked as partly context, the memory "
        "recall query, and the skill triggers, which pre-load the skills the turn's ask "
        "names: a launch's text is its ask, and a skill asks the person for nothing",
    ),
    "src/kiro_crew/dashboard/chat_turn/prompt_assembly.py::_turn_reply_language": Reader(
        {"SOURCE_USER": 1, "user_typed_message": 1},
        2,
        "judges the chat's reply language under Auto from the person's own words; a "
        "turn marked injected is not judged",
    ),
    "src/kiro_crew/dashboard/chat_turn/prompt_mentions.py::_context_but_typed_words": Reader(
        {"SOURCE_USER": 2},
        0,
        "splits a mention's expansion into the body as injected context and the words "
        "typed beside it as the user segment; it reads the user segment only to keep "
        "those typed words the person's, so it narrows toward context and grants nothing",
    ),
    "src/kiro_crew/dashboard/chat_turn/prompt_mentions.py::_resolve_prompt_mention": Reader(
        {"SOURCE_USER": 1},
        0,
        "labels a package prompt's body as injected context and the words typed beside "
        "the mention as the user segment, so the body is never the person's; it grants "
        "nothing",
    ),
    "src/kiro_crew/dashboard/chat_turn/queue_drain.py::_start_next_queued_turn": Reader(
        {"_carried_user_segment": 1, "deliver_as_typed": 6},
        1,
        "redacts an entry a producer queued (cron, sub-agent, MCP app, peer); a launch is "
        "the owner's own send, sent as it is on its run arm too, and the drain marks its "
        "turn injected; it also redacts the retained words typed beside a mention, and "
        "the user segment a retry of an API request carries, on such a non-typed retry "
        "the same way as the replayed text, so a credential the person typed is rewritten "
        "before either is read",
    ),
    "src/kiro_crew/dashboard/turn_own_words.py::own_words": Reader(
        {"SOURCE_USER": 1, "_message_is_typed": 1, "user_typed_message": 1},
        0,
        "picks the words the reply-language line may trust; it returns nothing for a turn "
        "marked injected before it reads any text, and it grants nothing",
    ),
    "src/kiro_crew/dashboard/turn_own_words.py::asked_words": Reader(
        {"SOURCE_USER": 1, "_message_is_typed": 1, "user_typed_message": 1},
        0,
        "picks the words the check of Approve for me reads as the person's request; it "
        "returns nothing for a turn marked injected before it reads any text",
    ),
    "src/kiro_crew/dashboard/turn_own_words.py::with_asked_words": Reader(
        {"SOURCE_USER": 1},
        0,
        "puts the words `asked_words` gave (none for a turn marked injected) on the prompt, "
        "only when a user segment holds them",
    ),
    "src/kiro_crew/dashboard/turn_own_words.py::_typed_for_check": Reader(
        {"SOURCE_USER": 1},
        0,
        "measures the text that is not the person's, to hold back a yes of Approve for me; "
        "it grants nothing",
    ),
    "src/kiro_crew/dashboard/desktop_run.py::_person_asked": Reader(
        {"_message_is_typed": 1},
        1,
        _EVERY_USE_GATED,
    ),
    "src/kiro_crew/dashboard/chat_turn/slash_commands.py::_turn_slash_gate": Reader(
        {"SOURCE_USER": 1, "_message_is_typed": 2},
        0,
        "captures the words typed beside a mention in a `/prompts get` expansion to hand "
        "them to the nested turn as the person's while the package body is context, and "
        "carries the typed flag to a sign-in put-back whose entry keeps the turn's mark; "
        "neither grants anything",
    ),
    "src/kiro_crew/dashboard/chat_turn/recipient.py::_mirror_echo_owed": Reader(
        {"_prompt_typed_in_dashboard": 1},
        0,
        "whether the linked thread still owes the prompt's echo, which quotes what the "
        "dashboard sent as sent from Kiro Crew; it grants nothing",
    ),
    "src/kiro_crew/dashboard/chat_turn/turn_admission.py::_turn_admit": Reader(
        {"SOURCE_USER": 2, "user_typed_len": 1, "user_typed_message": 3},
        0,
        "records the typed form before expansion, the session log's accepted body "
        "on a refused expansion, the early recall embed of a segmented message's "
        "user segment, which only warms a cache, and the words typed beside an "
        "@mention taken from the expansion's user segment, so a package prompt body "
        "goes out as context while those words stay the person's; the log names the "
        "actor apart",
    ),
    "src/kiro_crew/dashboard/chat_turn/turn_dispatch_gates.py::_turn_dispatch_gates": Reader(
        {
            "_jev_route_text": 3,
            "_prompt_typed_in_dashboard": 2,
            "user_typed_len": 2,
            "user_typed_message": 2,
        },
        0,
        "the session log's accepted body, the Context tab's count, the linked thread's "
        "echo of what the dashboard sent, the code channel's note of the ask, and the "
        "model route, which sizes how hard the ask is; none grants anything",
    ),
    "src/kiro_crew/dashboard/chat_turn/turn_dispatch_gates.py::_turn_dispatch_prep": Reader(
        {"SOURCE_USER": 1, "_carried_user_segment": 2, "_jev_route_text": 1},
        0,
        "records the ask before the runner's prepends, and reads an API request's "
        "last user message (its one user segment, or the segment its retry carries) "
        "as that ask and as the only text a `$skill` token expands from, while a "
        "package `@prompt` is read whole; that narrows what it reads, so it grants "
        "nothing; the ask's readers are listed here",
    ),
    "src/kiro_crew/dashboard/chat_turn/recovery.py::_requeue_auth_retry": Reader(
        {"_message_is_typed": 1}, 0, _PUT_BACK
    ),
    "src/kiro_crew/dashboard/chat_turn/turn_failures.py::_on_auth_required": Reader(
        {"_message_is_typed": 2}, 0, _PUT_BACK
    ),
    "src/kiro_crew/dashboard/chat_turn/turn_settle.py::_refusal_echo_texts": Reader(
        {"user_typed_message": 2},
        0,
        "compares the person's message with the final reply only to skip an echo in "
        "a shadow log; it grants nothing",
    ),
    "src/kiro_crew/dashboard/chat_turn/turn_locals.py::_ChatTurn.__init__": Reader(
        {"_carried_user_segment": 1, "_message_is_typed": 1},
        0,
        f"{_PUT_BACK}; it also {_CARRIES_THE_SEGMENT}",
    ),
    "src/kiro_crew/dashboard/chat_turn/turn_ledgers.py::_user_segment_to_carry": Reader(
        {"_carried_user_segment": 2},
        0,
        "takes the one user segment of an API request's message, or the one its retry "
        "carried in, for the retry's queue entry; it " + _CARRIES_THE_SEGMENT,
    ),
    "src/kiro_crew/dashboard/chat_turn/turn_failures.py::_unsent_resend": Reader(
        {"_prompt_typed_in_dashboard": 1},
        0,
        "builds a failed turn's Resume record, which keeps the turn's mark",
    ),
    "src/kiro_crew/dashboard/crew_api_responses.py::_run": Reader(
        {"_message_is_typed": 1},
        0,
        "passes False: the prompt is composed, not typed",
    ),
    "src/kiro_crew/dashboard/crew_api_responses.py::_start_nudge": Reader(
        {"_message_is_typed": 1},
        0,
        "passes False: the retry prompt is composed, not typed",
    ),
    "src/kiro_crew/dashboard/crew_api_schedule_runs.py::_turn": Reader(
        {"_message_is_typed": 1},
        0,
        "passes False: the schedule's message is the gateway's, not typed",
    ),
    "src/kiro_crew/dashboard/crew_api_bot_wake.py::_run_turn": Reader(
        {"_message_is_typed": 1},
        0,
        "passes False: the gateway writes the wake text",
    ),
    "src/kiro_crew/dashboard/openai_compat.py::api_completions": Reader(
        {"_message_is_typed": 1},
        0,
        "passes False: the prompt is the flattened conversation, not typed",
    ),
    "src/kiro_crew/dashboard/openai_compat.py::_flatten_messages": Reader(
        {"SOURCE_USER": 1},
        0,
        "writes the segments: the request's last user message is its user segment and "
        "its history is context; the turn is still sent as not typed",
    ),
    "src/kiro_crew/image_refs.py::mask_user_literal_text": Reader(
        {"SOURCE_USER": 1},
        0,
        "masks code in the user segments, which a turn marked injected does not have",
    ),
    "src/kiro_crew/prompt_segments.py::<module>": Reader(
        {"SOURCE_USER": 1}, 0, "the module's own list of segment sources"
    ),
    "src/kiro_crew/prompt_segments.py::around": Reader(
        {"SOURCE_USER": 1},
        0,
        "writes the typed span's segment; `_segment_user_span` replaces every segment "
        "of a turn marked injected",
    ),
    "src/kiro_crew/prompt_segments.py::sole_user_segment": Reader(
        {"SOURCE_USER": 1},
        0,
        "takes an API request's last user message from its flattened prompt, which the "
        "route's row, a retry and a Resume carry for `_turn_dispatch_prep`; it grants "
        "nothing",
    ),
    "src/kiro_crew/prompt_segments.py::segments_of": Reader(
        {"SOURCE_USER": 1},
        0,
        "a plain message is one user segment; `_segment_user_span` replaces it for a "
        "turn marked injected",
    ),
    "src/kiro_crew/prompt_segments.py::text_only_except": Reader(
        {"SOURCE_USER": 3},
        0,
        "narrows a tool-less channel turn's user segments to the lines the channel "
        "staged; it adds none, so a turn marked injected still has none",
    ),
    "src/kiro_crew/slack/turn_requester.py::note_dashboard_opener": Reader(
        {"_message_is_typed": 1},
        0,
        "a turn marked injected has returned by then (`_NOT_TYPED`), or notes another person",
    ),
    "src/kiro_crew/slack/turn_requester.py::note_dashboard_turn": Reader(
        {"_message_is_typed": 1}, 1, _EVERY_USE_GATED
    ),
}


def _names_the_mark(node: ast.AST, marks: frozenset[str] = MARKS) -> bool:
    for sub in ast.walk(node):
        if isinstance(sub, ast.Name) and sub.id in marks:
            return True
        if isinstance(sub, ast.Attribute) and sub.attr in marks:
            return True
        if isinstance(sub, ast.keyword) and sub.arg in marks:
            return True
        if isinstance(sub, ast.Constant) and sub.value in marks:
            return True
    return False


_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda, ast.Module)


def _under_the_mark(
    node: ast.AST, parents: dict[ast.AST, ast.AST], marks: frozenset[str] = MARKS
) -> bool:
    """Whether an ``if`` test or a boolean expression around *node* reads the mark."""
    current = parents.get(node)
    while current is not None and not isinstance(current, _SCOPES):
        if isinstance(current, (ast.If, ast.While, ast.IfExp)) and _names_the_mark(
            current.test, marks
        ):
            return True
        if isinstance(current, ast.BoolOp) and _names_the_mark(current, marks):
            return True
        current = parents.get(current)
    return False


def _segment_aliases(tree: ast.Module, is_segments_module: bool) -> tuple[set[str], set[str]]:
    """The names this file binds to ``SOURCE_USER`` and to the ``prompt_segments`` module."""
    names = {SEGMENT_SIGNAL} if is_segments_module else set()
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            from_segments = (node.module or "").split(".")[-1] == SEGMENTS_MODULE
            for alias in node.names:
                if from_segments and alias.name == SEGMENT_SIGNAL:
                    names.add(alias.asname or alias.name)
                elif alias.name == SEGMENTS_MODULE:
                    modules.add(alias.asname or alias.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[-1] == SEGMENTS_MODULE and alias.asname:
                    modules.add(alias.asname)
    return names, modules


def _signal_of(node: ast.AST, segment_names: set[str], segment_modules: set[str]) -> str | None:
    if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
        if node.id in SIGNALS:
            return node.id
        return SEGMENT_SIGNAL if node.id in segment_names else None
    if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load):
        if node.attr in SIGNALS:
            return node.attr
        owner = node.value
        if node.attr == SEGMENT_SIGNAL and (
            (isinstance(owner, ast.Name) and owner.id in segment_modules)
            or (isinstance(owner, ast.Attribute) and owner.attr == SEGMENTS_MODULE)
        ):
            return SEGMENT_SIGNAL
        return None
    if isinstance(node, ast.keyword) and node.arg in SIGNALS:
        return node.arg
    if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in SIGNALS:
        return node.value
    return None


def readers_in(source: str, label: str) -> dict[str, tuple[dict[str, int], int]]:
    """Each function's uses of a signal in *source*, and how many are under the mark."""
    tree = ast.parse(source, filename=label)
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    segment_names, segment_modules = _segment_aliases(tree, label.endswith("/prompt_segments.py"))
    uses: dict[str, Counter] = {}
    gated: Counter = Counter()

    def visit(node: ast.AST, scope: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                visit(child, child.name if scope == "<module>" else f"{scope}.{child.name}")
                continue
            signal = _signal_of(child, segment_names, segment_modules)
            if signal is not None:
                key = f"{label}::{scope}"
                uses.setdefault(key, Counter())[signal] += 1
                gated[key] += _under_the_mark(child, parents)
            visit(child, scope)

    visit(tree, "<module>")
    return {key: (dict(counts), gated[key]) for key, counts in uses.items()}


def _src_readers() -> dict[str, tuple[dict[str, int], int]]:
    found: dict[str, tuple[dict[str, int], int]] = {}
    root = SRC.parent
    for path in sorted(SRC.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        if not any(name in source for name in (*SIGNALS, SEGMENT_SIGNAL)):
            continue
        found.update(readers_in(source, path.relative_to(root).as_posix()))
    return found


def test_every_reader_of_the_persons_typed_words_is_listed() -> None:
    found = _src_readers()
    # The positive control: the scan finds the sign-in hand-over it exists to guard.
    assert found["src/kiro_crew/dashboard/chat_runner.py::_run_chat"][0]["note_user_message"] == 1
    assert found == {key: (row.uses, row.gated) for key, row in READERS.items()}


def test_a_use_outside_the_mark_check_carries_its_reason() -> None:
    for key, row in READERS.items():
        if row.gated < sum(row.uses.values()):
            assert len(row.reason) >= 20, key


def test_the_scan_sees_a_new_reader_and_whether_the_mark_gates_it() -> None:
    """The scan's own control: an unlisted reader, gated or not, and an aliased segment."""
    source = (
        "from kiro_crew.prompt_segments import SOURCE_USER as USER\n"
        "def hand_over(turn, client, text_injected):\n"
        "    client.note_user_message(turn.user_typed_message)\n"
        "    if turn._message_is_typed and not text_injected:\n"
        "        getattr(client, 'note_user_message')(turn.user_typed_message)\n"
        "    return [s for s, _ in turn.segments if s == USER]\n"
    )

    readers = readers_in(source, "src/kiro_crew/new_reader.py")

    assert readers == {
        "src/kiro_crew/new_reader.py::hand_over": (
            {
                "note_user_message": 2,
                "user_typed_message": 2,
                "_message_is_typed": 1,
                "SOURCE_USER": 1,
            },
            3,
        )
    }
