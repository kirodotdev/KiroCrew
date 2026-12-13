"""Per-test isolation of process-global proxy environment state."""

from __future__ import annotations

import os

from conftest_guards import per_test_guard


@per_test_guard
def _reset_proxy_environment(_floor_monkeypatch):
    """Start every test without inherited proxy or CGI variables.

    ``urllib.request.getproxies_environment`` intentionally drops uppercase
    ``HTTP_PROXY`` under CGI. A host's ``REQUEST_METHOD`` must not make tests
    choose a different route, and host proxy variables must not override maps a
    test installs explicitly.
    """
    for name in list(os.environ):
        if name.lower().endswith("_proxy"):
            _floor_monkeypatch.delenv(name, raising=False)
    _floor_monkeypatch.delenv("REQUEST_METHOD", raising=False)
    yield
