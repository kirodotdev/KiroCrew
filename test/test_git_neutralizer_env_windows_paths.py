"""On Windows the update git env writes resolved program pins with forward slashes.

Git for Windows runs a ``core.sshCommand`` (or pager, editor, gpg program) value
that holds a backslash through ``sh -c``, and ``sh`` drops the backslashes, so a
``C:\\...\\ssh.exe`` pin reaches git as ``C:...ssh.exe``: "command not found".
"""

from __future__ import annotations

import ntpath

from kiro_crew.platform import update_governance


def test_windows_program_pins_carry_no_backslash(monkeypatch):
    openssh = "C:\\Windows\\System32\\OpenSSH"
    monkeypatch.setattr(update_governance.platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(
        update_governance.platform_compat,
        "trusted_system_bin",
        lambda name: ntpath.join(openssh, f"{name}.exe"),
    )
    env = update_governance.git_neutralizer_env()
    pinned = {
        env[f"GIT_CONFIG_KEY_{i}"].lower(): env[f"GIT_CONFIG_VALUE_{i}"]
        for i in range(int(env["GIT_CONFIG_COUNT"]))
    }
    assert pinned["core.sshcommand"] == "C:/Windows/System32/OpenSSH/ssh.exe"
    for key in update_governance._PROGRAM_VALUED_PINS:
        assert "\\" not in pinned[key], f"{key} pinned to {pinned[key]!r}"
