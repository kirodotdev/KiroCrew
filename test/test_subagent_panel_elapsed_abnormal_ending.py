"""A rebuilt panel card's duration is the run's recorded runtime, not its last output.

A run that times out, fails, is reaped or is stopped never rewrites ``result.txt`` at
its ending (``write_finished_result(None)`` caps the streamed file in place, and only
when it is over the cap), so the file's mtime is the moment of its LAST streamed
chunk. ``_panel_record`` took the earlier of that and the tombstone's ``died`` as the
end of the run, so a 30-minute run that streamed its opening line in the first
minute and then worked in tools was rebuilt as a 1-minute card, while its tombstone
recorded ``elapsed=1800`` (the value ``spawn_status`` and the terminal event report).

Each case leaves its folder through the real writers: ``create_agent_folder``,
``write_result_chunk``, ``write_finished_result``, ``write_tombstone`` and
``mark_delivered``, with ``clear_tombstone`` for the shutdown drain. Shared fixture: ``subagent_panel_durable_replay_helpers``.
"""

from __future__ import annotations

import json
import os
import time

import pytest
from subagent_panel_durable_replay_helpers import (  # noqa: F401 -- the fixture is requested by name
    DAY,
    agent_root_fixture,
    panel,
)

from kiro_crew.subagent_persistence import (
    clear_tombstone,
    create_agent_folder,
    mark_delivered,
    write_finished_result,
    write_result_chunk,
    write_tombstone,
)


def _started_ago(agent_root, agent_id: str, seconds: float):
    create_agent_folder(agent_id, task="audit the repo", parent_session="dashboard:chat-1")
    folder = agent_root / agent_id
    state = json.loads((folder / "state.json").read_text(encoding="utf-8"))
    # A whole even second: a stamp counted from it in even seconds is stored as it is
    # by a volume that keeps mtimes in one- or two-second steps.
    state["started"] = (time.time() - seconds) // 2 * 2
    (folder / "state.json").write_text(json.dumps(state), encoding="utf-8")
    return folder, state["started"]


def _run_that_streamed_early(agent_root, agent_id: str, *, ran_for: float, spoke_at: float):
    """A run started *ran_for* seconds ago whose only text streamed *spoke_at* s in."""
    folder, started = _started_ago(agent_root, agent_id, ran_for)
    assert write_result_chunk(agent_id, "Looking at the repository layout first.", fresh=True)
    # From the persisted start, so the derived span is exactly *spoke_at*.
    spoke = started + spoke_at
    os.utime(folder / "result.txt", (spoke, spoke))
    # A non-completed ending: the streamed file is left as it is (under the cap).
    write_finished_result(agent_id, None)
    return folder


@pytest.mark.parametrize("ran_for", [600.0, 1800.0, 7200.0])
def test_a_timed_out_run_is_rebuilt_with_its_recorded_runtime(agent_root, ran_for):
    _run_that_streamed_early(agent_root, "tout111", ran_for=ran_for, spoke_at=60.0)
    write_tombstone(
        "tout111",
        cause="timeout",
        recovery_action="partial_result",
        outcome="failed",
        elapsed=ran_for,
        credits=4.5,
        detail=f"Timed out after {int(ran_for)}s",
    )
    (record,) = panel(keep=10, max_age_secs=DAY)
    assert record["outcome"] == "failed"
    assert (
        record["elapsed"] == ran_for
    ), f"the card says the run took {record['elapsed']:.0f}s; its tombstone says {ran_for:.0f}s"


def test_a_stopped_run_is_rebuilt_with_its_recorded_runtime(agent_root):
    _run_that_streamed_early(agent_root, "stop111", ran_for=1200.0, spoke_at=30.0)
    write_tombstone(
        "stop111",
        cause="cancelled",
        recovery_action="partial_result",
        outcome="stopped",
        elapsed=1200.0,
        credits=1.0,
    )
    (record,) = panel(keep=10, max_age_secs=DAY)
    assert record["stopped"] is True
    assert (
        record["elapsed"] == 1200.0
    ), f"the card says the run took {record['elapsed']:.0f}s; its tombstone says 1200s"


def test_a_delivered_run_with_recorded_usage_keeps_it(agent_root):
    """The ordinary delivered path: ``mark_delivered`` records the run's own elapsed."""
    _started_ago(agent_root, "dlv111", 900.0)
    write_finished_result("dlv111", "")  # a whole, empty answer: no result.txt
    mark_delivered("dlv111", elapsed=300.0, credits=2.0)  # read 10 min after it ended
    (record,) = panel(keep=10, max_age_secs=DAY)
    assert record["outcome"] == "completed"
    assert (
        record["elapsed"] == 300.0
    ), f"the card says the run took {record['elapsed']:.0f}s; its tombstone says 300s"


def test_a_run_whose_answer_waits_for_its_parent_shows_its_own_runtime(agent_root):
    """No tombstone yet: the span ends at the answer's write, not at a later state write."""
    folder, started = _started_ago(agent_root, "und111", 900.0)
    write_finished_result("und111", "The whole answer.")  # stamps the state now, at 900 s
    wrote = started + 300.0
    os.utime(folder / "result.txt", (wrote, wrote))
    (record,) = panel(keep=10, max_age_secs=DAY)
    assert record["outcome"] == "completed"
    # The tolerance covers only the file system's mtime resolution.
    assert record["elapsed"] == pytest.approx(300.0, abs=0.01)


@pytest.mark.parametrize("recorded", [{}, {"elapsed": 0}])
def test_a_tombstone_recording_no_runtime_keeps_the_derived_span(agent_root, recorded):
    """A restart's tombstone records no ``elapsed``: the span to the last write stands."""
    _run_that_streamed_early(agent_root, "rst111", ran_for=1200.0, spoke_at=90.0)
    write_tombstone(
        "rst111",
        cause="gateway_restart",
        recovery_action="partial_result",
        outcome="failed",
        **recorded,
    )
    (record,) = panel(keep=10, max_age_secs=DAY)
    # The tolerance covers only the file system's mtime resolution.
    assert record["elapsed"] == pytest.approx(
        90.0, abs=0.01
    ), f"the card says the run took {record['elapsed']:.0f}s; its last write was at 90s"


def _timed_out(agent_root, agent_id: str):
    _run_that_streamed_early(agent_root, agent_id, ran_for=1800.0, spoke_at=60.0)
    write_tombstone(
        agent_id,
        cause="timeout",
        recovery_action="partial_result",
        outcome="failed",
        elapsed=1800.0,
        credits=4.5,
    )


def test_a_later_write_without_usage_keeps_the_recorded_runtime(agent_root):
    """A delivery acknowledgement passing no usage carries the ending's forward."""
    _timed_out(agent_root, "ack111")
    mark_delivered("ack111")
    (record,) = panel(keep=10, max_age_secs=DAY)
    assert record["elapsed"] == 1800.0
    tombstone = json.loads((agent_root / "ack111" / "tombstone.json").read_text("utf-8"))
    assert tombstone["credits"] == 4.5


def test_a_restart_replacing_a_cleared_ending_keeps_the_recorded_runtime(agent_root):
    """Shutdown clears the ending; the next start's reconcile writes one with no usage."""
    _timed_out(agent_root, "clr111")
    assert clear_tombstone("clr111")
    write_tombstone("clr111", cause="gateway_restart", recovery_action="partial_result")
    (record,) = panel(keep=10, max_age_secs=DAY)
    assert (
        record["elapsed"] == 1800.0
    ), f"the card says the run took {record['elapsed']:.0f}s; its ending recorded 1800s"


def test_an_earlier_claims_runtime_is_not_shown_for_a_new_run(agent_root):
    """A row claimed again keeps the earlier attempt's tombstone until its own ending."""
    _timed_out(agent_root, "rcl111")
    folder = agent_root / "rcl111"
    state = json.loads((folder / "state.json").read_text(encoding="utf-8"))
    state["started"] = time.time() - 120.0
    (folder / "state.json").write_text(json.dumps(state), encoding="utf-8")
    (record,) = panel(keep=10, max_age_secs=DAY)
    # The earlier claim's last write precedes the new start, so the span is 0.
    assert record["elapsed"] == 0.0
    write_tombstone("rcl111", cause="gateway_restart", recovery_action="partial_result")
    tombstone = json.loads((folder / "tombstone.json").read_text(encoding="utf-8"))
    assert "elapsed" not in tombstone and "credits" not in tombstone
