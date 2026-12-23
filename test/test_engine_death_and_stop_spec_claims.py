"""The numbers three specs give for the runtime fabric's reach are the code's numbers.

- runtime-ownership.md: how far one engine's death reaches with the fabric on, the
  sessions one engine serves when no number is stored, and that a person's own
  engine holds that many of the person's chats, with one sign-in client for them.
- learn-cron-dashboard.md: a Stop of a live bound worker files nothing, so its item
  is left to the stall wake after the quiet window, on the patrol's interval; the
  "not resumed" rule names worker recovery as its subject.
- resource-protection.md, row ``macOS memory (none)``: what the fabric lifts on macOS
  where chats share engines, the agent budget's width there per machine size, and
  what bounds a fast batch there with no CPU class. Its Known gaps name the
  cross-gateway slice line: an on gateway lifts the soft ceiling an off one wrote.

Each test reads the number from the code, so a changed constant fails here and names
the paragraph to update.
"""

from __future__ import annotations

import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_SPECS = _ROOT / "docs" / "system-specs" / "modules"
_RESOURCE_PROTECTION = _ROOT / "docs" / "architecture" / "resource-protection.md"


def _text(path: Path) -> str:
    return " ".join(path.read_text(encoding="utf-8").split())


def _defines_test(test_file: str, name: str) -> bool:
    source = (_ROOT / "test" / test_file).read_text(encoding="utf-8")
    return re.search(rf"^def {name}\(", source, re.MULTILINE) is not None


def test_runtime_ownership_states_how_far_one_engine_death_reaches() -> None:
    from kiro_crew.config.sections_defaults import (
        DEFAULT_CHAT_RUNTIME_SHARING_MAX_SESSIONS,
        FABRIC_CHAT_RUNTIME_SHARING_MAX_SESSIONS,
    )

    fabric = FABRIC_CHAT_RUNTIME_SHARING_MAX_SESSIONS
    text = _text(_SPECS / "runtime-ownership.md")
    hint = "update runtime-ownership.md after `chat_runtime_cap` reads"
    assert f"`FABRIC_CHAT_RUNTIME_SHARING_MAX_SESSIONS` ({fabric})" in text, hint
    assert f"main's default is {DEFAULT_CHAT_RUNTIME_SHARING_MAX_SESSIONS}" in text, hint
    assert f"re-sends up to {fabric} steps at once" in text, hint


def test_runtime_ownership_states_what_a_people_engine_death_reaches() -> None:
    from kiro_crew.config.sections_defaults import FABRIC_CHAT_RUNTIME_SHARING_MAX_SESSIONS

    fabric = FABRIC_CHAT_RUNTIME_SHARING_MAX_SESSIONS
    text = _text(_SPECS / "runtime-ownership.md")
    hint = "update runtime-ownership.md, the paragraph after `chat_runtime_cap` reads"
    assert (
        f"An engine founded for people's starts still holds up to {fabric} chats of the "
        "gateway's one pool, the owner's and every teammate's alike"
    ) in text, hint
    assert "interrupts each of them that has a turn in flight" in text, hint
    assert "the OAuth client that connection registered" in text, hint


def test_learn_cron_dashboard_leaves_a_plain_stop_to_the_stall_wake() -> None:
    from kiro_crew.conductor_patrol import PATROL_INTERVAL_SECS
    from kiro_crew.work_ledger_records import DEFAULT_STALE_WINDOW_SECS

    text = _text(_SPECS / "learn-cron-dashboard.md")
    hint = "update learn-cron-dashboard.md, the Stop passage of worker recovery"
    assert f"`DEFAULT_STALE_WINDOW_SECS` ({int(DEFAULT_STALE_WINDOW_SECS)} s)" in text, hint
    assert f"`PATROL_INTERVAL_SECS`, {PATROL_INTERVAL_SECS} s" in text, hint
    assert "so worker recovery does not resume it" in text, hint
    cited = "test_a_plain_stop_on_an_idle_worker_that_did_not_die_tells_nothing"
    assert f"`{cited}`" in text, hint
    assert _defines_test("test_worker_recovery_stop_told.py", cited), "the cited test is gone"


def test_resource_protection_names_the_macos_lifts_and_the_budget_width() -> None:
    from kiro_crew.agent_budget import machine_slots
    from kiro_crew.dashboard.work_dispatch_batch import BATCH_START_WIDTH

    rows = [
        line
        for line in _RESOURCE_PROTECTION.read_text(encoding="utf-8").splitlines()
        if line.startswith("| macOS memory (none) |")
    ]
    assert len(rows) == 1
    hint = "update resource-protection.md, row `macOS memory (none)`"
    assert "`agent_budget.machine_slots`" in rows[0], hint
    assert f"{machine_slots(8 * 1024)} turns on 8 GiB" in rows[0], hint
    assert f"{machine_slots(16 * 1024)} turns on 16 GiB" in rows[0], hint
    assert f"{machine_slots(48 * 1024)} turns on 48 GiB" in rows[0], hint
    assert "kernel memory-pressure hold" in rows[0], hint
    assert "no background `CPUWeight`" in rows[0], hint
    assert f"`work_dispatch_batch.BATCH_START_WIDTH` ({BATCH_START_WIDTH})" in rows[0], hint


def test_resource_protection_names_the_cross_gateway_slice_line() -> None:
    text = _RESOURCE_PROTECTION.read_text(encoding="utf-8")
    gaps = " ".join(text.split("\n## Known gaps\n", 1)[1].split("\n## ", 1)[0].split())
    hint = "update resource-protection.md, Known gaps: the cross-gateway slice line"
    assert "`sandbox_slice_fabric.restore_own_slice_pair`" in gaps, hint
    # A clean stop gives the line back, which the give-back's own tests run; a kill does not.
    assert "`sandbox_slice_fabric.give_back_main_pair`" in gaps, hint
    assert "A killed gateway gives nothing back" in gaps, hint
    cited = "test_e_two_gateways_do_not_take_turns"
    assert f"`{cited}`" in gaps, hint
    assert _defines_test("test_agents_slice_sticky.py", cited), "the cited test is gone"
