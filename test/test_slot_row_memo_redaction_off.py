"""The sidebar-row memos with the owner's credential redaction turned off.

With the setting off the owner's rows show every text as written and everybody
else's stay masked. These tests pin that an unchanged row is reused in that mode
too, that a pass for one reader never shows the strings a pass for the other left
behind, and that turning the setting on masks every row built from that moment,
also in a pass that is half done.
"""

from __future__ import annotations

import asyncio
import json
from collections import Counter
from collections.abc import Callable
from typing import Any

import pytest
from test_slot_row_memo import (  # noqa: F401 -- fixtures
    _frames,
    _no_check_status,
    _register,
    _retitle,
    _state,
    _unmemoized_frames,
)

from kiro_crew import redaction_seams
from kiro_crew.dashboard import slot_projection
from kiro_crew.dashboard import state as state_facade
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.dashboard.state_parts import slots_frame
from kiro_crew.messaging.link import ChannelLink
from kiro_crew.security.redaction_switch import always_scan, owner_view
from kiro_crew.testing.synthetic_credentials import github_classic

_TITLE_CREDENTIAL = github_classic(seed=61)
_REPLY_CREDENTIAL = github_classic(seed=62)
_OPTION_CREDENTIAL = github_classic(seed=63)
_CREDENTIALS = (_TITLE_CREDENTIAL, _REPLY_CREDENTIAL, _OPTION_CREDENTIAL)


@pytest.fixture(autouse=True)
def _published(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """The setting as a gateway publishes it: off, and back to what it was afterwards."""
    _floor_monkeypatch.setattr(redaction_seams, "_redaction_off", False)
    _floor_monkeypatch.setattr(redaction_seams, "_generation", redaction_seams.generation())
    redaction_seams.publish(True)


@pytest.fixture(name="work")
def _work(monkeypatch: pytest.MonkeyPatch) -> Counter[str]:
    """Counts the work a memo saves: transcript scans, link rows and redactions."""
    counts: Counter[str] = Counter()

    def counting(name: str, real: Callable[..., Any]) -> Callable[..., Any]:
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            counts[name] += 1
            return real(*args, **kwargs)

        return wrapper

    monkeypatch.setattr(
        slot_projection, "summarize_rows", counting("summary", slot_projection.summarize_rows)
    )
    monkeypatch.setattr(
        slots_frame, "_build_slot_links", counting("links", slots_frame._build_slot_links)
    )
    monkeypatch.setattr(state_facade, "_redact", counting("redact", state_facade._redact))
    return counts


def _seed(state: DashboardState, count: int) -> list[Any]:
    slots = []
    with state.suspend_slots_push():
        for index in range(count):
            slot = state.get_or_create_slot(f"chat-{index:03d}")
            slot.append("user", f"question {index}", "msg")
            slot.append("assistant", f"answer {index}", "msg")
            slots.append(slot)
    return slots


def _with_credentials(state: DashboardState, key: str) -> Any:
    slot = state.get_or_create_slot(key)
    _retitle(slot, f"rotate {_TITLE_CREDENTIAL}")
    slot.append("user", "which one?", "msg")
    slot.append(
        "assistant",
        f"the key is {_REPLY_CREDENTIAL} [OPTIONS: keep {_OPTION_CREDENTIAL} | drop it]",
        "msg",
    )
    return slot


def _shown(rows: list[dict]) -> set[str]:
    """Which of the credentials *rows* hold as written."""
    text = json.dumps(rows)
    return {credential for credential in _CREDENTIALS if credential in text}


def _unmemoized_rows(state: DashboardState) -> list[dict]:
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(slots_frame, "_row_memo_context", lambda _dashboard: None)
        return state.serialize_slots()


def test_a_second_pass_recomputes_nothing_and_a_changed_chat_costs_one_row(
    state: DashboardState, work: Counter[str]
) -> None:
    slots = _seed(state, 120)
    first = _frames(state)
    work.clear()
    assert _frames(state) == first
    assert work == Counter()

    slots[7].append("assistant", "one more thing", "msg")
    work.clear()
    _frames(state)
    assert work["summary"] == 1
    assert work["links"] == 0

    _retitle(slots[8], "Renamed")
    work.clear()
    _frames(state)
    # The title and the crew mode agent of the one renamed chat.
    assert (work["summary"], work["links"], work["redact"]) == (0, 0, 2)


@pytest.mark.asyncio
async def test_turning_redaction_on_masks_the_rows_a_running_pass_has_left(
    state: DashboardState, monkeypatch: pytest.MonkeyPatch
) -> None:
    for key in ("chat-a", "chat-b", "chat-c"):
        _with_credentials(state, key)
    # Every row's answer as written is in its memo.
    assert _shown(state.serialize_slots()) == set(_CREDENTIALS)
    # A slice ends after each row, so the setting changes once the first row is built.
    monkeypatch.setattr(slots_frame, "SLOT_PASS_SLICE_S", 0.0)

    async def turn_on() -> None:
        redaction_seams.publish(False)

    rows, _ = await asyncio.gather(slots_frame.serialize_slots_yielding(state), turn_on())
    assert [_shown([row]) for row in rows] == [set(_CREDENTIALS), set(), set()]


@pytest.mark.asyncio
async def test_turning_redaction_off_mid_pass_leaves_no_raw_answer_for_a_later_masked_pass(
    state: DashboardState, monkeypatch: pytest.MonkeyPatch
) -> None:
    redaction_seams.publish(False)
    for key in ("chat-a", "chat-b", "chat-c"):
        _with_credentials(state, key)
    monkeypatch.setattr(slots_frame, "SLOT_PASS_SLICE_S", 0.0)

    async def turn_off() -> None:
        redaction_seams.publish(True)

    await asyncio.gather(slots_frame.serialize_slots_yielding(state), turn_off())
    with always_scan():
        assert _shown(state.serialize_slots()) == set()
    redaction_seams.publish(False)
    assert _shown(state.serialize_slots()) == set()


def test_a_setting_that_changes_inside_one_rows_scan_leaves_no_answer(
    state: DashboardState, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The gateway can publish from another thread, so a change can land mid-scan."""
    redaction_seams.publish(False)
    _with_credentials(state, "chat-a")
    real = slot_projection.summarize_rows

    def changing(*args: Any, **kwargs: Any) -> Any:
        redaction_seams.publish(True)
        return real(*args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(slot_projection, "summarize_rows", changing)
        state._slots["chat-a"]._row_summary_memo = None
        assert _REPLY_CREDENTIAL in json.dumps(state.serialize_slots())
    redaction_seams.publish(False)
    assert _shown(state.serialize_slots()) == set()


def test_the_owners_pass_and_a_masked_pass_keep_their_own_answers(
    state: DashboardState, work: Counter[str]
) -> None:
    for key in ("chat-a", "chat-b"):
        _with_credentials(state, key)
    as_written = state.serialize_slots()
    with always_scan():
        masked = state.serialize_slots()
    assert _shown(as_written) == set(_CREDENTIALS)
    assert _shown(masked) == set()
    work.clear()
    for _ in range(3):
        assert state.serialize_slots() == as_written
        with always_scan():
            assert state.serialize_slots() == masked
    # Passes for the two readers in turn reuse both answers.
    assert work == Counter()

    state._slots["chat-a"].append("assistant", f"now {_REPLY_CREDENTIAL}", "msg")
    work.clear()
    assert _REPLY_CREDENTIAL in json.dumps(state.serialize_slots())
    with always_scan():
        assert _shown(state.serialize_slots()) == set()
    assert work["summary"] == 2


def test_an_owner_view_pass_never_feeds_a_masked_one(state: DashboardState) -> None:
    """The Files view scope shows text as written whatever the published setting is."""
    redaction_seams.publish(False)
    _with_credentials(state, "chat-a")
    with owner_view():
        shown = state.serialize_slots()
        assert _shown(shown) == set(_CREDENTIALS)
        assert state.serialize_slots() == shown
    assert _shown(state.serialize_slots()) == set()


def test_a_link_target_follows_the_seam_the_pass_runs_in(state: DashboardState) -> None:
    """A channel target is masked in the caller's own context, not in the chat seam.

    With the setting off a pass started inside the chat turn shows its tail and one
    started by a request does not, so neither may answer for the other.
    """
    target = github_classic(seed=64)
    _register(state, "discord", True)
    state.get_or_create_slot("chat-a").append("user", "hi", "msg")
    state.sessions.set_mirror_link("dashboard:chat-a", ChannelLink("discord", target, None))

    def targets() -> tuple[str, str]:
        return json.dumps(state.serialize_slots()), json.dumps(_unmemoized_rows(state))

    outside, outside_reference = targets()
    with redaction_seams.output_seam(redaction_seams.CHAT):
        inside, inside_reference = targets()
    again, _ = targets()
    assert outside == outside_reference == again
    assert inside == inside_reference
    assert "redacted" in outside
    assert inside != outside


def test_a_link_target_follows_the_exempt_addresses(
    state: DashboardState, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A rule input that only the masked passes read still misses the link memo."""
    from kiro_crew.security import redaction

    _register(state, "discord", True)
    state.get_or_create_slot("chat-a").append("user", "hi", "msg")
    state.sessions.set_mirror_link("dashboard:chat-a", ChannelLink("discord", "123456789", None))
    builds: list[str] = []
    real = slots_frame._build_slot_links

    def counting(self: Any, slot: Any, session_key: str) -> Any:
        builds.append(session_key)
        return real(self, slot, session_key)

    monkeypatch.setattr(slots_frame, "_build_slot_links", counting)
    state.serialize_slots()
    builds.clear()
    state.serialize_slots()
    assert builds == []
    monkeypatch.setattr(
        redaction, "_token_param_exempt_prefixes", lambda: ("https://tenant.example.com/",)
    )
    state.serialize_slots()
    assert builds == ["dashboard:chat-a"]


def test_frames_equal_the_unmemoized_ones(state: DashboardState) -> None:
    slot = _with_credentials(state, "chat-a")
    other = _with_credentials(state, "chat-b")
    for change in (
        lambda: slot.append("user", "thanks", "msg"),
        lambda: other.messages[-1].update(content=f"new {_OPTION_CREDENTIAL}"),
        lambda: _retitle(other, "No credential"),
        lambda: redaction_seams.publish(False),
        lambda: slot.append("assistant", f"again {_REPLY_CREDENTIAL}", "msg"),
        lambda: redaction_seams.publish(True),
    ):
        change()
        memoized = _frames(state)
        assert _frames(state) == memoized
        assert memoized == _unmemoized_frames(state)
        assert bool(_shown(state.serialize_slots())) == redaction_seams.published_off()
