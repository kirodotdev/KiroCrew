"""A Run Command whose parameters would not fit a Windows command line reads them from a file.

Windows refuses a command line over 32,767 characters, and a pod verb's script carries
the compressed host job. ``ssm.run_command`` (through ``_send_command``) passes a short command inline as before and
on Windows a long one as ``--parameters file://<path>``: a file only this user can read, shown to the
sandboxed CLI and deleted once the call returns.
"""

from __future__ import annotations

import json
import os
import stat
import sys
from typing import Any

from kiro_crew.cloud import aws, ssm


def _record(monkeypatch) -> list:
    seen: list = []

    def _checked_json(args: list, profile: str = "", region: str = "", **kwargs: Any) -> Any:
        if args[1] == "send-command":
            value = args[args.index("--parameters") + 1]
            entry: dict = {"value": value, "visible": kwargs.get("visible_dirs", ())}
            if value.startswith("file://"):
                path = value[len("file://") :]
                entry["mode"] = stat.S_IMODE(os.stat(path).st_mode)
                with open(path, encoding="utf-8") as handle:
                    entry["body"] = json.load(handle)
                entry["path"] = path
            seen.append(entry)
        return {"Command": {"CommandId": "cmd-1"}}

    monkeypatch.setattr(aws, "checked_json", _checked_json)
    return seen


def test_a_short_command_keeps_its_parameters_inline(monkeypatch) -> None:
    monkeypatch.setattr(ssm, "SHORT_COMMAND_LINE", True)
    seen = _record(monkeypatch)
    ssm._send_command("i-0123456789abcdef0", "echo hi", "", "")
    assert seen[0]["value"].startswith("commands=") and not seen[0]["visible"]


def test_a_long_command_stays_inline_where_the_command_line_takes_it(monkeypatch) -> None:
    monkeypatch.setattr(ssm, "SHORT_COMMAND_LINE", False)
    seen = _record(monkeypatch)
    ssm._send_command("i-0123456789abcdef0", "echo " + "x" * 40000, "", "")
    assert seen[0]["value"].startswith("commands=")


def test_a_long_command_on_windows_reads_its_parameters_from_a_private_file(monkeypatch) -> None:
    monkeypatch.setattr(ssm, "SHORT_COMMAND_LINE", True)
    seen = _record(monkeypatch)
    script = "echo " + "x" * 40000
    ssm._send_command("i-0123456789abcdef0", script, "", "")
    (sent,) = seen
    assert sent["value"].startswith("file://") and len(sent["value"]) < 1000
    assert script in sent["body"]["commands"][0]
    assert os.path.dirname(sent["path"]) in sent["visible"]
    if sys.platform != "win32":
        assert sent["mode"] == 0o600
    assert not os.path.exists(sent["path"]), "the file is deleted once the call returns"
