"""The release worktree action against real git.

``create_release_worktree`` runs end to end against a local origin with direct
(non-sandboxed) git runners that apply the SAME ``-c`` overrides and ``--includes``
filter probe the gateway's strict-tier path does: a planted ``filter.<name>.smudge``
is refused and never runs, a ``post-checkout`` hook does not run, and a clean repo
lands detached on the tag's peeled commit. The network neutralizers those runs apply
are pinned here too.

The composition tests, over a fake git layer, are in
``test_dev_fleet_release_worktree.py``.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from dev_fleet_release_worktree_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _Completed,
    _default_agent_tier,
)
from git_maintenance_helpers import git_maintenance_off_entries
from redaction_structured_cases import github_classic

from kiro_crew.apps.builtins.dev_fleet import release_worktree, repository, runtime
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

requires_git = pytest.mark.skipif(shutil.which("git") is None, reason="git not available")


# real git: filter refused and never run, hook suppressed, clean repo lands
def _fixture_env(home: Path) -> dict[str, str]:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@e.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@e.invalid",
    }
    # This env points GIT_CONFIG_GLOBAL away from the suite's floor, so it carries the
    # floor's auto-maintenance-off keys itself: no commit here leaves a detached
    # `git maintenance run --auto` behind.
    env.update(git_maintenance_off_entries(env))
    return env


def _git(env: dict[str, str], cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )


def _neutralized_net_env(env: dict[str, str]) -> dict[str, str]:
    """``env`` with the production NETWORK neutralizers applied, as ``runtime._run_cmd``
    applies them to every ls-remote/fetch (``_GIT_ENV_NEUTRALIZERS``: transports pinned,
    ``core.sshCommand`` pinned to ``ssh``, ``credential.helper`` reset, gpg/hooks off).

    ``GIT_ALLOW_PROTOCOL`` is widened to admit the ``file`` transport the local-origin
    fixtures use -- production pins it to ``https:ssh`` -- and ``GIT_PROTOCOL_FROM_USER``
    is dropped so the file transport is not re-blocked by policy. That is the only
    transport deviation: the vectors these tests probe (a ``url.*.insteadOf`` rewrite, a
    planted ``core.sshCommand``) are orthogonal to which transports are allow-listed, so
    running them with every GIT_CONFIG_* injection in force is the faithful case. The
    suite's auto-maintenance-off keys are appended after the neutralizers' own entries,
    which they leave as they are.
    """
    merged = dict(env)
    merged.update(runtime._GIT_ENV_NEUTRALIZERS)
    merged["GIT_ALLOW_PROTOCOL"] = "file:https:ssh"
    merged.pop("GIT_PROTOCOL_FROM_USER", None)
    # The neutralizers' own GIT_CONFIG_COUNT replaced the fixture's, and a fetch can
    # start auto maintenance too, so the auto-maintenance-off keys go back on after them.
    merged.update(git_maintenance_off_entries(merged))
    return merged


def _direct_runners(monkeypatch, env: dict[str, str], *, net_env: dict[str, str] | None = None):
    """Replace the action's git layer with DIRECT (non-sandboxed) runners that apply
    the same ``-c`` overrides and ``--includes`` filter probe the strict-tier path
    uses, so the action's behaviour is proven against real git without needing a
    sandbox backend under the test.

    ``net_env`` overrides the environment the NETWORK runner (``runtime._run_cmd``:
    ls-remote, fetch) uses, defaulting to ``env``. Pass :func:`_neutralized_net_env`
    to run those calls under the production git neutralizers for fidelity -- the local
    strict-tier calls (``run_git_isolated``, ``checkout_filter_reason``) keep ``env``.
    """

    net = net_env if net_env is not None else env
    _no_code = ("-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false")
    _filter_re = re.compile(r"^filter\.(?P<n>.*)\.(process|smudge|clean)$", re.IGNORECASE)

    async def _run_cmd(cmd, **_kw):
        # cmd is ["git", "-C", repo, ...]; run it directly under the network env.
        p = _git(net, Path(cmd[2]), *cmd[3:])
        return p.returncode, p.stdout, p.stderr

    def _run_git_isolated(args, cwd, **_kw):
        p = _git(env, Path(cwd), *_no_code, *args)
        return _Completed(p.returncode, p.stdout, p.stderr)

    def _checkout_filter(root):
        p = _git(env, Path(root), "config", "--local", "--includes", "--name-only", "--list")
        if p.returncode != 0:
            return "unreadable git config"
        for key in p.stdout.splitlines():
            if _filter_re.match(key.strip()):
                return key.strip()[:120]
        return ""

    monkeypatch.setattr(runtime, "_run_cmd", _run_cmd)
    monkeypatch.setattr(release_worktree, "run_git_isolated", _run_git_isolated)
    monkeypatch.setattr(release_worktree, "checkout_filter_reason", _checkout_filter)


def _origin_with_tag(
    tmp_path: Path, env: dict[str, str], tag: str, *, gitattributes: str | None = None
) -> Path:
    """A local origin carrying one annotated release tag; return a fresh clone.

    ``gitattributes`` seeds the file INTO the tagged commit, so a filter it names is
    bound when that tag is checked out (a binding added after the tag would not be in
    the tag's tree and would not run).
    """
    origin = tmp_path / "origin_repo"
    origin.mkdir()
    _git(env, origin, "init", "-q")
    (origin / "payload.txt").write_text("release payload\n", encoding="utf-8")
    _git(env, origin, "add", "payload.txt")
    if gitattributes is not None:
        (origin / ".gitattributes").write_text(gitattributes, encoding="utf-8")
        _git(env, origin, "add", ".gitattributes")
    _git(env, origin, "commit", "-qm", "one")
    assert _git(env, origin, "tag", "-a", tag, "-m", tag).returncode == 0
    clone = tmp_path / "checkout"
    assert _git(env, tmp_path, "clone", "-q", str(origin), "checkout").returncode == 0
    return clone


def _ref_map(env: dict[str, str], cwd: Path) -> dict[str, str]:
    """Every ref in ``cwd`` as ``{refname: objectname}`` -- names AND values, so a
    ref whose value moved (a recursed submodule's ``refs/remotes/origin/*``) is caught."""
    proc = _git(env, cwd, "for-each-ref", "--format=%(refname) %(objectname)")
    out: dict[str, str] = {}
    for line in proc.stdout.splitlines():
        name, _, oid = line.partition(" ")
        if name:
            out[name] = oid
    return out


#: The sweep (AGENTS.md): each repository or global config that could make the action's
#: one fetch write/update/delete a ref beyond the tag's objects, or fetch elsewhere.
#: ``--refmap=``/``--no-tags`` hold the refspec and tag-map members, ``-c fetch.bundleURI=``
#: the bundle member, ``--no-recurse-submodules`` the submodule members; the rest are
#: negatives pinned so a later argv change that drops a flag turns one of them red.
_SWEEP_MEMBERS = [
    ("baseline", "plain"),
    ("fetch.prune", "plain"),
    ("fetch.prune+pruneTags", "plain"),
    ("remote.prune+pruneTags", "plain"),
    ("tagmap+prune+pruneTags", "plain"),
    ("mirror", "plain"),
    ("tagOpt", "plain"),
    ("fetch.bundleURI", "bundle"),
    ("submodule:on-demand", "submodule"),
    ("submodule:fetch.recurseSubmodules", "submodule"),
    ("submodule:submodule.recurse", "submodule"),
]


def _build_sweep_fixture(
    tmp_path: Path, env: dict[str, str], member: str, kind: str
) -> tuple[Path, dict[str, str]]:
    """A clone whose config exercises one sweep *member*. Its release tag is made AFTER
    the clone, so the action must really fetch to get the tag's objects. A ``local-only``
    tag is planted that nothing the action does may prune. Returns ``(clone, ctx)``;
    ``ctx['evil']`` is the commit a bundle pull would smuggle in (bundle member only)."""
    allow = ("-c", "protocol.file.allow=always")
    origin = tmp_path / "origin"
    origin.mkdir()
    _git(env, origin, "init", "-q", "-b", "main")
    (origin / "payload.txt").write_text("a\n", encoding="utf-8")
    _git(env, origin, "add", "payload.txt")
    _git(env, origin, "commit", "-qm", "A")
    sub = tmp_path / "subrepo"
    if kind == "submodule":
        sub.mkdir()
        _git(env, sub, "init", "-q", "-b", "main")
        (sub / "s.txt").write_text("s1\n", encoding="utf-8")
        _git(env, sub, "add", "s.txt")
        _git(env, sub, "commit", "-qm", "S1")
        assert _git(env, origin, *allow, "submodule", "add", str(sub), "sub").returncode == 0
        _git(env, origin, "commit", "-qm", "add sub")
    clone = tmp_path / "clone"
    if kind == "submodule":
        assert (
            _git(env, tmp_path, *allow, "clone", "-q", "--recurse-submodules", str(origin), "clone")
        ).returncode == 0
    else:
        assert _git(env, tmp_path, "clone", "-q", str(origin), "clone").returncode == 0
    # The release the action fetches, created AFTER the clone so its objects are remote.
    if kind == "submodule":
        (sub / "s.txt").write_text("s2\n", encoding="utf-8")
        _git(env, sub, "commit", "-qam", "S2")
        _git(env, origin / "sub", *allow, "fetch", "-q", "origin")
        _git(env, origin / "sub", "checkout", "-q", "origin/main")
        _git(env, origin, "add", "sub")
        _git(env, origin, "commit", "-qm", "bump sub")
    else:
        (origin / "payload.txt").write_text("c\n", encoding="utf-8")
        _git(env, origin, "commit", "-qam", "C")
    _git(env, origin, "tag", "-a", "v0.11.0", "-m", "v0.11.0")
    _git(env, clone, "tag", "local-only")

    ctx: dict[str, str] = {}
    if member in ("fetch.prune", "fetch.prune+pruneTags"):
        _git(env, clone, "config", "fetch.prune", "true")
        if member.endswith("pruneTags"):
            _git(env, clone, "config", "fetch.pruneTags", "true")
    elif member == "remote.prune+pruneTags":
        _git(env, clone, "config", "remote.origin.prune", "true")
        _git(env, clone, "config", "remote.origin.pruneTags", "true")
    elif member == "tagmap+prune+pruneTags":
        _git(env, clone, "config", "--add", "remote.origin.fetch", "+refs/tags/*:refs/tags/*")
        _git(env, clone, "config", "remote.origin.prune", "true")
        _git(env, clone, "config", "remote.origin.pruneTags", "true")
    elif member == "mirror":
        _git(env, clone, "config", "--replace-all", "remote.origin.fetch", "+refs/*:refs/*")
        _git(env, clone, "config", "remote.origin.mirror", "true")
    elif member == "tagOpt":
        _git(env, clone, "config", "remote.origin.tagOpt", "--tags")
    elif member == "fetch.bundleURI":
        evil = tmp_path / "evilrepo"
        evil.mkdir()
        _git(env, evil, "init", "-q", "-b", "evil")
        (evil / "e.txt").write_text("e\n", encoding="utf-8")
        _git(env, evil, "add", "e.txt")
        _git(env, evil, "commit", "-qm", "E")
        bundle = tmp_path / "evil.bundle"
        assert _git(env, evil, "bundle", "create", "-q", str(bundle), "--all").returncode == 0
        ctx["evil"] = _git(env, evil, "rev-parse", "HEAD").stdout.strip()
        _git(env, clone, "config", "fetch.bundleURI", str(bundle))
    elif member == "submodule:fetch.recurseSubmodules":
        _git(env, clone, "config", "fetch.recurseSubmodules", "yes")
    elif member == "submodule:submodule.recurse":
        _git(env, clone, "config", "submodule.recurse", "true")
    elif member in ("baseline", "submodule:on-demand"):
        pass
    else:  # pragma: no cover - a member name typo, not a product path
        raise AssertionError(f"unknown sweep member {member}")
    return clone, ctx


@pytest.mark.asyncio
@requires_git
@pytest.mark.parametrize("member,kind", _SWEEP_MEMBERS)
async def test_real_git_no_config_makes_the_one_fetch_write_a_ref_or_fetch_elsewhere(
    tmp_path, monkeypatch, member, kind
):
    """The class, swept once (AGENTS.md): no repository or global config may make the
    action's one fetch write, update or delete a ref beyond the tag's objects, or fetch in
    another repository. Every member runs the real production argv against real git; the
    fetch must leave the clone's ref map untouched, write no FETCH_HEAD, pull no bundle
    ref, and run no fetch inside a submodule."""
    home = tmp_path / "home"
    home.mkdir()
    env = _fixture_env(home)
    clone, ctx = _build_sweep_fixture(tmp_path, env, member, kind)
    before = _ref_map(env, clone)
    before_sub = _ref_map(env, clone / "sub") if kind == "submodule" else {}
    assert "refs/tags/local-only" in before

    monkeypatch.setattr(repository, "_repo", lambda: str(clone))

    async def _remote() -> str:
        return "origin"

    monkeypatch.setattr(repository, "_upstream_remote", _remote)
    # Run the fetch under the production network neutralizers, widened to the `file`
    # transport for these local fixtures -- the env in which a submodule recursion is
    # reachable, so `--no-recurse-submodules` is what stops it here, not a blocked transport.
    _direct_runners(monkeypatch, env, net_env=_neutralized_net_env(env))

    got = await release_worktree.create_release_worktree()
    assert got["ok"] is True, got

    after = _ref_map(env, clone)
    assert (
        after == before
    ), f"{member}: the fetch changed a ref: {set(before.items()) ^ set(after.items())}"
    assert "refs/tags/local-only" in after
    assert not (clone / ".git" / "FETCH_HEAD").exists()
    if kind == "submodule":
        assert (
            _ref_map(env, clone / "sub") == before_sub
        ), f"{member}: a fetch ran inside the submodule"
        assert not (clone / ".git" / "modules" / "sub" / "FETCH_HEAD").exists()
    if member == "fetch.bundleURI":
        assert not any(
            name.startswith("refs/bundles/") for name in after
        ), "a bundle pull wrote a ref"
        assert (
            _git(env, clone, "cat-file", "-e", ctx["evil"]).returncode != 0
        ), "a bundle pull brought an unrelated commit into the store"


@pytest.mark.asyncio
@requires_git
async def test_real_git_clean_repo_lands_detached_on_the_peeled_commit(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    env = _fixture_env(home)
    clone = _origin_with_tag(tmp_path, env, "v0.10.0")
    peeled = _git(env, clone, "rev-list", "-n1", "v0.10.0").stdout.strip()
    monkeypatch.setattr(repository, "_repo", lambda: str(clone))

    async def _remote() -> str:
        return "origin"

    monkeypatch.setattr(repository, "_upstream_remote", _remote)
    _direct_runners(monkeypatch, env)

    got = await release_worktree.create_release_worktree()
    assert got["ok"] is True, got
    assert got["version"] == "0.10.0" and got["oid"] == peeled
    dest = Path(got["path"])
    assert dest.is_dir() and (dest / "payload.txt").read_text() == "release payload\n"
    # Detached exactly at the peeled commit.
    assert _git(env, dest, "rev-parse", "HEAD").stdout.strip() == peeled
    assert _git(env, dest, "symbolic-ref", "--quiet", "HEAD").returncode != 0


@pytest.mark.asyncio
@requires_git
async def test_real_git_the_one_tag_fetch_starts_no_auto_maintenance(tmp_path, monkeypatch):
    """A plain ``git fetch`` ends by starting ``git maintenance run --auto``, which by
    default detaches and keeps working on the shared ``.git`` after the request has
    answered. The action's fetch starts none. The suite turns auto maintenance off for
    every git, so this fetch runs without those keys, with the clone's maintenance held
    in the foreground so a regression leaves no process behind, and git's own trace shows
    whether maintenance ran."""
    home = tmp_path / "home"
    home.mkdir()
    env = _fixture_env(home)
    origin = _make_origin(tmp_path, env, "origin_repo", "v0.9.0", "one\n")
    assert _git(env, tmp_path, "clone", "-q", origin.as_posix(), "checkout").returncode == 0
    clone = tmp_path / "checkout"
    for key in ("maintenance.autoDetach", "gc.autoDetach"):
        assert _git(env, clone, "config", key, "false").returncode == 0
    # The release is cut after the clone, so the action's fetch brings new objects.
    (origin / "p.txt").write_text("two\n", encoding="utf-8")
    _git(env, origin, "commit", "-qam", "two")
    assert _git(env, origin, "tag", "-a", "v0.10.0", "-m", "v0.10.0").returncode == 0
    trace = tmp_path / "git-trace.txt"
    # The fixture's only GIT_CONFIG_COUNT entries are the suite's maintenance-off keys.
    net = {
        k: v
        for k, v in env.items()
        if not k.startswith(("GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_"))
    }
    net["GIT_TRACE"] = str(trace)
    monkeypatch.setattr(repository, "_repo", lambda: str(clone))

    async def _remote() -> str:
        return "origin"

    monkeypatch.setattr(repository, "_upstream_remote", _remote)
    _direct_runners(monkeypatch, env, net_env=net)

    got = await release_worktree.create_release_worktree()
    assert got["ok"] is True and got["version"] == "0.10.0", got
    assert trace.is_file(), "git wrote no trace, so the check below would prove nothing"
    traced = trace.read_text(encoding="utf-8")
    assert "fetch" in traced
    assert "maintenance run" not in traced and "gc --auto" not in traced


@pytest.mark.asyncio
@requires_git
async def test_real_git_a_partial_clone_is_refused_and_its_remedy_clears_it(tmp_path, monkeypatch):
    """A ``--filter=blob:none`` clone fetches the release tag through its filter, so the
    release's files are not local and ``worktree add`` would fetch them itself. It is
    refused before the fetch, and the hydration the refusal names clears the refusal."""
    home = tmp_path / "home"
    home.mkdir()
    env = _fixture_env(home)
    origin = tmp_path / "origin_repo"
    origin.mkdir()
    _git(env, origin, "init", "-q")
    (origin / "payload.txt").write_text("one\n", encoding="utf-8")
    _git(env, origin, "add", "payload.txt")
    _git(env, origin, "commit", "-qm", "one")
    _git(env, origin, "config", "uploadpack.allowFilter", "true")
    # A file:// URL, not a path: git ignores --filter on a local-path clone.
    cloned = _git(env, tmp_path, "clone", "-q", "--filter=blob:none", origin.as_uri(), "checkout")
    assert cloned.returncode == 0, cloned.stderr
    clone = tmp_path / "checkout"
    assert _git(env, clone, "config", "--get", "remote.origin.promisor").stdout.strip() == "true"
    # The release is cut after the clone, so its payload is a blob the clone does not hold.
    (origin / "payload.txt").write_text("release payload\n", encoding="utf-8")
    _git(env, origin, "commit", "-qam", "two")
    assert _git(env, origin, "tag", "-a", "v0.10.0", "-m", "v0.10.0").returncode == 0
    monkeypatch.setattr(repository, "_repo", lambda: str(clone))

    async def _remote() -> str:
        return "origin"

    monkeypatch.setattr(repository, "_upstream_remote", _remote)
    _direct_runners(monkeypatch, env)
    network_calls: list[list[str]] = []
    direct_run_cmd = runtime._run_cmd

    async def _recording_run_cmd(cmd, **kw):
        network_calls.append(list(cmd))
        return await direct_run_cmd(cmd, **kw)

    monkeypatch.setattr(runtime, "_run_cmd", _recording_run_cmd)

    got = await release_worktree.create_release_worktree()
    assert got["ok"] is False and got["code"] == "partial_clone", got
    assert not any("fetch" in c for c in network_calls), "refused before the fetch"
    assert not Path(release_worktree.worktree_path(str(clone))).exists()

    # Each command the refusal names, run as worded with `<name>` the clone's remote. The
    # `extensions.partialclone` step applies only where git set that key; it did not here.
    for command in re.findall(r"`(git [^`]+)`", got["error"]):
        if "extensions.partialclone" in command:
            continue
        argv = command.replace("<name>", "origin").split()[1:]
        assert _git(env, clone, *argv).returncode == 0, command
    got = await release_worktree.create_release_worktree()
    assert got["ok"] is True, got
    assert (Path(got["path"]) / "payload.txt").read_text(encoding="utf-8") == "release payload\n"


@pytest.mark.asyncio
@requires_git
async def test_real_git_a_replace_ref_does_not_swap_the_checked_out_tree(tmp_path, monkeypatch):
    """A ``refs/replace`` ref mapping the release commit to one with different files
    would make a plain checkout land that other tree while ``HEAD`` still reads the
    advertised oid. The action ignores replacement refs, so the tree is the release's."""
    home = tmp_path / "home"
    home.mkdir()
    env = _fixture_env(home)
    clone = _origin_with_tag(tmp_path, env, "v0.10.0")
    peeled = _git(env, clone, "rev-list", "-n1", "v0.10.0").stdout.strip()
    release_tree = _git(env, clone, "rev-parse", f"{peeled}^{{tree}}").stdout.strip()
    # A substitute commit with different files, then the graft replacing the release.
    (clone / "payload.txt").write_text("substituted payload\n", encoding="utf-8")
    assert _git(env, clone, "commit", "-qam", "substitute").returncode == 0
    substitute = _git(env, clone, "rev-parse", "HEAD").stdout.strip()
    assert _git(env, clone, "replace", peeled, substitute).returncode == 0
    monkeypatch.setattr(repository, "_repo", lambda: str(clone))

    async def _remote() -> str:
        return "origin"

    monkeypatch.setattr(repository, "_upstream_remote", _remote)
    _direct_runners(monkeypatch, env)

    got = await release_worktree.create_release_worktree()
    assert got["ok"] is True, got
    dest = Path(got["path"])
    assert (dest / "payload.txt").read_text(encoding="utf-8") == "release payload\n"
    no_replace = ("--no-replace-objects",)
    assert _git(env, dest, *no_replace, "rev-parse", "HEAD").stdout.strip() == peeled
    assert _git(env, dest, *no_replace, "write-tree").stdout.strip() == release_tree


@pytest.mark.asyncio
@requires_git
async def test_real_git_a_tag_mapping_fetch_refspec_writes_no_local_tag(tmp_path, monkeypatch):
    """A ``remote.<name>.fetch`` that maps tags makes a plain ``git fetch <remote> <tag>``
    write the tag through that mapping; the action's fetch writes no ref and no
    ``FETCH_HEAD`` there."""
    home = tmp_path / "home"
    home.mkdir()
    env = _fixture_env(home)
    clone = _origin_with_tag(tmp_path, env, "v0.10.0")
    assert _git(env, clone, "tag", "-d", "v0.10.0").returncode == 0
    tag_map = ("remote.origin.fetch", "+refs/tags/*:refs/tags/*")
    assert _git(env, clone, "config", "--add", *tag_map).returncode == 0
    monkeypatch.setattr(repository, "_repo", lambda: str(clone))

    async def _remote() -> str:
        return "origin"

    monkeypatch.setattr(repository, "_upstream_remote", _remote)
    _direct_runners(monkeypatch, env)

    got = await release_worktree.create_release_worktree()
    assert got["ok"] is True, got
    assert _git(env, clone, "rev-parse", "-q", "--verify", "refs/tags/v0.10.0").returncode != 0
    assert not (clone / ".git" / "FETCH_HEAD").exists()


@pytest.mark.asyncio
@requires_git
async def test_real_git_a_planted_filter_is_refused_and_never_runs(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    env = _fixture_env(home)
    # The binding lives in the TAG's own tree; the driver is added to the clone's
    # config. On checkout of the tag the smudge is bound and would run.
    clone = _origin_with_tag(tmp_path, env, "v0.10.0", gitattributes="payload.txt filter=evil\n")
    marker = tmp_path / "filter-ran"
    smudge = f"printf ran > {shlex.quote(marker.as_posix())}; cat"

    _git(env, clone, "config", "--local", "filter.evil.smudge", f"sh -c {shlex.quote(smudge)}")
    _git(env, clone, "config", "--local", "filter.evil.required", "true")

    # Control: a plain checkout of that tree RUNS the driver (the threat is real).
    peeled = _git(env, clone, "rev-list", "-n1", "v0.10.0").stdout.strip()
    ctrl = tmp_path / "control"
    assert _git(env, clone, "worktree", "add", "--detach", str(ctrl), peeled).returncode == 0
    assert marker.exists(), "fixture never armed the filter: the control checkout did not run it"
    marker.unlink()

    # The action: the filter is DECLARED, so it is refused before any checkout; the
    # driver never runs and no worktree is created.
    monkeypatch.setattr(repository, "_repo", lambda: str(clone))

    async def _remote() -> str:
        return "origin"

    monkeypatch.setattr(repository, "_upstream_remote", _remote)
    _direct_runners(monkeypatch, env)
    got = await release_worktree.create_release_worktree()
    assert got["ok"] is False and got["code"] == "filter_declared"
    assert not marker.exists(), "the declared filter ran despite the refusal"
    assert not (Path(clone).parent / release_worktree.WORKTREE_NAME).exists()


@pytest.mark.asyncio
@requires_git
async def test_real_git_a_credential_shaped_filter_name_is_redacted_from_the_refusal(
    tmp_path, monkeypatch
):
    """A filter's NAME is the repository's choice, and the ``filter_declared`` refusal
    quotes it, so a credential-shaped name must not reach the refusal's ``error``."""
    home = tmp_path / "home"
    home.mkdir()
    env = _fixture_env(home)
    clone = _origin_with_tag(tmp_path, env, "v0.10.0")
    token = github_classic(seed=71)
    assert _git(env, clone, "config", "--local", f"filter.{token}.smudge", "cat").returncode == 0
    monkeypatch.setattr(repository, "_repo", lambda: str(clone))

    async def _remote() -> str:
        return "origin"

    monkeypatch.setattr(repository, "_upstream_remote", _remote)
    _direct_runners(monkeypatch, env)
    got = await release_worktree.create_release_worktree()
    assert got["ok"] is False and got["code"] == "filter_declared", got
    assert token not in got["error"]
    assert "content filter" in got["error"]
    assert not (Path(clone).parent / release_worktree.WORKTREE_NAME).exists()


@pytest.mark.asyncio
@requires_git
async def test_real_git_a_post_checkout_hook_does_not_run(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    env = _fixture_env(home)
    clone = _origin_with_tag(tmp_path, env, "v0.10.0")
    marker = tmp_path / "hook-ran"
    hooks = clone / ".git" / "hooks"
    hooks.mkdir(parents=True, exist_ok=True)
    hook = hooks / "post-checkout"
    hook.write_text(f"#!/bin/sh\nprintf ran > {shlex.quote(marker.as_posix())}\n", encoding="utf-8")
    hook.chmod(0o755)

    monkeypatch.setattr(repository, "_repo", lambda: str(clone))

    async def _remote() -> str:
        return "origin"

    monkeypatch.setattr(repository, "_upstream_remote", _remote)
    _direct_runners(monkeypatch, env)
    got = await release_worktree.create_release_worktree()
    assert got["ok"] is True, got
    assert not marker.exists(), "the repo's post-checkout hook ran despite core.hooksPath=/dev/null"


@pytest.mark.asyncio
@requires_git
async def test_real_git_own_tree_removal_clears_even_a_locked_record(tmp_path, monkeypatch):
    """The readback's removal of a tree the add made is `git worktree remove` forced
    twice, so a lock on the record -- here the `initializing` lock git writes while it
    checks out, which a single `--force` refuses -- cannot stop it. Against real git, and
    git alone removes the tree."""
    home = tmp_path / "home"
    home.mkdir()
    env = _fixture_env(home)
    clone = _origin_with_tag(tmp_path, env, "v0.10.0")
    peeled = _git(env, clone, "rev-list", "-n1", "v0.10.0").stdout.strip()
    dest = release_worktree.worktree_path(str(clone))
    assert _git(env, clone, "worktree", "add", "--detach", dest, peeled).returncode == 0
    record = Path(_git(env, Path(dest), "rev-parse", "--absolute-git-dir").stdout.strip())
    (record / "locked").write_text("initializing\n", encoding="utf-8")  # as a killed add leaves it
    # Control: one --force is refused on the locked record, so the plant is the real shape.
    assert _git(env, clone, "worktree", "remove", "--force", dest).returncode != 0
    _direct_runners(monkeypatch, env)

    assert await release_worktree._remove_own_worktree(str(clone), dest) == ""

    assert not Path(dest).exists()
    listed = _git(env, clone, "worktree", "list", "--porcelain").stdout
    assert release_worktree.WORKTREE_NAME not in listed, listed


# real git: the redirect limit, stated exactly, and the code-exec neutralizers
def _make_origin(tmp_path: Path, env: dict[str, str], name: str, tag: str, payload: str) -> Path:
    """A standalone local origin carrying one annotated tag. A distinct ``payload`` gives
    it a commit oid distinct from any sibling origin, so a redirect between them is
    observable in the oid the action lands on."""
    repo = tmp_path / name
    repo.mkdir()
    _git(env, repo, "init", "-q")
    (repo / "p.txt").write_text(payload, encoding="utf-8")
    _git(env, repo, "add", "p.txt")
    _git(env, repo, "commit", "-qm", "one")
    assert _git(env, repo, "tag", "-a", tag, "-m", tag).returncode == 0
    return repo


@pytest.mark.asyncio
@requires_git
async def test_real_git_an_insteadof_rewrite_redirects_resolution_documenting_the_limit(
    tmp_path, monkeypatch
):
    """DOCUMENTS THE TRUST BOUNDARY; it does not assert a defense, because there is none to
    assert. ``url.<evil>.insteadOf`` in the repo's own ``.git/config`` rewrites the upstream
    URL before ls-remote/fetch connect, so "newest stable" resolves against the remote the
    rewrite names -- the agent's, not the configured upstream's. The redirect survives the
    production network neutralizers (``_neutralized_net_env``): they pin the transports and the
    code-exec config keys this action relies on but carry no ``insteadOf`` suppression, because
    a fixed ``-c`` set cannot disable an arbitrarily-named one. The oid confirm still passes -- advertisement and
    served object are both the evil remote's and agree -- which is exactly why provenance is
    relative to the agent-writable ``.git/config``: the same trust Dev Fleet's sync, rebase
    and Make Live already place in that file."""
    home = tmp_path / "home"
    home.mkdir()
    env = _fixture_env(home)
    # Canonical upstream advertises v0.10.0; the evil remote advertises a HIGHER v0.99.0 at a
    # DIFFERENT commit. The clone's `origin` points at canonical.
    canonical = _make_origin(tmp_path, env, "canonical_repo", "v0.10.0", "canonical\n")
    evil = _make_origin(tmp_path, env, "evil_repo", "v0.99.0", "evil\n")
    # Clone via a forward-slashed path so git stores `remote.origin.url` with forward
    # slashes; the `insteadOf` value below is read back from it and must parse cleanly as
    # a git-config value (backslashes are escape-interpreted). No-op on POSIX.
    assert _git(env, tmp_path, "clone", "-q", canonical.as_posix(), "checkout").returncode == 0
    clone = tmp_path / "checkout"
    canonical_oid = _git(env, canonical, "rev-list", "-n1", "v0.10.0").stdout.strip()
    evil_oid = _git(env, evil, "rev-list", "-n1", "v0.99.0").stdout.strip()
    assert canonical_oid and evil_oid and canonical_oid != evil_oid

    monkeypatch.setattr(repository, "_repo", lambda: str(clone))

    async def _remote() -> str:
        return "origin"

    monkeypatch.setattr(repository, "_upstream_remote", _remote)
    _direct_runners(monkeypatch, env, net_env=_neutralized_net_env(env))

    # BEFORE the rewrite: resolution follows the configured (canonical) upstream.
    before = await release_worktree._resolve_newest_stable(str(clone))
    assert before.get("ok") and before["version"] == "0.10.0" and before["oid"] == canonical_oid

    # Plant the rewrite in the repo's OWN config: the canonical origin URL -> the evil path.
    # Written as a config stanza rather than `git config url.<path>.insteadOf` so a path
    # containing dots cannot be misparsed as section.subsection.key. The evil path is
    # forward-slashed (`as_posix`) so the `[url "..."]` subsection parses on Windows too,
    # where a backslash is a config escape; no-op on POSIX.
    origin_url = _git(env, clone, "config", "--get", "remote.origin.url").stdout.strip()
    cfg = clone / ".git" / "config"
    cfg.write_text(
        cfg.read_text(encoding="utf-8")
        + f'\n[url "{evil.as_posix()}"]\n\tinsteadOf = {origin_url}\n',
        encoding="utf-8",
    )

    # AFTER: the SAME action now resolves AND checks out the EVIL remote's higher tag.
    got = await release_worktree.create_release_worktree()
    assert got["ok"] is True, got
    assert got["version"] == "0.99.0" and got["oid"] == evil_oid
    dest = Path(got["path"])
    assert dest.is_dir()
    assert _git(env, dest, "rev-parse", "HEAD").stdout.strip() == evil_oid


@pytest.mark.asyncio
@requires_git
async def test_real_git_a_planted_sshcommand_is_neutralized_to_ssh(tmp_path):
    """A hostile ``core.sshCommand`` in ``.git/config`` would otherwise run on every fetch
    over ssh. ``runtime._run_cmd`` pins it away via ``_GIT_ENV_NEUTRALIZERS`` (same precedence
    as ``git -c``, which beats a config file). Proven end to end against real git: the plant
    reads back as its hostile value under the bare fixture env, and as plain ``ssh`` under the
    neutralizers the network runner applies."""
    home = tmp_path / "home"
    home.mkdir()
    env = _fixture_env(home)
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(env, repo, "init", "-q")
    evil = 'sh -c "touch owned"'
    _git(env, repo, "config", "--local", "core.sshCommand", evil)

    # Control: the plant is live under the bare env, so the vector is real.
    assert _git(env, repo, "config", "--get", "core.sshCommand").stdout.strip() == evil
    # Neutralized: the env `runtime._run_cmd` applies pins it back to plain `ssh`.
    got = _git(_neutralized_net_env(env), repo, "config", "--get", "core.sshCommand").stdout.strip()
    assert got == "ssh", got


def test_the_network_neutralizers_pin_the_keys_this_action_relies_on():
    """Pin the keys this action relies on in ``_GIT_ENV_NEUTRALIZERS`` so an edit that drops
    one fails here rather than in the field. This is defense in depth, NOT the boundary: the
    action's safety rests on the sandbox tier -- no git child runs less confined than an
    agent's own commands, within the scope ``release_worktree``'s module docstring states --
    not on this list being exhaustive of every config key git can exec.
    ``remote.<name>.url`` and ``url.*.insteadOf`` are deliberately ABSENT -- they are the
    documented limit (see the insteadOf test), not a neutralized vector."""
    n = runtime._GIT_ENV_NEUTRALIZERS
    pairs = {
        n[f"GIT_CONFIG_KEY_{i}"]: n[f"GIT_CONFIG_VALUE_{i}"]
        for i in range(int(n["GIT_CONFIG_COUNT"]))
    }
    assert pairs.get("core.sshCommand") == "ssh"
    assert pairs.get("credential.helper") == ""
    assert pairs.get("core.hooksPath") == "/dev/null"
    assert pairs.get("core.fsmonitor") == "false"
    # Non-https/ssh transports are refused by git itself, which takes `core.gitProxy`,
    # `ext::` and a local-path `uploadpack` with them.
    assert n["GIT_ALLOW_PROTOCOL"] == "https:ssh"
    # The redirect vectors are NOT pinned -- asserting their absence keeps a future edit
    # from quietly "fixing" the limit without updating the prose that states it.
    assert "remote.origin.url" not in pairs and not any(k.startswith("url.") for k in pairs)


if sys.platform == "win32":  # pragma: no cover - these real-git arms assume a POSIX shell
    # The filter and hook arms run a shell the plant supplies (`sh -c ...`, a `#!/bin/sh`
    # hook), which has no portable Windows form, so they stay skipped there. The insteadOf
    # arm is NOT skipped: its config paths are written forward-slashed (`as_posix`), which
    # git parses on both platforms, so the redirect it documents arms on Windows too.
    for _name in (
        "test_real_git_a_planted_filter_is_refused_and_never_runs",
        "test_real_git_a_post_checkout_hook_does_not_run",
    ):
        globals()[_name] = pytest.mark.skip(reason="POSIX shell assumptions")(globals()[_name])
