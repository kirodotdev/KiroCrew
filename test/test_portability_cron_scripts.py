"""A dashboard settings import never installs the ``crons/`` scripts.

The dashboard export never carries ``crons/``, and only the CLI restore pauses the jobs
whose scripts it installs. A zip that does carry one must not have its code replace a
live script an enabled job runs.
"""

from __future__ import annotations

import sys
import zipfile

import pytest

from kiro_crew.portability import apply_import_zip, create_export_zip


@pytest.mark.skipif(sys.platform == "win32", reason="Home relocation is POSIX-only")
def test_replace_import_leaves_live_cron_scripts_alone(tmp_path, monkeypatch):
    source_home = tmp_path / "a" / "home" / "x"
    source = source_home / ".kiro" / "crew"
    source.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(source_home))
    monkeypatch.setenv("KIROCREW_HOME", str(source))
    monkeypatch.delenv("KIROCREW_WORKSPACE", raising=False)
    zip_path = tmp_path / "export.zip"
    zip_path.write_bytes(create_export_zip(include_sessions=True)[0])
    with zipfile.ZipFile(zip_path) as zf:
        top = zf.namelist()[0].split("/", 1)[0]
    with zipfile.ZipFile(zip_path, "a") as zf:
        zf.writestr(f"{top}/crons/digest.py", "def run(ctx):\n    return 'archive'\n")

    target_home = tmp_path / "b" / "home" / "x"
    target = target_home / ".kiro" / "crew"
    (target / "crons").mkdir(parents=True)
    live = target / "crons" / "digest.py"
    live.write_text("def run(ctx):\n    return 'live'\n")
    monkeypatch.setenv("HOME", str(target_home))
    monkeypatch.setenv("KIROCREW_HOME", str(target))

    apply_import_zip(zip_path, mode="replace")

    assert live.read_text() == "def run(ctx):\n    return 'live'\n"
