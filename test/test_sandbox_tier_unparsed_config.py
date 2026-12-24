"""``configured_sandbox_mode`` while a config file is present but does not parse.

The load answers the defaults for a file that does not parse, so the reader raises
that answer to the tier this process last read from files that all parsed, ranked on
the governance ``sandbox`` scale. It never lowers the answer, and it never raises
``off``: whether a sandbox applies at all stays the load's answer. The config takes
``auto``, ``strict`` and ``off`` for ``agent.sandbox``; the rule for the scale's other
tiers is held on the ranking helper itself.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from kiro_crew import sandbox_tiers
from kiro_crew.config.loader_locations import config_local_path, config_path

TORN = '{"agent": {"sandbox": "strict",}}'


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _agent(**agent: str) -> str:
    return json.dumps({"agent": agent})


def _read_whole(mode: str) -> None:
    """Read *mode* from a config that parses, so the reader keeps it."""
    _write(config_path(), _agent(sandbox=mode))
    assert sandbox_tiers.configured_sandbox_mode() == mode


def test_a_parsing_config_answers_its_own_tier_in_order() -> None:
    for mode in ("strict", "off", "auto", "strict"):
        _write(config_path(), _agent(sandbox=mode))
        assert sandbox_tiers.configured_sandbox_mode() == mode


def test_a_torn_config_keeps_the_strict_tier_read_whole() -> None:
    """The issue's case: the load answers the default ``auto`` for the torn file."""
    _read_whole("strict")
    _write(config_path(), TORN)
    assert sandbox_tiers.configured_sandbox_mode() == "strict"


def test_a_torn_overlay_keeps_a_stricter_tier_than_the_base() -> None:
    _write(config_path(), _agent(sandbox="auto"))
    _write(config_local_path(), _agent(sandbox="strict"))
    assert sandbox_tiers.configured_sandbox_mode() == "strict"
    _write(config_local_path(), TORN)
    assert sandbox_tiers.configured_sandbox_mode() == "strict"


@pytest.mark.parametrize("kept", ["auto", "strict"])
def test_a_load_that_answers_off_stays_off(kept: str) -> None:
    """A file that still parses says ``off``: the kept tier does not turn it on."""
    _write(config_path(), _agent(sandbox="off"))
    _write(config_local_path(), _agent(sandbox=kept))
    assert sandbox_tiers.configured_sandbox_mode() == kept
    _write(config_local_path(), TORN)
    assert sandbox_tiers.configured_sandbox_mode() == "off"


@pytest.mark.parametrize(("kept", "base"), [("off", "auto"), ("off", "strict"), ("auto", "strict")])
def test_a_kept_tier_below_the_load_answers_the_load(kept: str, base: str) -> None:
    _write(config_path(), _agent(sandbox=base))
    _write(config_local_path(), _agent(sandbox=kept))
    assert sandbox_tiers.configured_sandbox_mode() == kept
    _write(config_local_path(), TORN)
    assert sandbox_tiers.configured_sandbox_mode() == base


def test_a_torn_config_with_no_kept_tier_answers_the_load() -> None:
    _write(config_path(), TORN)
    assert sandbox_tiers.configured_sandbox_mode() == "auto"
    assert sandbox_tiers._SANDBOX_MODE_KEPT == {}


def test_a_torn_read_does_not_replace_the_kept_tier() -> None:
    _read_whole("strict")
    _write(config_path(), TORN)
    assert sandbox_tiers.configured_sandbox_mode() == "strict"
    assert sandbox_tiers._SANDBOX_MODE_KEPT == {"mode": "strict"}


def test_a_config_that_parses_again_answers_its_own_tier() -> None:
    """The owner lowered the tier and fixed the file: the kept tier stops applying."""
    _read_whole("strict")
    _write(config_path(), TORN)
    assert sandbox_tiers.configured_sandbox_mode() == "strict"
    _read_whole("auto")
    _write(config_path(), TORN)
    assert sandbox_tiers.configured_sandbox_mode() == "auto"


def test_the_config_read_and_the_kept_write_share_one_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A second reader waits for the first, so the kept tier is the one read last.

    Without that, a read that began before a save and finished after a newer read
    would keep the older tier, in either order of finishing.
    """
    from kiro_crew.config.loader import KiroCrewConfig

    real_load = KiroCrewConfig.load
    _write(config_path(), _agent(sandbox="strict"))
    in_load, release = threading.Event(), threading.Event()
    answers: list[str] = []

    def load() -> object:
        in_load.set()
        assert release.wait(30), "the test never released the parked read"
        return real_load()

    monkeypatch.setattr(KiroCrewConfig, "load", load)
    reader = threading.Thread(
        target=lambda: answers.append(sandbox_tiers.configured_sandbox_mode()), daemon=True
    )
    reader.start()
    try:
        assert in_load.wait(30), "the reader never reached the config read"
        # Parked inside the read: another thread cannot take the lock now.
        assert sandbox_tiers._SANDBOX_MODE_KEPT_LOCK.acquire(blocking=False) is False
    finally:
        release.set()
        reader.join(30)
    assert not reader.is_alive()
    assert answers == ["strict"]
    assert sandbox_tiers._SANDBOX_MODE_KEPT == {"mode": "strict"}


def test_a_kept_tier_off_the_scale_answers_the_load(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sandbox_tiers, "_SANDBOX_MODE_KEPT", {"mode": "bogus"})
    _write(config_path(), TORN)
    assert sandbox_tiers.configured_sandbox_mode() == "auto"


def test_the_kept_tier_starts_empty_in_every_test() -> None:
    """The suite's reset: no tier an earlier test read is kept here."""
    assert sandbox_tiers._SANDBOX_MODE_KEPT == {}


@pytest.mark.parametrize(
    ("mode", "kept", "expected"),
    [
        ("off", "standard", "off"),
        ("off", "cc", "off"),
        ("off", "strict", "off"),
        ("auto", "cc", "cc"),
        ("standard", "cc", "cc"),
        ("standard", "strict", "strict"),
        ("cc", "strict", "strict"),
        ("cc", "standard", "cc"),
        ("strict", "auto", "strict"),
        ("auto", "standard", "auto"),
        ("auto", "off", "auto"),
        ("bogus", "strict", "bogus"),
    ],
)
def test_the_ranking_raises_only_a_tier_that_is_on(
    mode: str, kept: str, expected: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sandbox_tiers, "_SANDBOX_MODE_KEPT", {"mode": kept})
    assert sandbox_tiers._raised_to_kept_sandbox_mode(mode) == expected


def test_the_ranking_with_no_kept_tier_answers_the_mode() -> None:
    for mode in ("off", "auto", "standard", "cc", "strict"):
        assert sandbox_tiers._raised_to_kept_sandbox_mode(mode) == mode
