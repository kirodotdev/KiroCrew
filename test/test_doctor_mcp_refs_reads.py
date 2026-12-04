"""``kirocrew doctor``'s ``mcp tool refs`` rows read the agents directory once per pass.

The default spec's rows project the spec on every selectable backend. Each projection
resolves the spec's path by name (``agent_parts.spec_lookup``), which reads every spec in
the agents directory through ``build_reuse.reuse``. Outside a ``build_reuse.one_build()``
block nothing is kept, so each projection would read every other spec in the folder again.
"""

from __future__ import annotations

import collections
import contextlib
import io
import json
import os
import sys
from collections.abc import Callable

from kiro_crew.acp_backends import selectable_backend_values
from kiro_crew.config.paths import kiro_agents_dir
from kiro_crew.doctor_checks import mcp

_OTHER_SPECS = 12

_counting: dict = {"roots": None, "opens": collections.Counter()}


def _audit(event: str, args: tuple) -> None:
    roots = _counting["roots"]
    if roots is None or event != "open" or not args:
        return
    target = args[0]
    if isinstance(target, (str, bytes, os.PathLike)):
        path = os.fsdecode(target)
        if path.startswith(roots):
            _counting["opens"][os.path.basename(path)] += 1


sys.addaudithook(_audit)


def _write(name: str, tools: list[str]) -> None:
    directory = kiro_agents_dir()
    directory.mkdir(parents=True, exist_ok=True)
    spec = {"name": name, "mcpServers": {}, "tools": tools}
    (directory / f"{name}.json").write_text(json.dumps(spec), encoding="utf-8")


def _seed(others: int) -> None:
    _write(mcp._MAIN_AGENT_NAME, ["fs_read", "@kc-absent"])
    for i in range(others):
        _write(f"helper{i:02d}", ["fs_read"])


def _run_counting(row: Callable[[], None]) -> tuple[collections.Counter, str]:
    directory = kiro_agents_dir()
    _counting["opens"] = collections.Counter()
    _counting["roots"] = (str(directory) + os.sep, os.path.realpath(directory) + os.sep)
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            row()
    finally:
        _counting["roots"] = None
    return _counting["opens"], out.getvalue()


def test_the_default_spec_rows_read_each_other_spec_once() -> None:
    assert len(selectable_backend_values()) > 1, "premise: the rows project on several backends"
    _seed(_OTHER_SPECS)
    opens, out = _run_counting(mcp._doctor_unresolved_mcp_refs)
    assert "mcp tool refs:" in out
    others = {name: n for name, n in opens.items() if name.startswith("helper")}
    assert (
        len(others) == _OTHER_SPECS
    ), f"premise: the projections scan the folder ({sorted(opens)})"
    worst = max(others.values())
    assert worst == 1, (
        f"one pass of the default spec's rows opened each other spec up to {worst} times "
        f"({sum(others.values())} opens for {_OTHER_SPECS} specs); one read answers every backend"
    )


def test_the_shared_pass_prints_what_each_projection_prints_alone(monkeypatch) -> None:
    from kiro_crew.agent_sdk.drivers import acp

    _seed(_OTHER_SPECS)
    _, out = _run_counting(mcp._doctor_unresolved_mcp_refs)
    rows = [line for line in out.splitlines() if "mcp tool refs:" in line]
    assert rows and any("@kc-absent" in line for line in rows), out
    _, again = _run_counting(mcp._doctor_unresolved_mcp_refs)
    assert again == out
    monkeypatch.setattr(acp, "default_crew_servers_pass", contextlib.nullcontext)
    opens_alone, alone = _run_counting(mcp._doctor_unresolved_mcp_refs)
    helpers_alone = [n for name, n in opens_alone.items() if name.startswith("helper")]
    assert max(helpers_alone) > 1, "premise: without the pass each projection reads again"
    assert alone == out
