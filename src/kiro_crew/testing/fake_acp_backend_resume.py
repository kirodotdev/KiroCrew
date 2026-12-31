#!/usr/bin/env python3
"""The fake ACP backend with session resume on (``KIROCREW_FAKE_ACP_RESUME``).

A launcher for a host that can pass only a fake engine root (a ``pod_up``
throwaway instance): write the root with this file as its backend
(``fake_kas_engine.fake_kas_engine_root(dir, backend=<this file>)``) and the backend advertises
``loadSession: true`` and answers ``session/load`` for sessions it kept on disk,
a replaced process's included. See :mod:`kiro_crew.testing.fake_acp_backend`.
"""

from __future__ import annotations

import os
import runpy


def main() -> None:
    # Stdlib only and run by path, like the backend itself: the interpreter on
    # PATH need not be able to import kiro_crew.
    os.environ.setdefault("KIROCREW_FAKE_ACP_RESUME", "1")
    runpy.run_path(
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_acp_backend.py"),
        run_name="__main__",
    )


if __name__ == "__main__":
    main()
