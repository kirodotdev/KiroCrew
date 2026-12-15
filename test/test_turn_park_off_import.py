"""With the runtime fabric off, the native-child and turn modules never import ``turn_park``.

Main has no ``kiro_crew.acp.turn_park``. Its two importers in this lane,
``session_handle_native_children`` and ``session_handle_turn``, import it inside
the switch read, so a gateway started off does not load it through them. Asked in
a fresh interpreter, because any earlier test may already hold the module.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_PROBE = r"""
import builtins, json, sys

callers = set()
real = builtins.__import__

def spy(name, globals=None, locals=None, fromlist=(), level=0):
    importer = (globals or {}).get("__name__", "")
    if name == "kiro_crew.acp.turn_park" or (
        name == "kiro_crew.acp" and "turn_park" in (fromlist or ())
    ):
        callers.add(importer)
    return real(name, globals, locals, fromlist, level)

builtins.__import__ = spy
import kiro_crew.acp.client
import kiro_crew.acp.session_handle
import kiro_crew.subagent_manager.monitoring
builtins.__import__ = real
print(json.dumps({
    "callers": sorted(callers),
    "loaded": [m for m in _MINE if m in sys.modules],
}))
"""

#: This lane's files: they import ``turn_park`` only with the switch on.
_MINE = ("kiro_crew.acp.session_handle_native_children", "kiro_crew.acp.session_handle_turn")

#: Another lane's files that still import it at module top on this branch
#: (``acp/session_handle_dispatch.py:78``, ``acp/session_handle_updates.py:49``).
#: Not pinned here; their lane removes them.
_OTHER_LANE = {"kiro_crew.acp.session_handle_dispatch", "kiro_crew.acp.session_handle_updates"}


def test_off_this_lanes_modules_do_not_import_turn_park(tmp_path):
    env = {**os.environ, "KIROCREW_RUNTIME_FABRIC": "0", "KIROCREW_HOME": str(tmp_path / "home")}
    out = subprocess.run(
        [sys.executable, "-c", f"_MINE = {_MINE!r}\n{_PROBE}"],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=True,
    )
    got = json.loads(out.stdout.strip().splitlines()[-1])
    assert got["loaded"] == list(_MINE)  # both modules ran their top level
    callers = set(got["callers"])
    assert not callers & set(_MINE), sorted(callers)
    assert callers <= _OTHER_LANE, sorted(callers - _OTHER_LANE)
