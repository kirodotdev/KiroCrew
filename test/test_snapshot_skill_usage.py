"""A snapshot carries ``skill-usage.json`` with the skills it describes.

Restored without it, every auto-skill looks unused since its creation, so the next
lifecycle pass archives the ones still in use.
"""

from __future__ import annotations

import json
import tarfile
import time
from pathlib import Path
from unittest.mock import Mock

import pytest
from test_skill_lifecycle import _mk, _run
from test_snapshot import _setup_fake_kirocrew, unpinnable_argv
from test_snapshot_dashboard_stores import _rewritten

from kiro_crew import snapshot as snap
from kiro_crew.skill_usage import SKILL_USAGE_FILENAME as LEDGER
from kiro_crew.skills import SkillsLoader

DAY = 86400
NOW = time.time()
USES = {"auto/in-use": (4, NOW - DAY)}


def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, uses=None) -> Path:
    home = tmp_path / name
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    _setup_fake_kirocrew(home)
    if uses is not None:
        (home / LEDGER).write_text(json.dumps({"version": 1, **_doc(uses)}), encoding="utf-8")
    return home


def _doc(uses: dict) -> dict:
    keys = {k: {"hits": h, "last_seen": t} for k, (h, t) in uses.items()}
    return {"keys": keys, "last_used": {k: t for k, (_, t) in uses.items()}}


def _bundle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, uses=None) -> Path:
    """A snapshot of a home holding one auto-skill made 150 days ago, and *uses*."""
    src = _home(tmp_path, monkeypatch, "source", uses)
    skills = SkillsLoader(skills_path=src / "skills", install_builtins=False)
    _mk(skills, "in-use", created_days_ago=150)
    out = tmp_path / "out"
    assert snap.snapshot_main([str(out), *unpinnable_argv()]) == 0
    return next(out.glob("kirocrew-snapshot-*.tar.gz"))


def _restore(bundle: Path, mode: str) -> int:
    argv = [str(bundle), "--mode", mode, "--force", "--components", "skills"]
    return snap.restore_main(argv + unpinnable_argv())


@pytest.mark.parametrize("mode", ["replace", "merge"])
def test_a_restore_onto_a_fresh_home_brings_the_uses_back(tmp_path, monkeypatch, mode):
    bundle = _bundle(tmp_path, monkeypatch, USES)
    with tarfile.open(bundle) as tf:
        assert LEDGER in {Path(m.name).name for m in tf.getmembers()}
    dst = _home(tmp_path, monkeypatch, "fresh")

    assert _restore(bundle, mode) == 0

    loader = SkillsLoader(skills_path=dst / "skills", install_builtins=False)
    assert loader._usage.last_use("auto/in-use") == USES["auto/in-use"][1]
    assert _run(loader)["archived"] == 0, "a skill used yesterday must not be archived"


def test_merge_keeps_each_skills_later_use_and_larger_count(tmp_path, monkeypatch):
    there = {"auto/in-use": (4, NOW - DAY), "x": (9, NOW - 9 * DAY), "theirs": (2, NOW)}
    bundle = _bundle(tmp_path, monkeypatch, there)
    here = {"auto/in-use": (6, NOW - 9 * DAY), "x": (7, NOW - 2 * DAY), "ours": (5, NOW)}
    dst = _home(tmp_path, monkeypatch, "lived-in", here)

    assert _restore(bundle, "merge") == 0

    want = {**there, **here, "auto/in-use": (6, NOW - DAY), "x": (9, NOW - 2 * DAY)}  # field-wise
    assert {"version": 1, **_doc(want)} == json.loads((dst / LEDGER).read_text(encoding="utf-8"))


@pytest.mark.parametrize("mode", ["replace", "merge"])
@pytest.mark.parametrize("live", [USES, None], ids=["live-ledger", "no-ledger"])
def test_a_bundle_without_a_ledger_leaves_the_live_state(tmp_path, monkeypatch, mode, live):
    bundle = _bundle(tmp_path, monkeypatch)  # as an older build's snapshot: no ledger in it
    dst = _home(tmp_path, monkeypatch, "target", live)
    before = (dst / LEDGER).read_bytes() if live else None

    assert _restore(bundle, mode) == 0

    assert ((dst / LEDGER).read_bytes() if live else None) == before
    assert (dst / LEDGER).exists() == bool(live)
    assert (dst / "skills" / "auto" / "in-use" / "SKILL.md").is_file()


def test_a_ledger_restore_that_fails_says_so_and_keeps_the_live_one(tmp_path, monkeypatch, capsys):
    good = _bundle(tmp_path, monkeypatch, USES)
    bundle = _rewritten(tmp_path, good, LEDGER, b"[not json")
    dst = _home(tmp_path, monkeypatch, "lived-in", USES)
    before = (dst / LEDGER).read_bytes()
    capsys.readouterr()

    assert _restore(bundle, "replace") != 0
    assert f"{LEDGER} in this snapshot could not be read" in capsys.readouterr().out
    assert _restore(bundle, "merge") == 0
    assert f"{LEDGER}: not merged; the bundle's copy holds no" in capsys.readouterr().out
    monkeypatch.setattr("kiro_crew.skill_usage.atomic_write", Mock(side_effect=OSError("full")))
    assert _restore(good, "merge") == 0  # a good bundle, onto a disk that takes no write
    out = capsys.readouterr().out
    assert f"{LEDGER}: not merged; could not lock, read or write" in out and "✅ skills" not in out
    assert (dst / LEDGER).read_bytes() == before
    fresh = _home(tmp_path, monkeypatch, "fresh")  # a home with none: the rest still merges
    assert _restore(bundle, "merge") == 0 and not (fresh / LEDGER).exists()
    assert f"{LEDGER}: not merged; the bundle's copy holds no" in capsys.readouterr().out
    (fresh / LEDGER).mkdir()  # a directory at its name: not merged into, and no tick
    assert _restore(good, "merge") == 0 and "file.\n  ⚠️  skills\n" in capsys.readouterr().out
