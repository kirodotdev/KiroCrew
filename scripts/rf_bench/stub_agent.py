#!/usr/bin/env python3
"""The bench's ACP agent: the packaged fake backend, with KAS-sized readiness frames.

``stub_agent.py <fake_acp_backend.py> <argv...>`` runs that fake unchanged except
for one thing: each time it reports a session's MCP servers ready, it also sends
``RF_BENCH_STATUS_REPEATS`` full ``_kiro/mcp/status`` snapshots (plus the large
``config_option_update`` the fake's own republish path sends) with
``RF_BENCH_CATALOG_TOOLS`` tools per server. A real engine reports each server's
whole catalog as it connects; the fake reports a one-tool catalog once, which hides
the gateway's ACP-reader JSON cost (about 9% of its CPU on the test host). Both
knobs at 0 give the plain fake. ``RF_BENCH_SLOW_CHUNKS`` sets how many chunks a
``[[SLOW]]`` turn streams (0 keeps the fake's own count).
"""

from __future__ import annotations

import importlib.util
import os
import sys


def main() -> None:
    path = sys.argv[1]
    spec = importlib.util.spec_from_file_location("fake_acp_backend", path)
    assert spec is not None and spec.loader is not None
    fake = importlib.util.module_from_spec(spec)
    sys.modules["fake_acp_backend"] = fake
    spec.loader.exec_module(fake)
    repeats = int(os.environ.get("RF_BENCH_STATUS_REPEATS", "0") or 0)
    tools = int(os.environ.get("RF_BENCH_CATALOG_TOOLS", "0") or 0)
    plain = fake._report_mcp_ready

    def ready(session_id: str, mode_id: str | None = None) -> None:
        plain(session_id, mode_id)
        if fake._KAS_RELAY and tools > 0:
            for _ in range(repeats):
                fake._republish(session_id, tools)

    fake._report_mcp_ready = ready
    slow = int(os.environ.get("RF_BENCH_SLOW_CHUNKS", "0") or 0)
    if slow > 0:  # a [[SLOW]] turn of slow x SLOW_CHUNK_DELAY_SECS
        fake.SLOW_CHUNKS = slow
    sys.argv = [path, *sys.argv[2:]]
    fake.main()


if __name__ == "__main__":
    main()
