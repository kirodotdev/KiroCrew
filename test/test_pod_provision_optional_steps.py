"""An optional provisioning step that runs too long is stopped, and provisioning goes on.

pip's own upgrade and the dev tools are optional: a package index slow enough to stall
one of them must not use up the whole provision's time (a host job's phase), so each is
bounded by ``OPTIONAL_STEP_SECS`` and its failure falls back as a refusal does.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

from kiro_crew.pod import provision as prov


def test_an_optional_step_past_its_bound_is_stopped(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(prov, "OPTIONAL_STEP_SECS", 0.5)  # flake-ok: the bound under test
    began = time.monotonic()
    with prov._optional_step():
        rc = prov._run([sys.executable, "-c", "import time; time.sleep(30)"], tmp_path)
    assert rc != 0 and time.monotonic() - began < 20  # flake-ok: far under the child's 30 s
    assert prov._step_limit.get() is None


def test_only_the_optional_pip_steps_are_bounded(tmp_path: Path, monkeypatch) -> None:
    """The upgrade and the dev install run bounded; the runtime install they fall back to
    (a required step) does not."""
    co = tmp_path / "wt"
    co.mkdir()
    monkeypatch.setattr(prov, "_find_python", lambda version="3.12": "/usr/bin/python3.12")
    monkeypatch.setattr(prov, "_find_uv", lambda: None)
    seen: list = []

    def _run(cmd: list, cwd: Path, env: dict | None = None) -> int:
        seen.append((cmd[1:], prov._step_limit.get()))
        if cmd[1:4] == ["-P", "-m", "venv"]:
            bin_ = prov.venv_bin(co)
            bin_.parent.mkdir(parents=True, exist_ok=True)
            bin_.write_text("#!/bin/sh\n")
            bin_.chmod(0o755)
        return 1 if "--group" in cmd else 0  # the dev install ran past its bound

    monkeypatch.setattr(prov, "_run", _run)
    assert prov.ensure_venv(co) is True
    bounded = {tuple(c[-2:]): limit for c, limit in seen}
    assert bounded[("--upgrade", "pip")] == prov.OPTIONAL_STEP_SECS
    assert bounded[("--group", "dev")] == prov.OPTIONAL_STEP_SECS
    assert bounded[("--editable", str(co))] is None
