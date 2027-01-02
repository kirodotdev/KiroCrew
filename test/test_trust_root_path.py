"""``session_pid_sig`` names the SEL key file that ``kiro_crew.sel`` names, loaded or not.

A bridging MCP stub never imports ``kiro_crew.sel``, so it takes a branch the test
process, which has the module loaded, reaches only when a test removes the module from
``sys.modules``. The suite also points the log's default directory at a shared tmp
dir, so the last test compares the two answers in a fresh interpreter, unpatched.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from kiro_crew import sel, session_pid_sig
from kiro_crew.config.paths import config_dir
from kiro_crew.subprocess_utf8 import UTF8_TEXT
from kiro_crew.testing.module_table import patched_sys_modules
from kiro_crew.testing.wait import default_timeout


def test_without_the_log_module_the_key_path_is_the_one_the_log_names(monkeypatch):
    """No log module, no live log: the default the log's own accessor answers with."""
    # The accessor's answer in a process with no log: no singleton, and the default
    # directory production resolves (the suite points it at a shared tmp dir).
    monkeypatch.setattr(sel.SecurityEventLog, "_instance", None)
    monkeypatch.setattr(sel, "_default_dir", config_dir)
    expected = sel.sel_hmac_key_path()
    # Restores the table entry and the package's ``sel`` binding together, even if
    # something imports the module again while it is out.
    with patched_sys_modules():
        del sys.modules["kiro_crew.sel"]
        assert session_pid_sig.sel_hmac_key_path() == expected
        assert session_pid_sig._sel_hmac_key_bytes() is None
        assert "kiro_crew.sel" not in sys.modules


def test_with_the_log_loaded_both_accessors_follow_the_live_log(sel_private_root):
    """A live log keeps its key under its own directory, and both follow it there."""
    assert session_pid_sig.sel_hmac_key_path() == sel.sel_hmac_key_path()
    assert session_pid_sig.sel_hmac_key_path().parent.parent == sel_private_root
    assert session_pid_sig._sel_hmac_key_bytes() == sel._sel_hmac_key_bytes()
    assert session_pid_sig._sel_hmac_key_bytes() is not None


def test_a_fresh_process_names_one_key_file_before_and_after_the_log_loads(tmp_path):
    """Nothing patched: the answer without the log is the log's own default.

    This holds the log's ``_default_dir`` to the base ``session_pid_sig`` uses
    without it, with ``KIROCREW_HOME`` set, so a change to either one that splits
    them there fails here instead of splitting the key file a gateway signs with
    from the one its stubs verify with.
    """
    code = (
        "import sys\n"
        "from kiro_crew import session_pid_sig\n"
        "without = session_pid_sig.sel_hmac_key_path()\n"
        "assert 'kiro_crew.sel' not in sys.modules\n"
        "from kiro_crew import sel\n"
        "assert sel.SecurityEventLog._instance is None\n"
        "assert sel.sel_hmac_key_path() == without, (sel.sel_hmac_key_path(), without)\n"
        "assert session_pid_sig.sel_hmac_key_path() == without\n"
        "print(without)\n"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    env["KIROCREW_HOME"] = str(tmp_path / "crew")
    result = subprocess.run(
        [sys.executable, "-B", "-c", code],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        timeout=default_timeout(),
        **UTF8_TEXT,
    )
    assert result.returncode == 0, result.stderr
    named = Path(result.stdout.strip().splitlines()[-1])
    assert named.parts[-2:] == ("trust", "sel_hmac.key")
