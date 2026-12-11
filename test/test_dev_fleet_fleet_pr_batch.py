"""A fleet rebuild looks up every expired branch's PR in one batched ``gh`` call.

``_pr_status_cached`` keeps a branch's answer for ``_PR_TTL`` seconds, and the
background refresher rebuilds the fleet every minute, so the lookups of all
branches expire together. Asked one branch at a time that is one ``gh`` request
per branch every TTL; ``_fetch_pr_rows`` answers the same question in one
``gh api graphql`` call per ``_PR_BATCH_HEADS`` heads, as the prune preview does.

Runs real git in ``tmp_path``; every ``gh`` call goes to a fake the test owns.
"""

from __future__ import annotations

import json

import pytest
from test_dev_fleet_git_facts_cache import _settle, _sh, repo, repo_templates, spawns  # noqa: F401

from kiro_crew.apps.builtins.dev_fleet import fleet_state, live, repository, runtime
from kiro_crew.testing.clock import ManualClock

BRANCHES = [f"b{i}" for i in range(12)]
HEAD = "a" * 40


def _row(number, state, head_oid=HEAD):
    return {
        "number": number,
        "state": state,
        "url": f"u{number}",
        "isDraft": False,
        "title": "t",
        "body": "",
        "headRefOid": head_oid,
        "baseRefName": "main",
    }


class FakeGitHub:
    """Answers both lookup shapes from one table of PRs, newest first."""

    def __init__(self):
        self.prs: dict[str, list[dict]] = {"b0": [_row(7, "OPEN")], "b1": [_row(8, "CLOSED")]}
        self.calls: list[list[str]] = []
        self.batched: list[set[str]] = []
        self.graphql_rc = 0

    def expected(self):
        return {b: (self.prs.get(b) or [{}])[0].get("number") for b in BRANCHES}

    async def run(self, cmd, **_kw):
        if cmd[0] != "gh":
            return None
        self.calls.append(cmd[:3])
        if cmd[:3] == ["gh", "api", "graphql"]:
            fields = dict(cmd[i + 1].split("=", 1) for i, a in enumerate(cmd) if a == "-f")
            heads = {k: v for k, v in fields.items() if k[0] == "h"}
            self.batched.append(set(heads.values()))
            if self.graphql_rc:
                return self.graphql_rc, "", "HTTP 502"
            nodes = {k: {"nodes": self.prs.get(v, [])} for k, v in heads.items()}
            return 0, json.dumps({"data": {"repository": nodes}}), ""
        rows = self.prs.get(cmd[cmd.index("--head") + 1], [])[: int(cmd[cmd.index("--limit") + 1])]
        return 0, json.dumps(rows), ""


@pytest.fixture
def github(spawns, repo, tmp_path, monkeypatch):  # noqa: F811
    for name in BRANCHES:
        d = tmp_path / f"wt-{name}"
        _sh(repo.main, "worktree", "add", "-q", "-b", name, str(d))
        _settle(d)
    fake = FakeGitHub()
    real = runtime._run_cmd  # the counting git runner from the ``spawns`` fixture

    async def run(cmd, **kw):
        out = await fake.run(cmd, **kw)
        return out if out is not None else await real(cmd, **kw)

    async def no_pointer(*, fresh=False):
        return live.PointerState(live=None, staged=None, staged_cancel_available=False)

    monkeypatch.setattr(runtime, "_run_cmd", run)
    monkeypatch.setattr(fleet_state, "_get_owner_repo", _const("o/r"))
    monkeypatch.setattr(repository, "_FALLBACK_REPOS", [])
    monkeypatch.setattr(live, "pointer_state", no_pointer)
    monkeypatch.setattr(runtime, "_POD_AVAILABLE", False)
    monkeypatch.setattr(runtime, "_POD_IMPORTED", False)
    monkeypatch.setattr(fleet_state, "_PR_CACHE", {})
    fake.clock = ManualClock()
    fake.clock.install(monkeypatch, fleet_state)
    fake.main_oid = _sh(repo.main, "rev-parse", "HEAD")
    return fake


def _const(value):
    async def f():
        return value

    return f


async def _heads():
    """The fleet's non-base branches; every one fits in a single batch."""
    heads = {w["branch"] for w in await repository._discover_worktrees()} - {"main"}
    assert len(heads) <= fleet_state._PR_BATCH_HEADS
    return heads


def _prs(data):
    return {
        w["branch"]: (w["pr"] or {}).get("number")
        for w in data["worktrees"]
        if w["branch"] in BRANCHES
    }


@pytest.mark.asyncio
async def test_expired_branches_are_looked_up_in_one_gh_call(github):
    heads = await _heads()
    data = await fleet_state._build_fleet()

    assert github.calls == [["gh", "api", "graphql"]]
    assert github.batched == [heads]
    assert _prs(data) == github.expected()


@pytest.mark.asyncio
async def test_a_rebuild_inside_the_ttl_asks_gh_nothing_and_after_it_one_call(github):
    await _heads()
    await fleet_state._build_fleet()
    github.calls.clear()

    await fleet_state._build_fleet()
    assert github.calls == []

    github.prs["b2"] = [_row(9, "OPEN")]
    github.clock.advance(fleet_state._PR_TTL + 1)
    data = await fleet_state._build_fleet()

    assert github.calls == [["gh", "api", "graphql"]]
    assert _prs(data) == github.expected()


@pytest.mark.asyncio
async def test_a_failed_batch_asks_each_branch_alone_with_the_same_answers(github):
    heads = await _heads()
    github.graphql_rc = 1
    data = await fleet_state._build_fleet()

    assert github.calls == [["gh", "api", "graphql"]] + [["gh", "pr", "list"]] * len(heads)
    assert _prs(data) == github.expected()


@pytest.mark.asyncio
async def test_a_merged_answer_for_the_same_head_is_not_asked_again(github):
    github.prs["b0"] = [_row(7, "MERGED", github.main_oid)]
    heads = await _heads()
    await fleet_state._build_fleet()
    github.clock.advance(fleet_state._PR_TTL + 1)
    data = await fleet_state._build_fleet()

    assert github.batched == [heads, heads - {"b0"}]
    assert _prs(data) == github.expected()


@pytest.mark.asyncio
async def test_one_expired_branch_keeps_its_own_lookup(github):
    await fleet_state._build_fleet()
    github.calls.clear()
    del fleet_state._PR_CACHE["b0"]
    data = await fleet_state._build_fleet()

    assert github.calls == [["gh", "pr", "list"]]
    assert _prs(data) == github.expected()
