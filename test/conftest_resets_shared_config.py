"""Per-test guard of the configuration object every caller shares.

Part of ``test/conftest.py``, which imports and re-binds the name; see the import block
there. Plain module, never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _shared_config_is_read_only(_floor_monkeypatch):
    """Fail a test in which product code changed a configuration it had loaded.

    With the runtime fabric on, ``KiroCrewConfig.load()`` answers every caller with one
    object (``config/shared_config_fabric.py``). The variable makes a write by product
    code raise where it happens, in a child process too; a caller may swallow that, so
    the places are asked for again at the end. What a test's own code loads is its own:
    it may change that, and product code it hands it to may too. The object the last test
    kept (``_kept``) is dropped first.
    """
    name = "kiro_crew.config.shared_config_fabric"
    shared = sys.modules.get(name)
    if shared is not None:
        shared.forget()
    _floor_monkeypatch.setenv("KIROCREW_STRICT_SHARED_CONFIG", "1")
    yield
    shared = sys.modules.get(name)
    refused = shared.take_refused() if shared is not None else []
    assert not refused, (
        "product code changed a loaded configuration, which every caller shares. Take a "
        f"private one with kiro_crew.config.load_memo.own_copy at: {', '.join(refused)}"
    )
