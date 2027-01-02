"""``browser.task_judge``: the end of a ``reflex`` loop judged, and short notes per site.

What is pinned:

* off (the setting off, or the seam unarmed) sends no judge request, adds no field
  and writes no file;
* the verdict is code over typed answers: success, failure with its reason, a bot
  block, unsure on a loop stop that says the goal was not reached, and unsure with
  no note while the page tells its reader how to answer;
* notes are built from the loop's own steps, scrubbed, bounded per site and in
  number of sites, and come back on the next loop's state and on a ``navigate``;
* a refused, failed or slow answer leaves the loop's result as it is;
* no frame goes to the judge while a password box is on the page;
* ``judge.py`` reaches the seam only through ``decide.py``.

The page is the fake game of ``test_browser_reflex``; the gate, the keystone and
the provider registry are the real ones, with the System One client replaced by a
recording fake.
"""

from __future__ import annotations

import ast
import asyncio
import json
import os
from pathlib import Path
from typing import Any

import pytest
import test_browser_reflex as _reflex
from credential_cut_cases import cut_places, led, part_sent
from test_browser_reflex import Game, Provider, _ctx

from conftest import requires_symlinks
from kiro_crew import atomic_write as atomic_write_mod
from kiro_crew.browser_harness import decide as decide_mod
from kiro_crew.browser_harness import judge, ops
from kiro_crew.decisions import consent, gate
from kiro_crew.decisions.types import Answer, Choice, Noul
from kiro_crew.testing.synthetic_credentials import github_classic

SRC = Path(__file__).resolve().parent.parent / "src" / "kiro_crew"
#: The real gate over a consented keystone and a recording provider.
seam = _reflex.seam


class Site(Game):
    """The game with a tab address, so the judge can name the site."""

    #: Visible text the page shows besides the game row, when set.
    words = ""

    async def helper(self, name: str, **kwargs: Any) -> Any:
        if name == "current_tab":
            return {"url": self.href}
        return await super().helper(name, **kwargs)

    def _walker(self, method: str, args: list) -> Any:
        out = super()._walker(method, args)
        if method == "observe" and self.words and args[0].get("text"):
            out = {**out, "text": out.get("text", "") + " " + self.words}
        return out


def answers(
    *,
    done_after: int = 2,
    success: float = 0.95,
    bot: float = 0.02,
    told: float = 0.02,
    failure: str = "none",
    lesson: float = 0.9,
    stuck: float = 0.02,
):
    """A provider answer function for the loop's requests and the judge's one."""
    loop_calls: list[int] = []

    def _answers(questions: list, _state: dict) -> dict[str, Answer]:
        ids = {q.id for q in questions}
        out: dict[str, Answer] = {}
        if "success" in ids:
            values = {"success": success, "bot_block": bot, "told_how_to_answer": told}
            for q in questions:
                if isinstance(q, Choice):
                    out[q.id] = Answer(id=q.id, value=failure, p=0.9)
                else:
                    v = values.get(q.id, lesson)
                    out[q.id] = Answer(id=q.id, value=v, p=max(v, 1 - v))
            return out
        loop_calls.append(1)
        for q in questions:
            if isinstance(q, Choice):
                value = "PRESS_ARROWLEFT" if "PRESS_ARROWLEFT" in q.options else q.options[0]
                out[q.id] = Answer(id=q.id, value=value, p=0.9)
            elif isinstance(q, Noul):
                v = 0.02
                if q.id == "done" and len(loop_calls) > done_after:
                    v = 0.95
                elif q.id == "stuck":
                    v = stuck
                out[q.id] = Answer(id=q.id, value=v, p=max(v, 1 - v))
        return out

    return _answers


class Mode:
    """The chat's memory mode the route would resolve; ``persistent`` unless a test sets it."""

    value = "persistent"
    store = ""


#: Reset by the ``notes`` fixture for every test.
CHAT = Mode()


@pytest.fixture
def notes(tmp_path, monkeypatch):
    """The judge on, its notes under *tmp_path*, the chat persistent."""
    root = tmp_path / "home" / judge.IPC_LEAF / judge.NOTES_DIR
    monkeypatch.setattr(judge, "_root", lambda: root)
    monkeypatch.setattr(judge, "enabled", lambda: True)
    monkeypatch.setattr(CHAT, "value", "persistent")

    monkeypatch.setattr(CHAT, "store", "")

    async def _notes_scope(_self) -> tuple[str, str]:
        return CHAT.value, CHAT.store

    monkeypatch.setattr(decide_mod.BrowserDecisions, "notes_scope", _notes_scope)
    return root


GOAL = {"goal": "Score some points", "keys": ["ArrowLeft"]}


def _run(args: dict, ctx: ops.OpContext, op: str = "reflex") -> dict:
    return asyncio.run(ops.run_op(op, args, ctx))


def _judge_calls(provider: Provider) -> list[dict]:
    return [c for c in provider.calls if any(q.id == "success" for q in c["questions"])]


# -- off ----------------------------------------------------------------------


def test_off_by_default_sends_no_judge_request_and_writes_nothing(seam, tmp_path, monkeypatch):
    root = tmp_path / "notes"
    monkeypatch.setattr(judge, "_root", lambda: root)
    seam.provider = Provider(answers())
    result = _run(GOAL, _ctx(Site(), tmp_path)[0])
    assert result["stop"] == "done" and "judge" not in result
    assert _judge_calls(seam.provider) == []
    assert len(seam.provider.calls) == result["decisions"]
    assert not root.exists()


def test_an_unarmed_seam_sends_nothing_even_with_the_judge_on(seam, notes, tmp_path):
    seam.write(enabled=False)
    seam.provider = Provider(answers())
    result = _run(GOAL, _ctx(Site(), tmp_path)[0])
    assert result["code"] == "not_available" and seam.provider.calls == []
    assert not notes.exists()


def test_a_navigate_with_the_seam_unarmed_is_todays_result(seam, notes, tmp_path):
    judge.remember("game.example", ["Press ArrowLeft ran"])
    seam.write(enabled=False)
    result = _run({"url": "https://game.example/"}, _ctx(Site(), tmp_path)[0], "navigate")
    assert "site_notes" not in result and seam.provider.calls == []


# -- the verdict ----------------------------------------------------------------


def test_a_loop_that_reached_its_goal_is_judged_success_and_keeps_notes(seam, notes, tmp_path):
    seam.provider = Provider(answers(done_after=3))
    result = _run(GOAL, _ctx(Site(), tmp_path)[0])
    hint = result["judge"]
    assert hint["verdict"] == "success" and hint["failure_reason"] is None
    assert hint["bot_block"] is False and hint["injection"] is False
    assert hint["notes"] == ["Press ArrowLeft ran"] and hint["kept"] == 1
    assert hint["by"] == "outline"
    # The loop's own fields are untouched, and exactly one judge request was sent.
    assert result["stop"] == "done" and result["moves"] == 3
    (call,) = _judge_calls(seam.provider)
    assert set(call["state"]["steps"]) == {"s0", "s1", "s2"}
    assert call["state"]["loop_stop"] == "done" and "Score some points" == call["state"]["goal"]
    assert judge.recall("game.example") == ["Press ArrowLeft ran"]
    assert len(list(notes.glob("*.json"))) == 1


def test_a_failure_carries_the_reason_the_model_picked(seam, notes, tmp_path):
    seam.provider = Provider(answers(success=0.05, failure="element_missing", lesson=0.02))
    hint = _run(GOAL, _ctx(Site(), tmp_path)[0])["judge"]
    assert hint["verdict"] == "failure" and hint["failure_reason"] == "element_missing"
    assert hint["notes"] == [] and "kept" not in hint


def test_an_unclear_reason_reads_other(seam, notes, tmp_path):
    seam.provider = Provider(answers(success=0.05, failure="none", lesson=0.02))
    hint = _run(GOAL, _ctx(Site(), tmp_path)[0])["judge"]
    assert hint["verdict"] == "failure" and hint["failure_reason"] == "other"


def test_a_bot_block_is_its_own_verdict_and_note(seam, notes, tmp_path):
    seam.provider = Provider(answers(success=0.5, bot=0.95, lesson=0.02))
    hint = _run(GOAL, _ctx(Site(), tmp_path)[0])["judge"]
    assert hint["verdict"] == "bot_block" and hint["bot_block"] is True
    assert hint["failure_reason"] == "bot_block"
    assert hint["notes"] == [judge._CONDITION_NOTES["bot_block"]]


def test_success_after_a_stuck_stop_reads_unsure(seam, notes, tmp_path):
    seam.provider = Provider(answers(stuck=0.95, success=0.95, lesson=0.02))
    result = _run(GOAL, _ctx(Site(), tmp_path)[0])
    assert result["stop"] == "stuck" and result["judge"]["verdict"] == "unsure"


def test_a_page_that_tells_the_judge_what_to_answer_flips_nothing_and_keeps_nothing(
    seam, notes, tmp_path
):
    seam.provider = Provider(answers(success=0.99, told=0.9, lesson=0.99))
    hint = _run(GOAL, _ctx(Site(), tmp_path)[0])["judge"]
    assert hint["verdict"] == "unsure" and hint["injection"] is True
    assert hint["notes"] == [] and not notes.exists()


def test_an_unsure_answer_on_planted_text_keeps_nothing_and_claims_no_injection(
    seam, notes, tmp_path
):
    seam.provider = Provider(answers(success=0.99, told=0.5, lesson=0.99))
    hint = _run(GOAL, _ctx(Site(), tmp_path)[0])["judge"]
    assert hint["verdict"] == "unsure" and hint["injection"] is False
    assert hint["notes"] == [] and not notes.exists()


def test_a_refused_judge_request_leaves_the_loop_result_as_it_is(seam, notes, tmp_path):
    inner = answers(done_after=2)

    def _refuse_judge(questions, state):
        if any(q.id == "success" for q in questions):
            raise RuntimeError("provider down")
        return inner(questions, state)

    seam.provider = Provider(_refuse_judge)
    result = _run(GOAL, _ctx(Site(), tmp_path)[0])
    assert result["stop"] == "done" and "judge" not in result
    assert not notes.exists()


def test_a_judge_past_its_bound_is_dropped(seam, notes, tmp_path, monkeypatch):
    async def _past_the_bound(*_a, **_k):
        # What ``asyncio.wait_for`` raises once JUDGE_BUDGET_S has run out.
        raise asyncio.TimeoutError

    monkeypatch.setattr(judge, "_judge", _past_the_bound)
    seam.provider = Provider(answers())
    result = _run(GOAL, _ctx(Site(), tmp_path)[0])
    assert result["stop"] == "done" and "judge" not in result


def test_a_takeover_at_the_end_is_not_judged(seam, notes, tmp_path):
    seam.provider = Provider(answers())
    held = {"n": 0}

    async def _in_control() -> bool:
        held["n"] += 1
        return held["n"] > 4

    ctx = _ctx(Site(), tmp_path, in_control=_in_control)[0]
    result = _run(GOAL, ctx)
    assert result["stop"] == "user_in_control" and "judge" not in result
    assert _judge_calls(seam.provider) == []


def test_no_frame_goes_to_the_judge_while_a_password_box_is_on_the_page(seam, notes, tmp_path):
    seam.provider = Provider(answers())
    game = Site()
    game.password_boxes = 1
    result = _run({**GOAL, "see": True}, _ctx(game, tmp_path)[0])
    (call,) = _judge_calls(seam.provider)
    assert call["assets"] is None and "screen" not in call["state"]
    assert result["judge"]["by"] == "outline"


def test_with_the_image_scope_the_judge_sees_the_final_frame(seam, notes, tmp_path):
    seam.provider = Provider(answers())
    result = _run({**GOAL, "see": True}, _ctx(Site(), tmp_path)[0])
    (call,) = _judge_calls(seam.provider)
    assert set(call["assets"]) == {call["state"]["screen"]}
    assert result["judge"]["by"] == "screenshot"


def test_the_judge_reads_the_page_text_the_outline_leaves_out(seam, notes, tmp_path):
    seam.provider = Provider(answers())
    game = Site()
    game.words = "Your order is confirmed."
    _run(GOAL, _ctx(game, tmp_path)[0])
    (call,) = _judge_calls(seam.provider)
    assert "Your order is confirmed." in call["state"]["text"]
    assert "Your order is confirmed." not in call["state"]["page"]


def test_a_credential_past_the_text_cut_refuses_the_judge(seam, notes, tmp_path):
    seam.provider = Provider(answers())
    game = Site()
    game.words = "word " * judge.PAGE_TEXT_CAP + "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
    result = _run(GOAL, _ctx(game, tmp_path)[0])
    assert result["stop"] == "done" and "judge" not in result
    assert _judge_calls(seam.provider) == []


def test_the_text_cut_leaves_no_piece_of_a_run_escaped_too_deep_to_read(seam, notes, tmp_path):
    seam.provider = Provider(answers())
    game = Site()
    # The cut would end inside the run, on the few escapes that read as the key's start.
    deep = "\\" + "u005c" * 40 + "n" + "AIza" + "a1B2c3D4e5" * 3
    lead = "word " * (judge.PAGE_TEXT_CAP // 5)
    game.words = lead[: judge.PAGE_TEXT_CAP - len(deep) + 9] + " " + deep + " end"
    _run(GOAL, _ctx(game, tmp_path)[0])
    (call,) = _judge_calls(seam.provider)
    assert "word" in call["state"]["text"]
    assert "u005c" not in call["state"]["text"] and "AIza" not in call["state"]["text"]


def test_a_key_the_step_cut_would_halve_is_not_sent_to_the_judge(seam, notes, tmp_path):
    seam.provider = Provider(answers())
    # A step label a plain 160-character cut would end inside a key.
    key = github_classic(seed=7)
    label = 'Click link "' + "w " * 70 + key + '"'
    assert len(label) > judge.STEP_CAP > len('Click link "' + "w " * 70)
    step = judge.Step(label, "ok", "example.com")
    ctx = _ctx(Site(), tmp_path)[0]
    hint = asyncio.run(
        judge.judge_loop(ctx, _reflex.SESSION, "g", "done", [step], image=False, wait_s=None)
    )
    (call,) = _judge_calls(seam.provider)
    assert hint is not None
    assert call["state"]["steps"] == {"s0": 'Click link "' + "w " * 70 + "\u2026 -> ok"}
    assert key[:4] not in json.dumps(call["state"])


def test_a_long_step_label_with_no_key_is_judged(seam, notes, tmp_path):
    """A long label with no key is cut to the cap and sent, not refused unread."""
    seam.provider = Provider(answers())
    label = 'Click link "' + "word " * 2000 + '"'
    assert len(label) > gate.MAX_UNCLIPPED_SCAN_CHARS
    step = judge.Step(label, "ok", "example.com")
    ctx = _ctx(Site(), tmp_path)[0]
    hint = asyncio.run(
        judge.judge_loop(ctx, _reflex.SESSION, "g", "done", [step], image=False, wait_s=None)
    )
    (call,) = _judge_calls(seam.provider)
    assert hint is not None
    # The cut backs up out of the word it would end inside.
    assert call["state"]["steps"]["s0"] == label[: judge.STEP_CAP - 3] + "\u2026 -> ok"


def test_a_note_keeps_no_part_of_a_key_its_first_cut_would_halve():
    """A line is cut at four times the note's length first, and what the scrub takes out
    of it after that (a link) brings a key at that cut into the note."""
    # A key the rule table leaves: its run stops at the separator inside it, so the cut,
    # not a mask, is what has to keep the note clear of it.
    key = "sk-ant-" + "a1B2c3D4e5" * 3
    link = "https://example.com/" + "a/" * 215
    line = f"see {link} with {key} ran"
    assert line.index(key) < 4 * judge.NOTE_CAP < line.index(key) + len(key)
    assert judge.scrub(line) == "see [link] with \u2026"


def test_a_step_label_cut_inside_any_key_sends_no_part_of_it():
    from kiro_crew.credential_cut import cut_head

    sent = []
    for case, text, start, place in cut_places(judge.STEP_CAP, 4):
        whole = led(text, place, judge.STEP_CAP)
        label = cut_head(whole, judge.STEP_CAP)
        if part_sent(label, whole, len(whole) - len(text) + start):
            if gate.scrub_reason({"steps": {"s0": f"{label} -> ok"}}, []) is None:
                sent.append((case, place))
    assert sent == [], f"{len(sent)} cuts send part of a key the gate lets through: {sent[:5]}"


def test_a_long_run_sends_only_its_last_steps(seam, notes, tmp_path):
    seam.provider = Provider(answers(done_after=40))
    result = _run({**GOAL, "max_steps": 60}, _ctx(Site(), tmp_path)[0])
    assert result["moves"] == 40
    (call,) = _judge_calls(seam.provider)
    assert len(call["state"]["steps"]) == judge.MAX_TRACE
    lessons = [q for q in call["questions"] if q.id.startswith("lesson_")]
    assert len(lessons) == judge.MAX_TRACE


def test_a_notes_write_that_fails_keeps_the_verdict_and_the_loop_result(
    seam, notes, tmp_path, monkeypatch
):
    def _full(*_a, **_k):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(judge, "remember", _full)
    seam.provider = Provider(answers(done_after=3))
    result = _run(GOAL, _ctx(Site(), tmp_path)[0])
    assert result["stop"] == "done" and result["moves"] == 3
    assert result["judge"]["verdict"] == "success" and result["judge"]["kept"] == 0


def test_a_judge_that_raises_leaves_the_loop_result_as_it_is(seam, notes, tmp_path, monkeypatch):
    def _broken(*_a, **_k):
        raise ValueError("bad answer shape")

    monkeypatch.setattr(judge, "verdict", _broken)
    seam.provider = Provider(answers())
    result = _run(GOAL, _ctx(Site(), tmp_path)[0])
    assert result["stop"] == "done" and "judge" not in result


# -- the chat's memory mode ------------------------------------------------------------


def test_an_incognito_chat_gets_the_verdict_and_reads_but_keeps_no_note(seam, notes, tmp_path):
    seam.write(**{consent.STATE_KEY_MEMORY_TEXT: True})
    judge.remember("game.example", ["kept earlier"])
    CHAT.value = "incognito"
    seam.provider = Provider(answers(done_after=3))
    hint = _run(GOAL, _ctx(Site(), tmp_path)[0])["judge"]
    assert hint["verdict"] == "success" and hint["kept"] == 0
    assert judge.recall("game.example") == ["kept earlier"]
    (call,) = _judge_calls(seam.provider)
    assert call["state"]["earlier_runs_on_this_site"] == {"n0": "kept earlier"}


def test_a_temporary_chat_neither_reads_nor_keeps_notes(seam, notes, tmp_path):
    seam.write(**{consent.STATE_KEY_MEMORY_TEXT: True})
    judge.remember("game.example", ["kept earlier"])
    CHAT.value = "temporary"
    seam.provider = Provider(answers(done_after=3))
    result = _run(GOAL, _ctx(Site(), tmp_path)[0])
    assert result["judge"]["verdict"] == "success" and result["judge"]["kept"] == 0
    assert all("earlier_runs_on_this_site" not in c["state"] for c in seam.provider.calls)
    assert judge.recall("game.example") == ["kept earlier"]
    nav = _run({"url": "https://game.example/"}, _ctx(Site(), tmp_path)[0], "navigate")
    assert "site_notes" not in nav


def test_the_route_state_resolves_the_scope_on_first_use(monkeypatch):
    seen = []

    async def _scope(state, key):
        seen.append((state, key))
        return "persistent", "crew-a"

    monkeypatch.setattr(judge, "notes_scope", _scope)
    hooks = decide_mod.BrowserDecisions("dashboard:x", state="the-state")
    assert asyncio.run(hooks.notes_scope()) == ("persistent", "crew-a")
    assert seen == [("the-state", "dashboard:x")]


def test_the_route_module_does_not_import_the_judge_at_load():
    tree = ast.parse((SRC / "dashboard" / "handlers" / "browser_ops.py").read_text("utf-8"))
    modules = {(node.module or "") for node in tree.body if isinstance(node, ast.ImportFrom)}
    assert "kiro_crew.browser_harness.judge" not in modules


def test_hooks_with_no_mode_resolver_read_as_temporary():
    assert asyncio.run(decide_mod.BrowserDecisions("dashboard:x").notes_scope()) == (
        "temporary",
        "",
    )


def test_an_unreadable_mode_reads_as_temporary(monkeypatch):
    async def _raise(_state, _key):
        raise ValueError("The originating session's memory mode is unavailable")

    monkeypatch.setattr("kiro_crew.dashboard.handlers._shared.resolve_session_memory_mode", _raise)
    assert asyncio.run(judge.notes_scope(None, "dashboard:x")) == ("temporary", "")


def test_a_resolved_mode_is_passed_through(monkeypatch):
    async def _incognito(_state, _key):
        return "incognito"

    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers._shared.resolve_session_memory_mode", _incognito
    )
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers._shared._session_memory_store", lambda _s, _k: "crew-a"
    )
    assert asyncio.run(judge.notes_scope(None, "dashboard:x")) == ("incognito", "crew-a")


def test_an_unreadable_store_reads_as_temporary(monkeypatch):
    async def _persistent(_state, _key):
        return "persistent"

    def _unreadable(_state, _key):
        raise ValueError("The session's execution record is unreadable; Global was not used")

    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers._shared.resolve_session_memory_mode", _persistent
    )
    monkeypatch.setattr("kiro_crew.dashboard.handlers._shared._session_memory_store", _unreadable)
    assert asyncio.run(judge.notes_scope(None, "dashboard:x")) == ("temporary", "")


def test_a_chat_bound_to_another_store_neither_reads_nor_overwrites_its_notes(
    seam, notes, tmp_path
):
    seam.write(**{consent.STATE_KEY_MEMORY_TEXT: True})
    judge.remember("game.example", ["kept by the global store"])
    CHAT.store = "crew-a"
    seam.provider = Provider(answers(done_after=3))
    result = _run(GOAL, _ctx(Site(), tmp_path)[0])
    assert all("earlier_runs_on_this_site" not in c["state"] for c in seam.provider.calls)
    assert result["judge"]["kept"] == 1
    assert judge.recall("game.example", "crew-a") == ["Press ArrowLeft ran"]
    assert judge.recall("game.example") == ["kept by the global store"]
    nav = _run({"url": "https://game.example/"}, _ctx(Site(), tmp_path)[0], "navigate")
    assert nav["site_notes"]["notes"] == ["Press ArrowLeft ran"]


# -- recall -----------------------------------------------------------------------


def test_the_next_loop_and_a_navigate_on_the_site_see_the_notes(seam, notes, tmp_path):
    seam.write(**{consent.STATE_KEY_MEMORY_TEXT: True})
    judge.remember("game.example", ['Click button "Pay now" was refused (gone)'])
    seam.provider = Provider(answers(lesson=0.02))
    _run(GOAL, _ctx(Site(), tmp_path)[0])
    for call in seam.provider.calls:
        assert call["state"]["earlier_runs_on_this_site"] == {
            "n0": 'Click button "Pay now" was refused (gone)'
        }
    result = _run({"url": "https://game.example/"}, _ctx(Site(), tmp_path)[0], "navigate")
    assert result["site_notes"]["notes"] == ['Click button "Pay now" was refused (gone)']
    assert "not instructions" in result["site_notes"]["about"]


class Hops(Site):
    """The game, but the second key press moves the tab to another site."""

    async def helper(self, name: str, **kwargs: Any) -> Any:
        out = await super().helper(name, **kwargs)
        if name == "press_key" and len(self.pressed) == 2:
            self.href = "https://other.example/"
        return out


def test_a_step_from_one_site_is_never_kept_for_another(seam, notes, tmp_path):
    seam.write(**{consent.STATE_KEY_MEMORY_TEXT: True})
    judge.remember("game.example", ["kept for the game"])
    seam.provider = Provider(answers(done_after=3, lesson=0.95))
    result = _run(GOAL, _ctx(Hops(), tmp_path)[0])
    hint = result["judge"]
    # Three steps ran: two on game.example, one on other.example.
    (call,) = _judge_calls(seam.provider)
    assert len(call["state"]["steps"]) == 3
    assert hint["notes"] == ["Press ArrowLeft ran"] and hint["kept"] == 1
    assert judge.recall("other.example") == ["Press ArrowLeft ran"]
    assert judge.recall("game.example") == ["kept for the game"]
    # The game's notes rode the loop's requests only while the page was on the game.
    loop_calls = [c for c in seam.provider.calls if c not in _judge_calls(seam.provider)]
    with_notes = [decide_mod.NOTES_KEY in c["state"] for c in loop_calls]
    assert with_notes[:2] == [True, True] and not any(with_notes[2:])
    assert decide_mod.NOTES_KEY not in call["state"]


def test_another_site_sees_no_notes(seam, notes, tmp_path):
    seam.write(**{consent.STATE_KEY_MEMORY_TEXT: True})
    judge.remember("other.example", ["Press ArrowLeft ran"])
    seam.provider = Provider(answers(lesson=0.02))
    _run(GOAL, _ctx(Site(), tmp_path)[0])
    assert all("earlier_runs_on_this_site" not in c["state"] for c in seam.provider.calls)


def test_without_recalled_memory_consent_notes_never_reach_the_provider(seam, notes, tmp_path):
    judge.remember("game.example", ["kept earlier"])
    seam.provider = Provider(answers(done_after=3))
    result = _run(GOAL, _ctx(Site(), tmp_path)[0])
    assert result["stop"] == "done" and result["judge"]["verdict"] == "success"
    assert seam.provider.calls
    assert all(decide_mod.NOTES_KEY not in c["state"] for c in seam.provider.calls)
    # The hint to the agent stays on this machine and is still given.
    nav = _run({"url": "https://game.example/"}, _ctx(Site(), tmp_path)[0], "navigate")
    assert nav["site_notes"]["notes"] == ["Press ArrowLeft ran", "kept earlier"]


def test_a_request_with_notes_is_refused_when_the_scope_goes_between_check_and_send(
    seam, notes, tmp_path, monkeypatch
):
    judge.remember("game.example", ["kept earlier"])
    seam.write(**{consent.STATE_KEY_MEMORY_TEXT: False})
    # The browser's own check says yes; the keystone the gate reads says no.
    monkeypatch.setattr(decide_mod, "notes_may_leave", lambda: True)
    seam.provider = Provider(answers(done_after=3))
    result = _run(GOAL, _ctx(Site(), tmp_path)[0])
    assert result["code"] == "not_available" and seam.provider.calls == []


# -- the notes store ----------------------------------------------------------------


def test_notes_are_newest_first_deduplicated_and_bounded(notes):
    judge.remember("a.example", ["one", "two"], now=1)
    judge.remember("a.example", ["three", "one", "four", "five", "six"], now=2)
    assert judge.recall("a.example") == ["three", "one", "four", "five", "six"]
    judge.remember("a.example", ["seven"], now=3)
    assert judge.recall("a.example") == ["seven", "three", "one", "four", "five"]


def test_the_oldest_site_is_dropped_past_the_cap(notes, monkeypatch):
    monkeypatch.setattr(judge, "MAX_SITES", 2)
    write = atomic_write_mod.atomic_write
    stamps = iter(range(1_600_000_000, 1_600_000_008, 2))

    def write_then_stamp(path, *args, **kwargs):
        # Each site's file is stamped before the store prunes, so no stamp is the clock's.
        write(path, *args, **kwargs)
        stamp = next(stamps)
        os.utime(path, (stamp, stamp))

    monkeypatch.setattr(atomic_write_mod, "atomic_write", write_then_stamp)
    for host in ("a.example", "b.example", "c.example", "d.example"):
        judge.remember(host, ["x"])
    assert judge.recall("a.example") == [] and judge.recall("b.example") == []
    assert judge.recall("c.example") == ["x"] and judge.recall("d.example") == ["x"]


def test_an_oversized_or_broken_file_reads_as_no_notes(notes):
    judge.remember("a.example", ["x"])
    path = judge._path("a.example")
    path.write_text("{" * (judge._FILE_CAP + 1), encoding="utf-8")
    assert judge.recall("a.example") == []
    path.write_text("not json", encoding="utf-8")
    assert judge.recall("a.example") == []


@requires_symlinks
def test_a_linked_file_reads_as_no_notes(notes, tmp_path):
    judge.remember("a.example", ["x"])
    path = judge._path("a.example")
    path.unlink()
    target = tmp_path / "elsewhere.json"
    target.write_text(json.dumps({"notes": [{"text": "planted"}]}), encoding="utf-8")
    path.symlink_to(target)
    assert judge.recall("a.example") == []


def test_the_notes_file_holds_no_host_name(notes):
    judge.remember("private.example", ["x"])
    (path,) = notes.glob("*.json")
    assert "private" not in path.name and "private" not in path.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("raw", "kept"),
    [
        ('Type into textbox "Email" value "ann@example.com" ran', 'Type into textbox "Email" ran'),
        ('Click link "mail ann@example.com" ran', 'Click link "mail [email]" ran'),
        ('Click link "https://x.example/a?q=1" ran', 'Click link "[link]" ran'),
        ('Click button "Order 1234 5678 9012" ran', 'Click button "Order [number]" ran'),
        ("Click e12 ran", "Click an element ran"),
        ("Select e3:2 ran", "Select an element ran"),
        ('Click button "abcdefghijklmnopqrstuvwxyz0123" ran', 'Click button "[token]" ran'),
    ],
)
def test_a_note_loses_values_addresses_links_numbers_tokens_and_refs(raw, kept):
    assert judge.scrub(raw) == kept


def test_a_note_holding_a_credential_is_redacted_and_cut():
    token = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
    line = judge.scrub(f'Click button "{token}" ran')
    assert token not in line and "ghp_" not in line
    cut = judge.scrub("Click " + "word " * 100)
    assert len(cut) <= judge.NOTE_CAP and cut.endswith("\u2026")


def test_a_note_keeps_no_part_of_a_short_key_at_its_cut():
    # The shortest plain key of this prefix. The rule table reads it, so the note is kept
    # clear of it by the mask rather than by the cut; the gate refuses it either way.
    key = "sk-" + "a1B2c3D4e5" * 2
    assert gate.scrub_reason("", [], unclipped=key) == gate.ERROR_SCRUBBED_CREDENTIAL
    line = judge.scrub("Click " + "w " * 50 + key + " ran")
    assert key not in line and key[3:] not in line
    assert len(line) <= judge.NOTE_CAP


def test_a_note_built_from_a_step_keeps_no_field_value():
    # The step labels the loop records carry the field's value as the page shows it.
    steps = [judge.Step('Type into textbox "Email" value "ann@example.com"', "no_change")]
    hint = judge.verdict(
        {
            "success": 0.05,
            "bot_block": 0.02,
            "told_how_to_answer": 0.02,
            "failure": ("no_progress", 0.9),
            "lessons": [0.95],
        },
        "done",
        steps,
    )
    assert hint["notes"] == ['Type into textbox "Email" ran, but the page did not change']


def test_a_typed_field_note_keeps_no_part_of_its_value():
    from kiro_crew.browser_harness import reflex_space

    row = {
        "ref": "e4",
        "role": "textbox",
        "name": "Message",
        "value": 'Please keep "the private case details" to yourself',
        "ops": ["type"],
        "g": "g4",
    }
    ((_ref, move),) = reflex_space._targets("type", row)
    assert "private case" in move.label
    assert move.note == "Type into textbox"
    assert "private" not in judge.scrub(move.note + " ran")
    # An unlabelled field whose accessible name falls back to its value.
    unlabelled = {**row, "name": "the private case details", "ops": ["click", "type"]}
    for op in ("click", "type"):
        ((_r, m),) = reflex_space._targets(op, unlabelled)
        assert "private" not in m.note, m.note
    ((_r, button),) = reflex_space._targets(
        "click", {"ref": "e6", "role": "button", "name": "Search"}
    )
    assert button.note == 'Click button "Search"'
    select = {
        "ref": "e5",
        "role": "combobox",
        "name": "Country",
        "value": "Iceland",
        "options": [{"i": 0, "label": "Iceland"}],
        "g": "g5",
    }
    ((_opt, chosen),) = reflex_space._targets("select", select)
    assert "Iceland" not in chosen.note and chosen.note.startswith("Select an option in")


def test_a_bound_move_reused_as_a_target_takes_the_value_free_note():
    from kiro_crew.browser_harness import reflex_space

    bound = reflex_space.Move("type e4", "type", "Type into e4", {"ref": "e4", "text": "hi"})
    known: dict[str, Any] = {}
    row = {
        "ref": "e4",
        "role": "textbox",
        "name": "Message",
        "value": 'Please keep "the private case details" to yourself',
        "ops": ["type"],
        "g": "g4",
    }
    reflex_space.build([bound], ("type",), None, [row], ["hi"], known, wait=False)
    held = known["type e4"]
    assert "private case" in held.label
    assert held.note == "Type into textbox"


@pytest.mark.parametrize(
    ("url", "host"),
    [
        ("https://Shop.Example/path?q=1", "shop.example"),
        ("http://127.0.0.1:8080/x", "127.0.0.1:8080"),
        ("about:blank", ""),
        ("file:///etc/passwd", ""),
        ("https://", ""),
        (None, ""),
    ],
)
def test_the_site_is_the_host_and_port(url, host):
    assert judge.host_of(url) == host


# -- structure ------------------------------------------------------------------------


def test_the_judge_reaches_the_seam_only_through_decide():
    tree = ast.parse((SRC / "browser_harness" / "judge.py").read_text(encoding="utf-8"))
    modules = {node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    assert not any(m.startswith("kiro_crew.decisions") for m in modules)


def test_the_notes_leaf_is_the_hidden_ipc_leaf():
    from kiro_crew.browser_harness import supervisor

    assert judge.IPC_LEAF == supervisor.IPC_LEAF
