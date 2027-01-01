"""On a WSL host a loop over many files lists the Windows profiles again for each file.

``gate_walk.one_walk`` shares the answers about the other protected roots across such a
loop. A profile can be a link that is pointed elsewhere while the loop runs.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from test_wsl_windows_profile_floor import _wsl_profile
from wsl_windows_profile_helpers import _path_gate_defaults  # noqa: F401 - autouse

from kiro_crew import security
from kiro_crew.gate_walk import one_walk

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="WSL paths are POSIX")


def test_a_profile_link_repointed_during_a_read_loop_is_refused_at_its_new_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    profile = _wsl_profile(monkeypatch, tmp_path)
    old, new = tmp_path / "D" / "alice", tmp_path / "E" / "alice"
    old.mkdir(parents=True)
    new.mkdir(parents=True)
    link = profile.parent / "alice"
    os.symlink(old, link)
    with one_walk():
        assert security.is_sensitive_resolved_path(str(old / ".aws/credentials")) is True
        assert security.is_sensitive_resolved_path(str(new / ".aws/credentials")) is False
        link.unlink()
        os.symlink(new, link)
        assert security.is_sensitive_resolved_path(str(new / ".aws/credentials")) is True
