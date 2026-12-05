"""The base branch a run starts from on a repository whose default is not ``main``.

With "Repository default" chosen, the run checked out a hard-coded ``main``, which a
repository whose default is ``trunk`` does not have, so Start refused every run
(kirodotdev/KiroCrew#47526). These drive a real ``git`` over a local bare repository
whose ``HEAD`` is ``trunk``, through the same setup, branch-list and config routes the
page calls, and stop the run's driver build right after its checkout.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

from kiro_crew.apps.builtins.auto_improvement.backend import (
    clone_setup,
)
from kiro_crew.apps.builtins.auto_improvement.backend import commit as commit_mod
from kiro_crew.apps.builtins.auto_improvement.backend import (
    deps,
    routes,
    runner,
    store,
)
from kiro_crew.apps.builtins.auto_improvement.backend.clone_setup import CloneSpec
from kiro_crew.apps.builtins.auto_improvement.profiles import build_profile
from kiro_crew.testing.wait import default_timeout

from .test_ai_backend_routes_coverage import FakeSupervisor, _json_of, _request

URL = "https://github.com/o/r"


def _git(*args: str, cwd: Path) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
    ).stdout.strip()


def _remote_whose_default_is_trunk(tmp_path: Path) -> Path:
    bare = tmp_path / "remote.git"
    _git("init", "-q", "--bare", str(bare), cwd=tmp_path)
    seed = tmp_path / "seed"
    _git("clone", "-q", str(bare), str(seed), cwd=tmp_path)
    (seed / "f.txt").write_text("on-trunk\n", encoding="utf-8")
    _git("add", "f.txt", cwd=seed)
    _git("commit", "-qm", "trunk", cwd=seed)
    _git("push", "-q", "origin", "HEAD:refs/heads/trunk", cwd=seed)
    (seed / "ONLY_ON_FEATURE.md").write_text("x\n", encoding="utf-8")
    _git("add", "ONLY_ON_FEATURE.md", cwd=seed)
    _git("commit", "-qm", "feature", cwd=seed)
    _git("push", "-q", "origin", "HEAD:refs/heads/feature", cwd=seed)
    _git("--git-dir", str(bare), "symbolic-ref", "HEAD", "refs/heads/trunk", cwd=tmp_path)
    return bare


class _ProfileBuilt(Exception):
    """Raised by the stand-in profile builder: the checkout before it succeeded."""


def _start_up_to_the_profile(config: dict[str, Any]) -> None:
    def _build(_cfg: dict[str, Any]) -> Any:
        raise _ProfileBuilt

    with pytest.raises(_ProfileBuilt):
        runner.RunSupervisor()._build_driver_locked(config, _build, None, None)


@pytest.fixture(autouse=True)
def _idle_supervisor(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(runner, "get_supervisor", lambda: FakeSupervisor())
    _floor_monkeypatch.setattr(deps, "gate_pytest_problem", lambda: "")


async def _connect(tmp_path: Path) -> Path:
    """Connect the page to the trunk-default repository and return the clone."""
    bare = _remote_whose_default_is_trunk(tmp_path)
    spec = CloneSpec("o/r", bare.as_uri(), "o--r", "github", "github.com", "o/r")
    with mock.patch.object(clone_setup, "validate_target_url", return_value=(spec, "")):
        response = await routes._handle_setup_clone(_request("POST", body={"url": URL}))
    assert response.status == 200, _json_of(response)
    return Path(_json_of(response)["config"]["clone"])


@pytest.mark.asyncio
async def test_the_repository_default_is_the_branch_origin_head_names(
    tmp_path: Path, _public_dns: None
) -> None:
    """``build_profile`` re-validates the GitHub remote, so DNS is stubbed."""
    connected = await _connect(tmp_path)
    assert clone_setup.configured_base({"clone": str(connected)}) == "origin/trunk"
    assert clone_setup.configured_base({"clone": str(connected), "branch": "feature"}) == "feature"
    assert clone_setup.configured_base({}) == clone_setup.FALLBACK_BASE
    # The profile hands the same base to its isolation check and its PR recipe.
    profile = build_profile({"clone": str(connected), "target_url": URL})
    assert profile.isolation.base_ref == "origin/trunk"


@pytest.mark.asyncio
async def test_start_checks_out_the_default_base_and_every_listed_one(tmp_path: Path) -> None:
    connected = await _connect(tmp_path)
    listed = _json_of(await routes._handle_branches(_request()))["branches"]
    assert set(listed) >= {"origin/trunk", "origin/feature"}

    for choice in ["", *listed]:
        saved = await routes._handle_put_config(_request("PUT", body={"branch": choice}))
        assert saved.status == 200
        config = _json_of(await routes._handle_get_config(_request()))
        # The page shows the picker and Start only while config names the clone.
        assert config["clone"] == str(connected), f"picking {choice!r} dropped the clone"
        assert config["target_url"] == URL

        _start_up_to_the_profile(config)

        head = _git("rev-parse", "--abbrev-ref", "HEAD", cwd=connected)
        expected = "trunk" if choice in ("", "origin/trunk", "trunk") else "feature"
        assert head == expected, f"{choice!r} started on {head!r}"
    assert store.read_json(store.config_path(), {})["clone"] == str(connected)


@pytest.mark.asyncio
async def test_the_repository_default_is_never_a_direct_push_target(tmp_path: Path) -> None:
    """Committing straight to a branch needs a branch the operator named: a run starts
    and drafts from the default resolved from ``origin/HEAD``, but never pushes to it."""
    connected = await _connect(tmp_path)
    queue = store.pr_queue_dir()
    (queue / "abc123.diff").write_text("diff --git a/f.txt b/f.txt\n", encoding="utf-8")
    (queue / "abc123.pr.md").write_text("# fix\n", encoding="utf-8")
    before = _git("rev-parse", "HEAD", cwd=connected)

    out = commit_mod.commit_finding("abc123")

    assert out["ok"] is False
    assert "choose a base branch" in str(out["error"])
    assert _git("rev-parse", "HEAD", cwd=connected) == before
