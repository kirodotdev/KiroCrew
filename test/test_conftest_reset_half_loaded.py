"""The per-test resets read no module a pool thread is still loading (``conftest_resets_dashboard``)."""

import importlib
import sys
import threading
import types

import conftest_resets_dashboard as resets

NAME = "half_loaded_probe"
GATE = "half_loaded_gate"
#: The load stops between its first and last line until ``GO`` is set.
SOURCE = f"""\
import {GATE} as gate
gate.STARTED.set()
if not gate.GO.wait(30):
    raise TimeoutError("nobody asked for the module")
TABLE = {{}}
"""


def _read_during_its_load(folder, monkeypatch):
    folder.mkdir()
    (folder / f"{NAME}.py").write_text(SOURCE, encoding="utf-8")
    monkeypatch.syspath_prepend(folder)
    gate = types.ModuleType(GATE)
    gate.STARTED, gate.GO = threading.Event(), threading.Event()
    monkeypatch.setitem(sys.modules, GATE, gate)

    def import_module(name):
        gate.GO.set()  # the reset asks for the module: the load may end
        return importlib.import_module(name)

    monkeypatch.setattr(resets, "import_module", import_module)
    loading = threading.Thread(target=importlib.import_module, args=(NAME,), daemon=True)
    loading.start()
    try:
        assert gate.STARTED.wait(30)
        assert not hasattr(sys.modules[NAME], "TABLE")
        assert resets._if_loaded(NAME).TABLE == {}
    finally:
        gate.GO.set()
        loading.join(30)
        sys.modules.pop(NAME, None)


def test_a_module_another_thread_is_loading_is_read_whole_each_time(tmp_path, monkeypatch):
    """Twice in one process: the second run starts from fresh events."""
    for run in ("first", "second"):
        with monkeypatch.context() as patch:
            _read_during_its_load(tmp_path / run, patch)


def test_a_module_nobody_loaded_stays_unloaded():
    assert resets._if_loaded("half_loaded_probe_never") is None


def test_a_test_that_still_patches_importlib_does_not_reach_the_resets(monkeypatch):
    monkeypatch.setattr(importlib, "import_module", lambda name: None)
    assert resets._if_loaded("conftest_resets_dashboard") is resets
