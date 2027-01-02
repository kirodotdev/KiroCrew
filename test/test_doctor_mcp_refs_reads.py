"""``kirocrew doctor``'s ``mcp tool refs`` rows read the agents directory once per pass.

The default spec's rows project the spec on every selectable backend. Each projection
resolves the spec's path by name (``agent_parts.spec_lookup``), which reads every spec in
the agents directory through ``build_reuse.reuse``. Outside a ``build_reuse.one_build()``
block nothing is kept, so each projection would read every other spec in the folder again.

The reads are counted at ``_read_spec_capped``, the scan's one reader, patched on
``kiro_crew.agent`` because the ``agent_parts`` owners run on that module's globals. An
``open`` audit hook would not do: on Windows the capped reader opens through
``CreateFileW``, which raises no ``open`` audit event.
"""

from __future__ import annotations

import collections
import contextlib
import io
import json
import os
from collections.abc import Callable

from kiro_crew import agent as agent_mod
from kiro_crew import agent_discovery
from kiro_crew.acp_backends import selectable_backend_values
from kiro_crew.config.paths import kiro_agents_dir
from kiro_crew.doctor_checks import mcp

_OTHER_SPECS = 12


def _write(name: str, tools: list[str]) -> None:
    directory = kiro_agents_dir()
    directory.mkdir(parents=True, exist_ok=True)
    spec = {"name": name, "mcpServers": {}, "tools": tools}
    (directory / f"{name}.json").write_text(json.dumps(spec), encoding="utf-8")


def _seed(others: int) -> None:
    _write(mcp._MAIN_AGENT_NAME, ["fs_read", "@kc-absent"])
    for i in range(others):
        _write(f"helper{i:02d}", ["fs_read"])


def _helper_reads(monkeypatch, row: Callable[[], None]) -> tuple[collections.Counter, str]:
    """How often *row* read each seeded helper spec, and what it printed."""
    reads: collections.Counter = collections.Counter()
    real_read = agent_mod._read_spec_capped

    def counted(path):
        name = os.path.basename(os.fspath(path))
        if name.startswith("helper"):
            reads[name] += 1
        return real_read(path)

    out = io.StringIO()
    with monkeypatch.context() as patch, contextlib.redirect_stdout(out):
        patch.setattr(agent_mod, "_read_spec_capped", counted)
        row()
    return reads, out.getvalue()


def test_the_default_spec_rows_read_each_other_spec_once(monkeypatch) -> None:
    assert len(selectable_backend_values()) > 1, "premise: the rows project on several backends"
    _seed(_OTHER_SPECS)
    reads, out = _helper_reads(monkeypatch, mcp._doctor_unresolved_mcp_refs)
    assert "mcp tool refs:" in out
    assert len(reads) == _OTHER_SPECS, f"premise: the projections scan the folder ({sorted(reads)})"
    worst = max(reads.values())
    assert worst == 1, (
        f"one pass of the default spec's rows read each other spec up to {worst} times "
        f"({sum(reads.values())} reads for {_OTHER_SPECS} specs); one read answers every backend"
    )


def test_the_shared_pass_prints_what_each_projection_prints_alone(monkeypatch) -> None:
    from kiro_crew.agent_sdk.drivers import acp

    _seed(_OTHER_SPECS)
    _, out = _helper_reads(monkeypatch, mcp._doctor_unresolved_mcp_refs)
    rows = [line for line in out.splitlines() if "mcp tool refs:" in line]
    assert rows and any("@kc-absent" in line for line in rows), out
    _, again = _helper_reads(monkeypatch, mcp._doctor_unresolved_mcp_refs)
    assert again == out
    monkeypatch.setattr(acp, "default_crew_servers_pass", contextlib.nullcontext)
    # The names of an unchanged folder are kept between two projections too.
    monkeypatch.setattr(agent_discovery, "AGENTS_DIR_MEMO_ENABLED", False)
    reads_alone, alone = _helper_reads(monkeypatch, mcp._doctor_unresolved_mcp_refs)
    assert max(reads_alone.values()) > 1, "premise: without the pass each projection reads again"
    assert alone == out
