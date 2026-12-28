"""A WSL gateway that falls back to Kiro's Chromium says the Windows browsers are not used."""

from __future__ import annotations

from pathlib import Path

import pytest

from kiro_crew import sandbox_probe
from kiro_crew.browser_harness import discover
from kiro_crew.browser_harness.discover import HostFacts, choose_browser
from kiro_crew.browser_harness.supervisor import HarnessSupervisor

_KIRO = Path("/home/x/.kiro/crew/browser-harness/chromium/v/chrome")
_CHROME = Path("/usr/bin/google-chrome")


@pytest.mark.parametrize("choice", ["auto", "user_chrome"])
def test_a_wsl_fallback_to_kiro_chromium_names_the_windows_browsers(choice: str) -> None:
    picked = choose_browser(
        {"choice": choice}, "linux", facts=HostFacts(wsl=True), kiro_chromium=_KIRO
    )
    assert (picked.kind, picked.headless) == ("kiro_chromium", True)
    assert picked.reason == discover.WSL_REASON
    assert picked.as_dict() == {
        "kind": "kiro_chromium",
        "headless": True,
        "reason": discover.WSL_REASON,
    }


@pytest.mark.parametrize("choice", ["auto", "user_chrome"])
def test_a_wsl_host_with_no_display_gives_the_reason_too(choice: str) -> None:
    # No display, or a Linux Chrome policy that turns debugging off: the same fallback.
    for facts in (HostFacts(wsl=True, has_display=False), HostFacts(wsl=True, policy_off=True)):
        picked = choose_browser({"choice": choice}, "linux", facts=facts, kiro_chromium=_KIRO)
        assert (picked.kind, picked.headless) == ("kiro_chromium", True)
        assert "WSL" in (getattr(picked, "reason", None) or "")
    # A Linux Chrome is there, only the display is missing: nothing about Windows.
    facts = HostFacts(chrome=_CHROME, wsl=True, has_display=False)
    picked = choose_browser({"choice": choice}, "linux", facts=facts, kiro_chromium=_KIRO)
    assert picked.kind == "kiro_chromium" and picked.reason is None


def test_the_reason_never_changes_which_browser_is_chosen() -> None:
    # A Linux Chrome inside WSL is still used, with nothing to explain.
    picked = choose_browser(
        None, "linux", facts=HostFacts(chrome=_CHROME, wsl=True), kiro_chromium=_KIRO
    )
    assert (picked.kind, picked.reason) == ("user_chrome", None)
    # A hand pick of Kiro's Chromium, or no WSL at all, carries no reason.
    for cfg, facts in (({"choice": "headless"}, HostFacts(wsl=True)), (None, HostFacts())):
        picked = choose_browser(cfg, "linux", facts=facts, kiro_chromium=_KIRO)
        assert picked.kind == "kiro_chromium" and picked.reason is None
        assert "reason" not in picked.as_dict()


def test_probe_host_reads_wsl_on_linux_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(discover, "_SYSTEM_ROOT", tmp_path / "root")
    monkeypatch.setattr(sandbox_probe, "is_wsl", lambda: True)
    env = {"PATH": str(tmp_path), "DISPLAY": ":0"}
    monkeypatch.setenv("PATH", str(tmp_path))
    assert discover.probe_host("linux", home=tmp_path, env=env).wsl is True
    assert discover.probe_host("darwin", home=tmp_path, env=env).wsl is False
    monkeypatch.setattr(sandbox_probe, "is_wsl", lambda: False)
    assert discover.probe_host("linux", home=tmp_path, env=env).wsl is False


def _wsl_host_with_no_linux_browser(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A WSLg session: a display, no Linux Chrome or Edge on PATH or under the root."""
    monkeypatch.setattr(discover, "_SYSTEM_ROOT", tmp_path / "root")
    monkeypatch.setattr(sandbox_probe, "is_wsl", lambda: True)
    # The supervisor probes the running host; read it as Linux on every CI runner.
    monkeypatch.setattr(discover, "platform_key", lambda system=None: "linux")
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("DISPLAY", ":0")


@pytest.mark.parametrize("choice", ["auto", "user_chrome"])
def test_a_probed_wsl_host_says_the_windows_browsers_are_not_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, choice: str
) -> None:
    _wsl_host_with_no_linux_browser(tmp_path, monkeypatch)
    facts = discover.probe_host("linux", home=tmp_path)
    picked = choose_browser({"choice": choice}, "linux", facts=facts, kiro_chromium=_KIRO)
    assert (picked.kind, picked.headless) == ("kiro_chromium", True)
    assert "WSL" in (getattr(picked, "reason", None) or "")


def test_status_carries_the_wsl_reason(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _wsl_host_with_no_linux_browser(tmp_path, monkeypatch)
    sup = HarnessSupervisor(tmp_path, config_reader=lambda: {"choice": "auto"})
    browser = sup.status()["browser"]
    assert browser["kind"] == "kiro_chromium"
    assert "Windows Chrome and Edge are not used" in browser.get("reason", "")
