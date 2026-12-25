"""Every source of text a decision request carries is named by the switch it goes under.

One table: for each request, each key of its state and each question that holds words the
caller wrote, with the phrase of the English consent copy that names where the text comes
from. Each request is captured from the code that builds it, with every optional part
filled in. The test fails when a request holds a key or a caller-written question the
table does not list, when a listed one is never sent, and when the copy loses a phrase.

A new entry is a consent change (``docs/system-specs/modules/decisions.md``, section 9):
name the source in the switch's description first. What the table cannot see is a new
source written under a key it already lists; each description's catch-all sentence covers
that one.
"""

from __future__ import annotations

import ast
import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from source_corpus import parsed_candidates
from test_browser_decisions import FakePage, FakeProvider
from test_browser_decisions import _ctx as pick_ctx
from test_browser_judge import notes  # noqa: F401 - fixture
from test_browser_judge import Site
from test_browser_judge import answers as loop_answers
from test_browser_reflex import Provider as LoopProvider
from test_browser_reflex import _ctx as loop_ctx
from test_browser_reflex import seam  # noqa: F401 - fixture

from kiro_crew import decisions as core
from kiro_crew.browser_harness import judge, ops
from kiro_crew.computer_use import structured
from kiro_crew.computer_use.desktop_agent import addressed, decide, moves
from kiro_crew.decisions import consent, gate
from kiro_crew.decisions.points import (
    compaction_keep,
    memory_recall,
    message_steer,
    model_route,
    nudge_wake,
    skills_select,
)
from kiro_crew.decisions.types import question_texts

COPY = json.loads(
    (Path(__file__).resolve().parents[1] / "website/src/i18n/locales/en.manual.json").read_text(
        encoding="utf-8"
    )
)["pages"]["developer"]["featurePreviewsTab"]

#: Not a source of text: a number, a name this code writes, or an image's own id.
OURS = ("", "")

MAIN = "decisions_egress"
OWN = "decisions_egress_own"
OTHERS = "decisions_egress_others"
SKILL_LIST = "decisions_egress_skills"
HISTORY = "decisions_history_desc"
TOOL_ARGS = "decisions_tool_args_desc"
COMPACTION = "decisions_compaction_desc"
MEMORY = "decisions_memory_text_desc"
NUDGE = "decisions_nudge_evidence_desc"
VOICE = "decisions_desktop_text_desc"
APP_TEXT = "decisions_desktop_app_text_desc"
BROWSER = "decisions_browser_desc"
FAST_MODE = "decisions_browser_desc_fast"
RUN_CHECK = "decisions_browser_hint"
IMAGES = "decisions_browser_images_desc"

STARTS = (OWN, "Your chat messages")
ASKED = (APP_TEXT, "Sends your request")
APP_WINDOW = (APP_TEXT, "the text of the window it works in")
SKILLS = (SKILL_LIST, "Your skills' names and descriptions")
EARLIER = (HISTORY, "Earlier messages of yours and of the agent")
DESCRIBED = (BROWSER, "the element the agent describes")
PAGE = (BROWSER, "the title and outline of the page its tab shows")
CONTROLS = (FAST_MODE, "the page's controls")
PARTS = (FAST_MODE, "any parts the agent names")
FAST = (FAST_MODE, "the page's controls and on-screen text")
CHECK = (RUN_CHECK, "This run check gets the goal, title and outline, page text on screen")
STEPS = (RUN_CHECK, "and last steps")
MOVES = (FAST_MODE, "allowed moves and values")
FRAME = (IMAGES, "Sends a screenshot before and after a step")
NOTES = (MEMORY, "the short notes the browser kept about a site")
LOOP = (NUDGE, "plus the loop's instructions")
RECORD = (NUDGE, "and recent results")
WATCHED = (NUDGE, "a session's newest assistant messages, or a pull request's state")

#: ``request -> {state key or ?question id: (copy key, the words that name its source)}``.
SOURCES: dict[str, dict[str, tuple[str, str]]] = {
    "skills.select": {
        "message": STARTS,
        "candidates[].key": SKILLS,
        "history[].role": OURS,
        "history[].text": EARLIER,
        # Each skill's name is an option and its description that option's criterion.
        "?pick": SKILLS,
    },
    "model.route chat turn": {
        "message": STARTS,
        "history[].role": OURS,
        "history[].text": EARLIER,
    },
    "model.route sub-agent": {
        "message": (TOOL_ARGS, "Lets the decision model read the task of a sub-agent"),
    },
    "message.steer": {
        "message": STARTS,
        "running_turn.message": (HISTORY, "that turn's lines as the chat shows them"),
        "running_turn.activity": (HISTORY, "its tool call titles included"),
    },
    "compaction.keep": {
        "messages[].role": OURS,
        "messages[].text": (COMPACTION, "a session's conversation"),
        "calls[].id": OURS,
        "calls[].tool": (COMPACTION, "the titles and inputs of its tool calls"),
        "calls[].input": (COMPACTION, "the titles and inputs of its tool calls"),
        "calls[].result": (COMPACTION, "only how many characters it was"),
        "calls[].pinned": OURS,
    },
    "memory.recall": {
        "message": (MEMORY, "the question the assistant asks its own memory"),
        "candidates[].key": (
            MEMORY,
            "the id and the first 200 characters of the text of each shortlisted entry",
        ),
        "candidates[].snippet": (
            MEMORY,
            "the id and the first 200 characters of the text of each shortlisted entry",
        ),
    },
    "nudge.wake": {
        "loop.instruction": LOOP,
        "loop.wake_when": LOOP,
        "loop.quiet_when": LOOP,
        "loop.since_last_wake_s": OURS,
        "loop.quiet_streak": OURS,
        "since_last_tick[].source": WATCHED,
        "since_last_tick[].kind": OURS,
        "since_last_tick[].age_s": OURS,
        "since_last_tick[].text": WATCHED,
        "last_verdict.*": RECORD,
        "recent_verdicts[].*": RECORD,
        "?needs_owner": LOOP,
    },
    "voice.addressed": {
        "utterance": (VOICE, "Sends what {{productName}} hears"),
        "assistant_last_line": (VOICE, "its last line"),
        "assistant_spoke_in_last_8_seconds": OURS,
        "front_app": (VOICE, "the front app's name"),
    },
    "computer.task": {
        "request": ASKED,
        "app": (APP_TEXT, "the app's name"),
        "text": ASKED,
        "text_to_type": ASKED,
        "window_title": APP_WINDOW,
        "screen.*": APP_WINDOW,
        "done_so_far[]": APP_WINDOW,
        "pressed_so_far[]": APP_WINDOW,
        "next_move.operation": OURS,
        "next_move.entry": OURS,
        "next_move.words": APP_WINDOW,
        "new_lines.*": APP_WINDOW,
    },
    "browser pick": {
        "goal": DESCRIBED,
        "page_title": PAGE,
        "page": PAGE,
        "pick_options.*": PAGE,
    },
    "browser box": {
        "goal": DESCRIBED,
        "screen": (IMAGES, "one to find a target drawn on a canvas"),
    },
    "browser verify by outline": {
        "action": OURS,
        "before_page": PAGE,
        "after_page": PAGE,
    },
    "browser verify by screenshot": {
        "action": OURS,
        "before": FRAME,
        "after": FRAME,
    },
    "browser fast mode": {
        "goal": (FAST_MODE, "it also sends the goal"),
        "facts[]": (FAST_MODE, "any facts"),
        "page_title": PAGE,
        "elements[].*": CONTROLS,
        "elements[].options[]": CONTROLS,
        "target_options.*": CONTROLS,
        "risk_moves.*": CONTROLS,
        "text": FAST,
        "read.*": PARTS,
        "grid[][]": PARTS,
        "screen": (IMAGES, "A Fast mode run the agent asks to see also sends one with each step"),
        "earlier_runs_on_this_site.*": NOTES,
        "lead_ms": OURS,
        "?operation": MOVES,
        "?value": MOVES,
        "?until": (FAST_MODE, "when to stop"),
    },
    "browser fast mode end check": {
        "goal": CHECK,
        "page_title": CHECK,
        "page": CHECK,
        "text": CHECK,
        "steps.*": STEPS,
        "loop_stop": OURS,
        "earlier_runs_on_this_site.*": NOTES,
        "screen": (IMAGES, "one at its end if the browser's run check is on"),
    },
}

#: Objects whose keys are data (a ref, a read's name, a step number), not fields.
KEYED_BY_DATA = (
    "pick_options",
    "target_options",
    "words",
    "screen",
    "new_lines",
    "risk_moves",
    "read",
    "steps",
    "earlier_runs_on_this_site",
    "last_verdict",
    "recent_verdicts[]",
    "elements[]",
)

#: In every text a caller supplies here, so a question that holds one holds caller text.
MARK = "zebra"
KEY = "ArrowLeft"
ROWS = [{"role": "user", "content": f"{MARK} earlier"}, {"role": "assistant", "content": "done"}]


def _leaves(value: Any, path: str = "") -> set[str]:
    if isinstance(value, dict):
        fold = path in KEYED_BY_DATA
        found: set[str] = set()
        for key, item in value.items():
            if fold and not isinstance(item, (dict, list)):
                found.add(f"{path}.*")
            elif fold and path != "elements[]":
                found |= {f"{path}.*" for _leaf in _leaves(item) or [""]}
            else:
                found |= _leaves(item, f"{path}.{key}" if path else str(key))
        return found
    if isinstance(value, (list, tuple)):
        found = set()
        for item in value:
            found |= _leaves(item, f"{path}[]")
        return found
    return {path}


def _sources(state: dict[str, Any], questions: list) -> set[str]:
    """The state's keys, and every question that holds words a caller wrote."""
    asked = {
        f"?{q.id}"
        for q in questions
        if any(MARK in text or KEY in text for text in question_texts(q))
    }
    return _leaves(state) | asked


class Captured:
    """What each request held, over every time it was sent."""

    def __init__(self) -> None:
        self.found: dict[str, set[str]] = {}

    def add(self, request: str, state: dict[str, Any], questions: list) -> None:
        self.found.setdefault(request, set()).update(_sources(state, questions))


@pytest.fixture
def sent(monkeypatch):
    """Record what each point outside the browser hands ``decide``; nothing is sent."""
    captured = Captured()

    def record(request: str) -> None:
        async def _decide(_point, state, questions, **_kw):
            captured.add(request, state, questions)
            return None

        monkeypatch.setattr(core, "decide", _decide)
        monkeypatch.setattr(gate, "decide", _decide)

    captured.record = record
    monkeypatch.setattr(core, "is_enabled", lambda *_a, **_kw: True)
    monkeypatch.setattr(core, "history_budget_chars", lambda *_a: 2000)
    return captured


def _check(captured: Captured, *requests: str) -> None:
    """Every key and caller-written question was listed, and every listed one was sent."""
    assert {name: captured.found.get(name, set()) for name in requests} == {
        name: set(SOURCES[name]) for name in requests
    }


def test_a_turns_message_requests(sent, monkeypatch):
    skill = {"key": "deploy", "description": f"{MARK} ships it"}
    # A skill's key is one of the pick's options, so the question holds it too.
    skill_named = {**skill, "key": f"{MARK}-deploy"}
    sent.record("skills.select")
    asyncio.run(
        skills_select.select_skills(
            f"{MARK} ship", [skill, skill_named], history=ROWS, history_budget_chars=2000
        )
    )
    sent.record("model.route chat turn")
    asyncio.run(
        model_route.routed_model(f"{MARK} ship", session_key="s", history_source=lambda: ROWS)
    )
    sent.record("model.route sub-agent")
    monkeypatch.setattr(model_route, "derive_enabled", lambda _config=None: True)
    asyncio.run(model_route.routed_spawn_model(f"{MARK} task", session_key="s"))
    sent.record("message.steer")
    asyncio.run(message_steer.steer_or_queue(f"{MARK} wait", rows=ROWS))
    _check(sent, "skills.select", "model.route chat turn", "model.route sub-agent", "message.steer")


def test_the_compaction_request(sent, monkeypatch):
    calls = [
        {
            "role": "tool",
            "content": f"{MARK} run",
            "meta": {"tool_call_id": f"t{n}", "input": f"{MARK} ls", "output": "ok"},
        }
        for n in range(12)
    ]
    monkeypatch.setattr(compaction_keep, "read_rows", lambda _key, _before="": [*ROWS, *calls])
    monkeypatch.setattr(compaction_keep._log, "append", lambda _row: True)
    sent.record("compaction.keep")
    asyncio.run(compaction_keep.score_compaction("s"))
    _check(sent, "compaction.keep")


def test_the_recall_wake_and_voice_requests(sent):
    sent.record("memory.recall")
    asyncio.run(
        memory_recall.keep_decision(f"{MARK} which?", [{"key": "m1", "snippet": f"{MARK} note"}])
    )
    sent.record("nudge.wake")
    evidence = [
        {
            "source": f"session:{MARK}",
            "kind": nudge_wake.KIND_TRANSCRIPT_TAIL,
            "age_s": 5.0,
            "text": f"{MARK} done",
        }
    ]
    verdict = {"verdict": "wake", "outcome": "done", "label": "useful", "age_s": 60.0}
    for history in ({"last_verdict": verdict}, {"recent_verdicts": [verdict]}):
        asyncio.run(
            nudge_wake.judge_tick(
                f"{MARK} watch",
                wake_when=f"{MARK} red",
                quiet_when=f"{MARK} green",
                evidence=evidence,
                since_last_wake_s=60.0,
                quiet_streak=2,
                **history,
            )
        )
    sent.record("voice.addressed")
    asyncio.run(
        addressed.judge(
            f"{MARK} play", last_line=f"{MARK} ok", front_app=f"{MARK} Notes", text_limit=200
        )
    )
    _check(sent, "memory.recall", "nudge.wake", "voice.addressed")


def test_the_desktop_run_requests(sent):
    row = structured.Row(3, "button", words=f'button "{MARK}"', name=MARK, actions=("AXPress",))
    field = structured.Row(4, "textarea", words="textarea", name="")
    switch = structured.Row(
        6,
        "checkbox",
        words=f'checkbox "{MARK}"',
        name=MARK,
        actions=("AXPress",),
        toggles=True,
        on=True,
    )
    line = structured.Row(5, "statictext", words=f'statictext "{MARK}"', name=MARK)
    window = structured.Window(f"{MARK} Notes", "", 1, 1, MARK, (row, field, line, switch))
    space = moves.offer(window, text=MARK)
    assert space is not None
    move = space.press["e3"]
    asked = {"session_key": "s", "wait_s": 0.5}

    async def every_request() -> None:
        await decide.fit(f"write {MARK}", f"{MARK} Notes", **asked)
        await decide.check_text(f"write {MARK}", MARK, **asked)
        done = [decide.said(move)]
        await decide.step(f"write {MARK}", window, space, done=done, text=MARK, **asked)
        for one in (move, space.press["e6"]):
            await decide.judge(f"write {MARK}", window, space, one, **asked)
        await decide.shown_result(f"write {MARK}", [line], **asked)

    sent.record("computer.task")
    asyncio.run(every_request())
    _check(sent, "computer.task")


#: The gate's own ``extra.kind`` of a browser request, as the table names it.
BROWSER_KINDS = {
    ("pick", ""): "browser pick",
    ("box", ""): "browser box",
    ("verify", "outline"): "browser verify by outline",
    ("verify", "screenshot"): "browser verify by screenshot",
    ("reflex", ""): "browser fast mode",
    ("judge", ""): "browser fast mode end check",
}


@pytest.fixture
def browser_sent(seam, monkeypatch):  # noqa: F811
    """Record what each browser request hands the real gate, which then answers it."""
    captured = Captured()
    real = gate.decide

    async def _decide(point, state, questions, **kw):
        extra = kw["extra"]
        captured.add(BROWSER_KINDS[extra["kind"], extra.get("by", "")], state, questions)
        return await real(point, state, questions, **kw)

    monkeypatch.setattr(gate, "decide", _decide)
    seam.write(**{consent.STATE_KEY_MEMORY_TEXT: True})
    return captured


def test_the_pick_box_and_step_check_requests(seam, browser_sent, tmp_path):  # noqa: F811
    canvas = [[0, 0, 1000, 500]]
    seam.provider = FakeProvider()
    asyncio.run(
        ops.run_op("click", {"target": f"{MARK} Red Kettle"}, pick_ctx(FakePage(), tmp=tmp_path))
    )
    seam.write(browser_images=False)
    asyncio.run(ops.run_op("click", {"ref": "e2"}, pick_ctx(FakePage(), tmp=tmp_path)))
    seam.write(browser_images=True)

    seam.provider = FakeProvider()
    clear = seam.provider.answer

    def _box_wanted(questions):
        out = clear(questions)
        if any(q.id == "pick" for q in questions):
            out["present"].value = 0.02
            out["present"].p = 0.98
        return out

    seam.provider.answer = _box_wanted
    asyncio.run(
        ops.run_op("click", {"target": MARK}, pick_ctx(FakePage(canvases=canvas), tmp=tmp_path))
    )
    _check(
        browser_sent,
        "browser pick",
        "browser box",
        "browser verify by outline",
        "browser verify by screenshot",
    )


class FullPage(Site):
    """A page with every kind of control the walker's table describes."""

    def elements(self) -> list[dict[str, Any]]:
        listed = {
            "ref": "e3",
            "role": "combobox",
            "name": "Size",
            "options": [{"i": 0, "label": "Small"}, {"i": 1, "label": "Large"}],
            "selected": "Small",
            "expanded": False,
            "ops": ["select"],
            "g": "g3",
        }
        ticked = {"ref": "e4", "role": "checkbox", "name": "Gift", "checked": True, "ops": []}
        return [*super().elements(), listed, ticked]

    def _walker(self, method: str, args: list) -> Any:
        out = super()._walker(method, args)
        if method == "observe" and args[0].get("read"):
            out["read"] = {"price": "3"}
        return out


def test_the_fast_mode_and_end_check_requests(seam, browser_sent, notes, tmp_path):  # noqa: F811
    judge.remember("game.example", ["kept earlier"])
    run = {
        "goal": f"{MARK} score, then type {MARK} one or {MARK} two",
        "facts": [f"{MARK} fact"],
        "keys": [KEY],
        "targets": ["click", "type", "select"],
        "values": [f"{MARK} one", f"{MARK} two"],
        "read": ["price=.price"],
        "grid": ".cell",
        "text": True,
        "see": True,
        "until_noul": f"is {MARK} shown?",
    }
    for mode in ({}, {"mode": "realtime", "lead": True}):
        seam.provider = LoopProvider(loop_answers(done_after=2))
        asyncio.run(ops.run_op("reflex", {**run, **mode}, loop_ctx(FullPage(), tmp_path)[0]))
    _check(browser_sent, "browser fast mode", "browser fast mode end check")


def test_the_copy_names_every_source():
    missing = {
        f"{request} {key}: {copy_key} lacks {phrase!r}"
        for request, keys in SOURCES.items()
        for key, (copy_key, phrase) in keys.items()
        if copy_key and phrase not in COPY[copy_key]
    }
    assert sorted(missing) == []


def test_the_main_note_says_who_else_writes_a_message():
    """A turn's text is not always typed by the reader (``run_cron_turn``, heartbeat turns, runs)."""
    for sender in ("Messages that others, such as", "scheduled jobs", "other agents", "your chats"):
        assert sender in COPY[OTHERS], sender
    # Either lead introduces the same list, so it names who gets it and no source of its own.
    for lead in (MAIN, "decisions_egress_local"):
        assert COPY[lead].startswith("While this is on, the following is sent ")
        assert COPY[lead].endswith(":")


@pytest.mark.xdist_group("tree_scan_decision_requests")
def test_every_call_that_sends_a_request_is_captured_here():
    """A new ``decide`` call is a new request: capture it above and list its keys."""
    callers: dict[str, int] = {}
    asked = 0
    for path, _text, tree in parsed_candidates(["decide("]):
        for node in ast.walk(tree):
            if (
                path.name == "decide.py"
                and isinstance(node, ast.Await)
                and isinstance(node.value, ast.Call)
                and isinstance(node.value.func, ast.Name)
            ):
                asked += node.value.func.id == "_ask"
            if (
                isinstance(node, ast.Await)
                and isinstance(node.value, ast.Call)
                and isinstance(node.value.func, ast.Attribute)
                and node.value.func.attr == "decide"
                and isinstance(node.value.func.value, ast.Name)
                and node.value.func.value.id in ("core", "gate")
            ):
                callers[path.name] = callers.get(path.name, 0) + 1
    assert callers == {
        "skills_select.py": 1,
        "model_route.py": 1,
        "message_steer.py": 1,
        "compaction_keep.py": 1,
        "memory_recall.py": 1,
        "nudge_wake.py": 1,
        "addressed.py": 1,
        # The browser's and the desktop run's, one ``_ask`` each.
        "decide.py": 2,
    }
    # Five requests of the browser and five of the desktop run go through those two.
    assert asked == 10


def test_the_recalled_text_length_is_the_one_the_code_sends():
    """The switch gives the number, in every language, and it is the clip's own."""
    chars = str(memory_recall.MAX_SNIPPET_CHARS)
    assert f"the first {chars} characters of the text" in COPY[MEMORY]
    locales = Path(__file__).resolve().parents[1] / "website/src/i18n/locales"
    without = [
        path.stem
        for path in sorted(locales.glob("*.json"))
        if chars
        not in json.loads(path.read_text(encoding="utf-8"))
        .get("pages", {})
        .get("developer", {})
        .get("featurePreviewsTab", {})
        .get(MEMORY, chars)
    ]
    assert without == []
