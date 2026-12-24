"""Five L7 seams whose off answer differs from a forced-on read only in what is loaded.

Each runs in a fresh interpreter, so ``sys.modules`` shows what the seam imported:
with the runtime fabric off it loads no fabric module and gives main's answer
(MAIN_BASE), with it on the fabric module is loaded.

- ``TranscriptReadProjection.note_tab_id`` and ``._rebuild_tab_id_index``: a key
  whose file joins as the only new one after the index was built. Off the index is
  dropped, as on main; on it joins in place.
- ``session._stateless_keys``: ``consolidation_gate`` stays unloaded off.
- ``LoopStallWatchdog._defer_exit_while_paging``: a paging deferral off loads no
  ``loop_watchdog_fabric``.
- ``heartbeat._open_loop_watchdog``: opening the watchdog off loads no
  ``loop_watchdog_fabric``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

import kiro_crew
from kiro_crew.testing.wait import default_timeout

_SRC = str(Path(kiro_crew.__file__).resolve().parents[1])

_TAB_INDEX = """
    from kiro_crew.history import ConversationLog
    log = ConversationLog(home / "hist")
    log.append("dashboard:chat-a-1", "user", "hi", tab_id="tab-a")
    assert log.read_messages_chained("dashboard:chat-a-1")
    log.append("dashboard:chat-n-1", "user", "new")
    assert log._tab_id_index is not None
    log._read_projection.note_tab_id("dashboard:chat-n-1", "tab-n")
    idx = log._tab_id_index
    answer = {
        "index": None if idx is None else {k: sorted(v) for k, v in idx.items()},
        "names": getattr(log, "_tab_index_names", None) is not None,
    }
    module = "kiro_crew.history_projection_reads_fabric"
"""

_STATELESS = """
    from unittest.mock import MagicMock
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.session import SessionManager
    mgr = SessionManager(KiroCrewConfig(), provider_factory=MagicMock())
    answer = sorted(mgr._allocation_deps().constants.stateless_keys & {"_consolidate", "_consolidate-2"})
    module = "kiro_crew.consolidation_gate"
"""

_PAGING = """
    sys.path.insert(0, test_dir)
    from test_loop_watchdog import _PagingFixture
    fx = _PagingFixture()
    try:
        fx.poll_at(10.0)
        fx.poll_at(15.0, add_faults=40)
        answer = {"re_armed": len(fx.arms), "said": len(fx.paging_lines())}
    finally:
        fx.wd.stop()
    module = "kiro_crew.dashboard.loop_watchdog_fabric"
"""

_HEARTBEAT = """
    import asyncio
    from kiro_crew.dashboard import server  # the owner function runs on its globals
    wd = asyncio.run(server._open_loop_watchdog({}))
    answer = type(wd).__name__
    os.close(wd._dump_file.fileno())
    module = "kiro_crew.dashboard.loop_watchdog_fabric"
"""

_SCRIPTS = {
    "tab_index": _TAB_INDEX,
    "stateless_keys": _STATELESS,
    "paging": _PAGING,
    "heartbeat": _HEARTBEAT,
}

# MAIN_BASE value: each script's ``answer`` on main, in a fresh interpreter
_MAIN_ANSWER = {
    "tab_index": {"index": None, "names": False},
    "stateless_keys": ["_consolidate"],
    "paging": {"re_armed": 1, "said": 1},
    "heartbeat": "LoopStallWatchdog",
}


def _fresh(tmp_path: Path, name: str, fabric: str) -> dict:
    code = (
        "import json, os, sys\n"
        "from pathlib import Path\n"
        f"home = Path({str(tmp_path)!r})\n"
        f"test_dir = {str(Path(__file__).parent)!r}\n"
        + textwrap.dedent(_SCRIPTS[name])
        + "print(json.dumps({'answer': answer, 'loaded': module in sys.modules}))\n"
    )
    env = {**os.environ, "KIROCREW_HOME": str(tmp_path), "KIROCREW_RUNTIME_FABRIC": fabric}
    # The child imports the same tree this test imported, never an installed copy.
    env["PYTHONPATH"] = os.pathsep.join([_SRC, env.get("PYTHONPATH", "")])
    done = subprocess.run(
        [sys.executable, "-c", code],
        env=env,
        capture_output=True,
        encoding="utf-8",
        timeout=default_timeout(),
        check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout.strip().splitlines()[-1])


@pytest.mark.parametrize("name", sorted(_SCRIPTS))
@pytest.mark.xdist_group(name="subprocess_spawn")
def test_off_the_seam_answers_main_and_loads_no_fabric(tmp_path, name) -> None:
    assert _fresh(tmp_path, name, "0") == {"answer": _MAIN_ANSWER[name], "loaded": False}


@pytest.mark.xdist_group(name="subprocess_spawn")
def test_on_a_lone_new_file_joins_the_built_index(tmp_path) -> None:
    got = _fresh(tmp_path, "tab_index", "1")
    assert got == {
        "answer": {
            "index": {"tab-a": ["dashboard:chat-a-1"], "tab-n": ["dashboard:chat-n-1"]},
            "names": True,
        },
        "loaded": True,
    }


@pytest.mark.parametrize("name", ["stateless_keys", "paging", "heartbeat"])
@pytest.mark.xdist_group(name="subprocess_spawn")
def test_on_the_seam_loads_its_fabric_module(tmp_path, name) -> None:
    assert _fresh(tmp_path, name, "1")["loaded"] is True
