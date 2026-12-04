"""The backend SDK's ``stricter_sandbox_mode``: the gateway's tier clamp with the caller's floor.

Seam level 48. What is pinned: the name is the clamp every spawn path applies
(``sandbox._clamp_sandbox_mode_to_floor``), looked up at call time so nothing is a copy;
the strictness order is governance's, so a tier added there is ordered with no change
here; a mode the order does not know is clamped up, never read as looser; ``auto`` reads
as ``standard``; the answer is always a tier the spawn names take, the loosest at least as
strict (``cc`` answers ``strict``, ``off`` answers ``standard``), and a tier no spawn tier
reaches refuses the child; a floor outside the order and a non-``str`` argument raise before
the clamp runs.
"""

from __future__ import annotations

import pytest

from kiro_crew import edition_locks, sandbox
from kiro_crew.apps import backend_sdk as sdk
from kiro_crew.platform import governance


@pytest.fixture
def oss_build(monkeypatch: pytest.MonkeyPatch) -> None:
    """A build that can run ``off``, so the order alone decides."""
    monkeypatch.setattr(edition_locks, "locked_off", lambda: False)


def test_the_name_is_exported_at_seam_level_forty_eight() -> None:
    assert "stricter_sandbox_mode" in sdk.__all__ and "stricter_sandbox_mode" in dir(sdk)
    assert sdk._LAZY_EXPORTS["stricter_sandbox_mode"] == "spawn"
    assert sdk._EXPORT_LEVELS["stricter_sandbox_mode"] == 48 <= sdk.SDK_LEVEL
    assert callable(sdk.stricter_sandbox_mode)


@pytest.mark.parametrize(
    ("mode", "floor", "answer"),
    [
        ("off", "standard", "standard"),
        ("auto", "standard", "standard"),
        ("standard", "standard", "standard"),
        ("cc", "standard", "strict"),
        ("strict", "standard", "strict"),
        ("standard", "strict", "strict"),
        ("cc", "strict", "strict"),
        ("strict", "off", "strict"),
        ("off", "off", "standard"),
        ("standard", "cc", "strict"),
        ("auto", "auto", "standard"),
    ],
)
def test_the_answer_is_the_spawn_tier_for_the_stricter_tier(
    oss_build: None, mode: str, floor: str, answer: str
) -> None:
    assert sdk.stricter_sandbox_mode(mode, floor) == answer


def test_it_is_the_gateway_clamp_looked_up_at_call_time(
    oss_build: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[tuple[str, str]] = []

    def clamp(mode: str, floor: str | None) -> str:
        asked.append((mode, floor))
        return "auto"

    monkeypatch.setattr(sandbox, "_clamp_sandbox_mode_to_floor", clamp)
    assert sdk.stricter_sandbox_mode("cc", "auto") == "standard"
    assert asked == [("cc", "standard")]


def test_a_tier_added_to_the_order_is_ordered_with_no_change_here(
    oss_build: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The registry is one dict shared by its owner and every reader, so the entry is
    # replaced in place.
    monkeypatch.setitem(
        governance._ORDINAL_SCALES, "sandbox", ("off", "standard", "narrow", "cc", "strict")
    )
    assert sdk.stricter_sandbox_mode("narrow", "standard") == "strict"
    assert sdk.stricter_sandbox_mode("standard", "narrow") == "strict"


def test_a_tier_no_spawn_reaches_refuses_the_child(
    oss_build: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A tier added above ``strict`` has no spawn tier as strict: the child is refused."""
    monkeypatch.setitem(
        governance._ORDINAL_SCALES, "sandbox", ("off", "standard", "cc", "strict", "sealed")
    )
    with pytest.raises(sdk.SandboxUnavailableError, match="no spawn tier"):
        sdk.stricter_sandbox_mode("strict", "sealed")
    with pytest.raises(sdk.SandboxUnavailableError):
        sdk.stricter_sandbox_mode("sealed", "standard")


def test_every_answer_is_a_tier_the_spawn_names_take(oss_build: None) -> None:
    from kiro_crew.apps.backend_sdk import spawn

    for mode in ("off", "auto", "standard", "cc", "strict", "unknown"):
        for floor in ("off", "auto", "standard", "cc", "strict"):
            assert sdk.stricter_sandbox_mode(mode, floor) in spawn.SANDBOX_MODES, (mode, floor)


def test_an_unknown_mode_is_clamped_up_to_the_floor(oss_build: None) -> None:
    assert sdk.stricter_sandbox_mode("nonsense", "standard") == "standard"
    assert sdk.stricter_sandbox_mode("", "strict") == "strict"


@pytest.mark.parametrize("lts", [False, True])
def test_off_is_never_the_answer_on_any_build(monkeypatch: pytest.MonkeyPatch, lts: bool) -> None:
    """No spawn runs ``off``; an LTS build's clamp already reads it as the shipped tier."""
    monkeypatch.setattr(edition_locks, "locked_off", lambda: lts)
    assert sdk.stricter_sandbox_mode("off", "off") == "standard"


@pytest.mark.parametrize("floor", ["sealed", "", "STRICT", "none"])
def test_a_floor_outside_the_order_raises_before_the_clamp(
    monkeypatch: pytest.MonkeyPatch, floor: str
) -> None:
    monkeypatch.setattr(
        sandbox, "_clamp_sandbox_mode_to_floor", lambda *a: pytest.fail("clamp ran")
    )
    with pytest.raises(ValueError, match="unknown sandbox tier"):
        sdk.stricter_sandbox_mode("standard", floor)


@pytest.mark.parametrize(("mode", "floor"), [(None, "standard"), ("standard", None), (1, 2)])
def test_a_non_string_argument_raises(mode: object, floor: object) -> None:
    with pytest.raises(TypeError):
        sdk.stricter_sandbox_mode(mode, floor)  # type: ignore[arg-type]
