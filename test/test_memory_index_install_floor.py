"""The suite floor keeps a test from installing usearch into the test interpreter."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from kiro_crew.dashboard import memory_index_install as mii
from kiro_crew.testing.wait import default_timeout

_REPO_ROOT = Path(__file__).resolve().parent.parent


def test_a_test_that_turns_the_index_on_starts_no_install(monkeypatch) -> None:
    # usearch reads as missing here, so the verdict does not depend on this host.
    monkeypatch.setattr(mii, "_installed", lambda: False)
    install = AsyncMock(return_value="")
    monkeypatch.setattr(mii, "_pip_install", install)
    index = SimpleNamespace(mode="on", backend=mii.BACKEND)

    asyncio.run(mii.ensure(SimpleNamespace(), SimpleNamespace(memory=SimpleNamespace(index=index))))

    install.assert_not_awaited()


def test_the_switch_is_set_before_any_fixture_runs(tmp_path: Path) -> None:
    # A module- or session-scoped fixture is set up before the per-test floor. ``-B``:
    # the child imports this checkout, so it must not write bytecode there.
    probe = (
        f"import sys; sys.path.insert(0, {str(_REPO_ROOT)!r})\n"
        "import conftest, os\n"
        f"print(os.environ.get({mii.SKIP_INSTALL_ENV!r}))\n"
    )
    out = subprocess.run(
        [sys.executable, "-B", "-c", probe],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(tmp_path),
        env={**os.environ, mii.SKIP_INSTALL_ENV: "0"},
        timeout=default_timeout(),
    )

    assert out.returncode == 0, out.stderr
    assert out.stdout.split() == ["1"]
