"""Kiro Crew's cutover: the checkout a launchd live program runs.

``gateway_cutover.service._launchd_live_worktree`` (patched through
``gateway_cutover_facade``) names no worktree for a missing launcher or one whose
exec line is not a venv binary. Nothing here writes outside ``tmp_path``.
"""

from __future__ import annotations

import sys

import gateway_cutover_facade as cutover_mod
import pytest

from kiro_crew.service import gateway_backends as gateway_service

# The launchd label derivation imports the pod launchd module for its label
# prefix; on a host where that optional module is unavailable the function
# falls back to the live label and the pod branch cannot be observed.
_LAUNCHD_ONLY = pytest.mark.skipif(
    sys.platform == "win32",
    reason="launchd live-program layout is POSIX-only",
)


# Kiro Crew's cutover: the checkout a launchd live program runs (gateway_cutover.service)
@_LAUNCHD_ONLY
def test_launchd_live_worktree_missing_launcher_is_none(monkeypatch, tmp_path):
    missing = tmp_path / "absent" / "live-gateway"
    monkeypatch.setattr(
        gateway_service.LaunchdBackend, "live_program", staticmethod(lambda: missing)
    )
    assert cutover_mod._launchd_live_worktree() is None


@_LAUNCHD_ONLY
@pytest.mark.parametrize(
    "script",
    [
        "#!/bin/sh\nexport FOO=1\n",  # no exec line at all
        "#!/bin/sh\nexec '/usr/local/bin/kirocrew' gateway\n",  # not a venv binary
    ],
)
def test_launchd_live_worktree_unusable_exec_is_none(monkeypatch, tmp_path, script):
    launcher = tmp_path / "live-gateway"
    launcher.write_text(script, encoding="utf-8", newline="\n")
    monkeypatch.setattr(
        gateway_service.LaunchdBackend, "live_program", staticmethod(lambda: launcher)
    )
    assert cutover_mod._launchd_live_worktree() is None
