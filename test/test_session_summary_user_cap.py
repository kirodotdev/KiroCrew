"""The 4,000-character user cap must not change what the summarizer is told.

``extract_turns`` keeps the head of a user message longer than ``max_user_chars``.
Two things follow from that cut and are counted here:

* the rendered input says the message was cut (``ASSISTANT [excerpt]`` already
  says it for an assistant row), so the model does not read a pasted log with
  the question after it as a message that asked nothing;
* a resend is a verbatim repeat of the WHOLE message, so a long prompt sent
  again with a different ending is a new request, not
  ``[resend of turn N, not a new request]``.

Sizes: 1, 5 and 20 long messages in one session.
"""

from __future__ import annotations

import pytest

from kiro_crew.session_summary import (
    MAX_USER_CHARS,
    extract_turns,
    render_bounded_input,
    render_input,
)


def _rec(role, content):
    return {"role": role, "content": content}


def _mark(chars=MAX_USER_CHARS):
    return f"[first {chars} characters of a longer message]"


#: A pasted CI log comfortably past the cap.
_LOG = "".join(f"2026-12-10T10:{i // 60:02d}:{i % 60:02d}Z step {i} ok\n" for i in range(240))
assert len(_LOG) > MAX_USER_CHARS


@pytest.mark.parametrize("n", [1, 5, 20])
def test_every_cut_user_message_is_marked_in_the_input(n):
    records = []
    for i in range(n):
        records.append(_rec("user", f"{_LOG}\nWhy did run {i} fail at the deploy step?"))
        records.append(_rec("assistant", f"Run {i} failed because of the missing secret."))
    turns = extract_turns(records)
    assert sum(1 for t in turns if t.role == "user" and t.truncated) == n
    assert render_input(turns).count(_mark()) == n
    # Over the 40,000 budget the bounded input keeps or drops whole user turns;
    # every one it keeps still carries the mark.
    bounded = render_bounded_input(turns)
    assert bounded.count(_mark()) == bounded.count("USER (turn") > 0


def test_a_message_under_the_cap_carries_no_mark():
    turns = extract_turns([_rec("user", "x" * MAX_USER_CHARS), _rec("user", "short")])
    assert not any(t.truncated for t in turns)
    assert "characters of a longer message]" not in render_input(turns)


def test_an_injected_row_past_the_cap_keeps_the_automation_label_only():
    turns = extract_turns([_rec("user", f"[cron notification from 'ci'] {_LOG}")])
    assert turns[0].injected and turns[0].truncated
    rendered = render_input(turns)
    assert rendered.splitlines()[0] == "[automation, not the user]"
    assert "characters of a longer message]" not in rendered


@pytest.mark.parametrize("n", [1, 5, 20])
def test_a_long_message_with_a_new_ending_is_not_a_resend(n):
    records = []
    for i in range(n + 1):
        records.append(_rec("user", f"{_LOG}\nNow fix step {i} only."))
        records.append(_rec("assistant", f"Fixed step {i}."))
    turns = extract_turns(records)
    rendered = render_input(turns)
    assert [t.repeat_of for t in turns if t.role == "user"] == [None] * (n + 1)
    assert rendered.count("[resend of turn") == 0


def test_a_verbatim_resend_of_a_long_message_is_still_marked():
    text = f"{_LOG}\nWhy did it fail?"
    turns = extract_turns([_rec("user", text), _rec("user", text)])
    assert turns[1].repeat_of == 1
    rendered = render_input(turns)
    assert f"USER (turn 2) {_mark()} [resend of turn 1, not a new request]" in rendered


def test_a_callers_own_cap_is_the_one_the_mark_names():
    turns = extract_turns([_rec("user", _LOG)], max_user_chars=1000)
    assert len(turns[0].text) == 1000
    assert render_input(turns).count(_mark(1000)) == 1


def test_merge_back_full_input_and_warm_brief_caps_never_cut():
    from kiro_crew.dashboard.chat_merge_back import _full_branch_input

    rows = [_rec("user", f"{_LOG}\nfix step 1"), _rec("assistant", "done")]
    full = _full_branch_input(rows)
    assert "fix step 1" in full
    assert "characters of a longer message]" not in full
    # warm_task_brief reads task rows with this cap.
    turns = extract_turns(rows, assistant_excerpt_chars=2**62, max_user_chars=2**63 - 1)
    assert not any(t.truncated for t in turns)
    assert "characters of a longer message]" not in render_input(turns)
