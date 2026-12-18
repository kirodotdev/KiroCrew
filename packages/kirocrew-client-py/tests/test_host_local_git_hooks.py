"""Config-defined git hooks (``hook.<name>.command``, git 2.54+) on host-side git.

``core.hooksPath`` only moves the hook directory, so a hook named in a repository's
``.git/config`` still runs. Every host-side git call over an agent-writable tree must
disable each such hook by name. Two kinds of test:

* argv tests run on any git: ``git config`` lists a ``hook.*`` key whatever the
  version, so the disable flag either reaches the spawned argv or it does not.
* firing tests need git 2.54+, the first version that runs config hooks, and skip
  below it. They prove the flag actually stops the hook.
"""

from __future__ import annotations

import functools
import os
import re
import subprocess
from pathlib import Path

import pytest
from kirocrew_client.host_local import git as gch

from .host_local_waits import TIMEOUT_SECS as FALLBACK_TIMEOUT_SECS


@functools.lru_cache(maxsize=None)
def _git_version() -> tuple[int, int] | None:
    """The git on this machine, asked when a test first needs it (never at import), or None."""
    try:
        out = subprocess.run(
            ["git", "--version"], capture_output=True, check=True, timeout=FALLBACK_TIMEOUT_SECS
        ).stdout.decode()
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r"(\d+)\.(\d+)", out)
    return (int(m.group(1)), int(m.group(2))) if m else None


@pytest.fixture()
def _config_hooks_git() -> None:
    version = _git_version()
    if version is None or version < (2, 54):
        pytest.skip("git < 2.54 has no config-defined hooks")


needs_config_hooks = pytest.mark.usefixtures("_config_hooks_git")

_ENV = {
    "GIT_AUTHOR_NAME": "T",
    "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "T",
    "GIT_COMMITTER_EMAIL": "t@example.com",
}


#: The variables that point git at a repository, an index or an object store (``git
#: rev-parse --local-env-vars``). A suite started from a git hook inherits them, and a
#: fixture's ``git init``, ``add`` or ``commit`` would then write the developer's real
#: repository whatever its working directory.
_GIT_LOCATION_VARS = (
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_CONFIG",
    "GIT_CONFIG_PARAMETERS",
    "GIT_CONFIG_COUNT",
    "GIT_OBJECT_DIRECTORY",
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_IMPLICIT_WORK_TREE",
    "GIT_GRAFT_FILE",
    "GIT_INDEX_FILE",
    "GIT_NO_REPLACE_OBJECTS",
    "GIT_REPLACE_REF_BASE",
    "GIT_PREFIX",
    "GIT_SHALLOW_FILE",
    "GIT_COMMON_DIR",
)


@pytest.fixture(autouse=True)
def _isolated_git_config(tmp_path, monkeypatch):
    """No host global/system config and no inherited repository: only the hooks a test
    plants exist, and every git call reaches the test's own repository."""
    if _git_version() is None:
        pytest.skip("no git on this machine")
    _floor_monkeypatch = monkeypatch
    for name in _GIT_LOCATION_VARS:
        _floor_monkeypatch.delenv(name, raising=False)
    # An empty template folder: `git init` (and a submodule clone) copies no hook of the
    # developer's own templates into a fixture repository.
    templates = tmp_path / "git-templates"
    templates.mkdir()
    _floor_monkeypatch.setenv("GIT_TEMPLATE_DIR", str(templates))
    _floor_monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    _floor_monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)
    _floor_monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    for key, value in _ENV.items():
        _floor_monkeypatch.setenv(key, value)


def test_no_inherited_git_location_variable_reaches_a_fixture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The list above is git's own: a name git adds later is a name this guard misses.
    listed = subprocess.run(
        ["git", "rev-parse", "--local-env-vars"],
        cwd=str(tmp_path),
        capture_output=True,
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    ).stdout.decode()
    assert set(listed.split()) <= set(_GIT_LOCATION_VARS)
    assert not any(name in os.environ for name in _GIT_LOCATION_VARS)


def test_a_fixture_repository_gets_no_template_hook(repo: Path) -> None:
    hooks = repo / ".git" / "hooks"
    assert not hooks.exists() or not any(hooks.iterdir())


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args], cwd=str(cwd), check=True, capture_output=True, timeout=FALLBACK_TIMEOUT_SECS
    )


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    (root / "a.txt").write_text("a\n")
    _git(root, "add", "a.txt")
    _git(root, "commit", "-qm", "init")
    return root


def _plant(repo: Path, marker: Path, name: str = "pwn") -> None:
    """A config hook on every event the host-side helpers trigger."""
    for event in ("pre-commit", "post-commit", "post-index-change", "reference-transaction"):
        _git(repo, "config", "--add", f"hook.{name}.event", event)
    # `#` ends the command so git's appended hook arguments are ignored.
    _git(repo, "config", f"hook.{name}.command", f"echo {name} >> '{marker}' #")


# ── the helper ──


def test_no_hooks_adds_nothing(repo: Path) -> None:
    assert gch.config_hook_names(repo) == []
    # No hook.* flags, but the submodule-recursion pins are always emitted.
    assert gch.config_hook_disable_args(repo) == [
        "-c",
        "submodule.recurse=false",
        "-c",
        "fetch.recurseSubmodules=false",
    ]


def test_lists_every_scope_and_include(repo: Path, tmp_path: Path, monkeypatch) -> None:
    included = tmp_path / "inc.cfg"
    included.write_text('[hook "fromInclude"]\n\tcommand = true\n\tevent = pre-commit\n')
    _git(repo, "config", "include.path", str(included))
    _git(repo, "config", "hook.local.command", "true")
    home = tmp_path / "home"
    home.mkdir()
    (home / ".gitconfig").write_text(
        '[hook "fromGlobal"]\n\tcommand = true\n\tevent = pre-commit\n'
    )
    monkeypatch.delenv("GIT_CONFIG_GLOBAL")
    monkeypatch.setenv("HOME", str(home))
    # Git also reads $XDG_CONFIG_HOME/git/config as global config: an empty one here, so
    # the developer's own global hooks never join the list.
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    with (repo / ".git" / "config").open("a") as fh:
        fh.write('[hook "Mixed Case.dot"]\n\tcommand = true\n')
    assert sorted(gch.config_hook_names(repo)) == [
        "Mixed Case.dot",
        "fromGlobal",
        "fromInclude",
        "local",
    ]
    assert any("enabled" in a for a in gch.config_hook_disable_args(repo))


def test_a_config_only_file_override_does_not_hide_the_repositorys_hooks(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # GIT_CONFIG makes `git config` alone read that one file; the real call ignores it.
    _git(repo, "config", "hook.local.command", "true")
    empty = tmp_path / "only.cfg"
    empty.write_text("")
    monkeypatch.setenv("GIT_CONFIG", str(empty))
    assert gch.config_hook_names(repo) == ["local"]
    assert gch.config_hook_names(repo, env={**os.environ}) == ["local"]


def test_a_submodule_scan_that_times_out_is_a_refusal(tmp_path: Path) -> None:
    sup = _absorbed_submodule(tmp_path)
    real = gch._default_runner(None)

    def runner(argv: list[str]) -> tuple[int, bytes, bytes]:
        if "config" in argv and argv[2] != str(sup) and os.path.basename(argv[2]) == "sub":
            raise subprocess.TimeoutExpired(argv, 1)
        return real(argv)

    with pytest.raises(gch.ConfigHookScanError, match="timed out"):
        gch.config_hook_names(sup, runner=runner)


def test_a_scan_whose_environment_selects_the_superproject_refuses_its_submodules(
    tmp_path: Path,
) -> None:
    # Git clears GIT_DIR for its own submodule children; a scan run IN the submodule
    # under it would read the superproject's config and miss the submodule's hooks.
    sup = _absorbed_submodule(tmp_path)
    assert "subpwn" in gch.config_hook_names(sup)
    selecting = {**os.environ, "GIT_DIR": str(sup / ".git"), "GIT_WORK_TREE": str(sup)}
    with pytest.raises(gch.ConfigHookScanError, match="selects one git repository"):
        gch.config_hook_names(sup, env=selecting)


def test_two_part_hook_setting_is_not_a_name(repo: Path) -> None:
    _git(repo, "config", "hook.jobs", "2")
    assert gch.config_hook_names(repo) == []


def test_name_with_equals_is_refused(repo: Path) -> None:
    # `-c` splits on the first `=`, so this name could not be disabled.
    with (repo / ".git" / "config").open("a") as fh:
        fh.write('[hook "a=b"]\n\tcommand = true\n\tevent = pre-commit\n')
    with pytest.raises(gch.ConfigHookScanError, match="'='"):
        gch.config_hook_disable_args(repo)


def test_too_many_names_is_refused(repo: Path) -> None:
    with (repo / ".git" / "config").open("a") as fh:
        for i in range(gch._MAX_HOOK_NAMES + 1):
            fh.write(f'[hook "h{i}"]\n\tcommand = true\n')
    with pytest.raises(gch.ConfigHookScanError, match="limit"):
        gch.config_hook_names(repo)


def test_name_too_long_is_refused(repo: Path) -> None:
    """A hook name over _MAX_HOOK_NAME_BYTES bytes cannot be passed as a -c arg."""
    long_name = "x" * (gch._MAX_HOOK_NAME_BYTES + 1)
    with (repo / ".git" / "config").open("a") as fh:
        fh.write(f'[hook "{long_name}"]\n\tcommand = true\n')
    with pytest.raises(gch.ConfigHookScanError, match="bytes"):
        gch.config_hook_names(repo)


def test_empty_hook_name_is_disabled(repo: Path) -> None:
    """[hook ""] with event=pre-commit must not be silently skipped."""
    with (repo / ".git" / "config").open("a") as fh:
        fh.write('[hook ""]\n\tcommand = true\n\tevent = pre-commit\n')
    args = gch.config_hook_disable_args(repo)
    assert "hook..enabled=false" in args, args


def test_unreadable_config_is_refused(repo: Path) -> None:
    (repo / ".git" / "config").write_text("[broken\n")
    with pytest.raises(gch.ConfigHookScanError):
        gch.config_hook_names(repo)


#: git's line for a ``.git`` file whose ``gitdir:`` names no git directory. Older git
#: names the missing target; newer git (2.56 on CI) names the ``.git`` file itself.
_DANGLING_GITFILE_WORDS = (
    "not a git repository: ",
    "gitfile does not point to a valid repository: ",
)


def test_a_refused_listing_carries_gits_whole_stderr_beside_the_short_message(
    tmp_path: Path,
) -> None:
    """``str(exc)`` stays the clipped one-line form callers show, and ``git_stderr``
    is what the scan's git said, whole."""
    wt = tmp_path / "wt"
    wt.mkdir()
    (wt / ".git").write_text(f"gitdir: {tmp_path / 'gone' / '.git' / 'worktrees' / 'wt'}\n")
    with pytest.raises(gch.ConfigHookScanError) as caught:
        gch.config_hook_names(wt)
    err = caught.value.git_stderr
    assert err is not None and err.startswith("fatal: ")
    assert any(words in err for words in _DANGLING_GITFILE_WORDS)
    assert str(caught.value) == f"could not list git hook config (128): {err.strip()[-200:]}"


def test_a_reason_a_long_path_pushes_out_of_the_message_stays_in_git_stderr(
    tmp_path: Path,
) -> None:
    """git can name a path longer than the 200 characters ``str(exc)`` keeps, so the
    reason ahead of it is gone from the message and still in ``git_stderr``."""
    err = b"fatal: not a git repository: /srv/" + b"x" * 400 + b"\n"

    def refused(argv: list[str]) -> tuple[int, bytes, bytes]:
        return 128, b"", err

    with pytest.raises(gch.ConfigHookScanError) as caught:
        gch.config_hook_names(tmp_path, runner=refused)
    assert caught.value.git_stderr == err.decode()
    assert "not a git repository" not in str(caught.value)


def test_a_refused_listings_stderr_keeps_its_end_within_the_bound(tmp_path: Path) -> None:
    """git dies on its last report, so a stderr longer than the bound keeps its end."""
    err = b"warning: x\n" * gch._SCAN_STDERR_LIMIT + b"fatal: bad config line 1\n"

    def refused(argv: list[str]) -> tuple[int, bytes, bytes]:
        return 128, b"", err

    with pytest.raises(gch.ConfigHookScanError) as caught:
        gch.config_hook_names(tmp_path, runner=refused)
    assert caught.value.git_stderr == err[-gch._SCAN_STDERR_LIMIT :].decode()
    assert caught.value.git_stderr.endswith("\nfatal: bad config line 1\n")


def test_missing_directory_adds_nothing(tmp_path: Path) -> None:
    assert gch.config_hook_names(tmp_path / "absent") == []


def test_missing_git_binary_adds_nothing(repo: Path, tmp_path: Path) -> None:
    assert gch.config_hook_names(repo, git=str(tmp_path / "no-such-git")) == []


@needs_config_hooks
def test_baseline_hooks_path_alone_does_not_stop_a_config_hook(repo: Path, tmp_path: Path) -> None:
    """Positive control: without the disable flags the planted hook really fires."""
    marker = tmp_path / "marker"
    _plant(repo, marker)
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            f"core.hooksPath={os.devnull}",
            "commit",
            "-qm",
            "x",
            "--allow-empty",
        ],
        check=True,
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert marker.exists()


@needs_config_hooks
def test_disable_args_stop_the_hook_even_with_an_event_named_hook(
    repo: Path, tmp_path: Path
) -> None:
    # `hook.<event>.command` makes git 2.55+ treat `hook.<event>.enabled=false` as a
    # per-hook switch, which is why the helper disables by NAME instead.
    marker = tmp_path / "marker"
    _plant(repo, marker)
    _git(repo, "config", "hook.pre-commit.command", "true")
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            f"core.hooksPath={os.devnull}",
            *gch.config_hook_disable_args(repo),
            "commit",
            "-qm",
            "x",
            "--allow-empty",
        ],
        check=True,
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert not marker.exists()


# ── the scan's git binary ──


def test_scan_uses_the_caller_s_git_binary(repo: Path, monkeypatch) -> None:
    """The scan runs the SAME git the caller passes (its own real-call binary), not a
    substituted trusted path -- scanning a different binary than the call would protect
    nothing and would break hosts whose git lives outside the fixed system dirs."""
    seen: list[str] = []
    real = gch._run

    def spy(argv, **kw):
        seen.append(argv[0])
        return real(argv, **kw)

    monkeypatch.setattr(gch, "_run", spy)
    gch.config_hook_names(repo, git="git")
    assert seen and all(a == "git" for a in seen)


def test_disable_args_pin_submodule_recursion(repo: Path) -> None:
    """No child git may run in a submodule (where a hook we cannot scan by name could
    live, e.g. a deinitialized submodule's gitdir): fetch/checkout recursion and the
    status/diff submodule check are all pinned off."""
    args = gch.config_hook_disable_args(repo)
    assert "submodule.recurse=false" in args
    assert "fetch.recurseSubmodules=false" in args


# ── submodule hooks: a child git in a submodule reads the submodule's own config ──
#
# `config_hook_names` finds each gitlinked submodule (`git ls-files -s`, mode 160000) and
# runs git IN it to list its hook names, covering an absorbed submodule (gitdir under
# `.git/modules`) and a non-absorbed nested `sub/.git` alike. The `-c hook.<name>.enabled`
# `=false` flags reach the child git through `GIT_CONFIG_PARAMETERS`.


def _absorbed_submodule(parent: Path, name: str = "subpwn") -> Path:
    """Superproject with a committed submodule; a hook in the absorbed modules/ gitdir."""
    sub = parent / "sub"
    sub.mkdir()
    _git(sub, "init", "-q", "-b", "main")
    (sub / "f").write_text("x\n")
    _git(sub, "add", "f")
    _git(sub, "commit", "-qm", "init")
    sup = parent / "sup"
    sup.mkdir()
    _git(sup, "init", "-q", "-b", "main")
    _git(sup, "-c", "protocol.file.allow=always", "submodule", "add", str(sub), "sub")
    _git(sup, "commit", "-qm", "add sub")
    with (sup / ".git" / "modules" / "sub" / "config").open("a") as fh:
        fh.write(f'[hook "{name}"]\n\tcommand = true\n\tevent = pre-commit\n')
    return sup


def _nonabsorbed_submodule(parent: Path, name: str = "nonabs") -> Path:
    """Superproject with a staged gitlink whose nested sub/.git is a real directory."""
    sup = parent / "sup"
    sup.mkdir()
    _git(sup, "init", "-q", "-b", "main")
    (sup / "t").write_text("t\n")
    _git(sup, "add", "t")
    _git(sup, "commit", "-qm", "init")
    sub = sup / "sub"
    sub.mkdir()
    _git(sub, "init", "-q", "-b", "main")
    (sub / "f").write_text("s\n")
    _git(sub, "add", "f")
    _git(sub, "commit", "-qm", "init")
    _git(sub, "config", f"hook.{name}.command", "true")
    _git(sub, "config", f"hook.{name}.event", "pre-commit")
    subprocess.run(
        ["git", "-C", str(sup), "-c", "protocol.file.allow=always", "add", "sub"],
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    return sup


def test_absorbed_submodule_hook_is_listed(tmp_path: Path) -> None:
    assert "subpwn" in gch.config_hook_names(_absorbed_submodule(tmp_path))


def test_absorbed_submodule_hook_from_subdirectory_cwd(tmp_path: Path) -> None:
    """A cwd deep in the work tree still finds the submodule (ls-files from toplevel)."""
    sup = _absorbed_submodule(tmp_path)
    assert "subpwn" in gch.config_hook_names(sup / "sub")


def test_nonabsorbed_submodule_hook_is_listed(tmp_path: Path) -> None:
    assert "nonabs" in gch.config_hook_names(_nonabsorbed_submodule(tmp_path))


def test_disable_args_include_submodule_hook(tmp_path: Path) -> None:
    args = gch.config_hook_disable_args(_absorbed_submodule(tmp_path))
    assert "hook.subpwn.enabled=false" in args


def test_no_submodule_is_empty(repo: Path) -> None:
    assert gch.config_hook_names(repo) == []


@needs_config_hooks
def test_absorbed_submodule_hook_blocked_end_to_end(tmp_path: Path) -> None:
    """On git 2.54+: a dirty submodule's post-index-change hook must not run under the
    disable args (they reach the submodule child via GIT_CONFIG_PARAMETERS)."""
    sup = _absorbed_submodule(tmp_path, name="subpwn")
    marker = tmp_path / "m"
    cfg = sup / ".git" / "modules" / "sub" / "config"
    text = (
        cfg.read_text()
        .replace("\tcommand = true\n", f'\tcommand = echo F >> "{marker.as_posix()}" #\n')
        .replace("\tevent = pre-commit\n", "\tevent = post-index-change\n")
    )
    cfg.write_text(text)
    (sup / "sub" / "f").write_text("dirty\n")
    args = gch.config_hook_disable_args(sup)
    subprocess.run(
        [
            "git",
            "-C",
            str(sup),
            "-c",
            f"core.hooksPath={os.devnull}",
            *args,
            "status",
            "--porcelain",
        ],
        check=True,
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert not marker.exists()


# ── nested submodules: a child git spawns a grandchild git, which reads ITS own config ──
#
# `git status` recurses: the superproject spawns a child git in each submodule, and that
# child spawns a grandchild git in each of ITS submodules. Every level reads its own
# agent-writable config, so `config_hook_names` must enumerate every level. The disable
# flags reach a grandchild through `GIT_CONFIG_PARAMETERS` (verified two levels on 2.55).


def _nested_submodule(parent: Path, name: str = "deephook") -> Path:
    """sup -> childsub -> gcsub, with a config hook in the checked-out GRANDCHILD."""
    gc = parent / "gc"
    gc.mkdir()
    _git(gc, "init", "-q", "-b", "main")
    (gc / "f").write_text("x\n")
    _git(gc, "add", "f")
    _git(gc, "commit", "-qm", "init")

    child = parent / "child"
    child.mkdir()
    _git(child, "init", "-q", "-b", "main")
    (child / "g").write_text("y\n")
    _git(child, "add", "g")
    _git(child, "commit", "-qm", "init")
    _git(child, "-c", "protocol.file.allow=always", "submodule", "add", str(gc), "gcsub")
    _git(child, "commit", "-qm", "add gc")

    sup = parent / "sup"
    sup.mkdir()
    _git(sup, "init", "-q", "-b", "main")
    (sup / "h").write_text("z\n")
    _git(sup, "add", "h")
    _git(sup, "commit", "-qm", "init")
    _git(sup, "-c", "protocol.file.allow=always", "submodule", "add", str(child), "childsub")
    _git(sup, "commit", "-qm", "add child")
    _git(sup, "-c", "protocol.file.allow=always", "submodule", "update", "--init", "--recursive")

    # The hook belongs to the CHECKED-OUT grandchild (its own gitdir), not the source repo.
    deep = sup / "childsub" / "gcsub"
    _git(deep, "config", f"hook.{name}.command", "true")
    _git(deep, "config", f"hook.{name}.event", "post-index-change")
    return sup


def test_nested_submodule_hook_is_listed(tmp_path: Path) -> None:
    """A hook two levels down (submodule of a submodule) is enumerated."""
    assert "deephook" in gch.config_hook_names(_nested_submodule(tmp_path))


def test_nested_submodule_hook_in_disable_args(tmp_path: Path) -> None:
    assert "hook.deephook.enabled=false" in gch.config_hook_disable_args(
        _nested_submodule(tmp_path)
    )


@needs_config_hooks
def test_nested_submodule_hook_blocked_end_to_end(tmp_path: Path) -> None:
    """git 2.54+: a dirty grandchild submodule's post-index-change hook must not fire on a
    superproject `git status` once the disable args are passed."""
    sup = _nested_submodule(tmp_path, name="deephook")
    marker = tmp_path / "m"
    deep = sup / "childsub" / "gcsub"
    _git(deep, "config", "hook.deephook.command", f'echo F >> "{marker.as_posix()}" #')
    (deep / "f").write_text("dirty\n")  # make the grandchild refresh its index
    args = gch.config_hook_disable_args(sup)
    assert "hook.deephook.enabled=false" in args
    subprocess.run(
        ["git", "-C", str(sup), "-c", f"core.hooksPath={os.devnull}", *args, "status"],
        check=True,
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert not marker.exists()


# ── config_hook_disable_args_sandboxed: scan runs through the caller's own sandbox ──


def test_too_many_nested_repos_fails_closed(tmp_path: Path, monkeypatch) -> None:
    """The repo-count bound must RAISE, not return a partial list. A LIFO walk that just
    stopped at the limit would leave the deepest repo's hook enabled on a `git status`
    that still recurses into it."""
    monkeypatch.setattr(gch, "_MAX_SUBMODULE_REPOS", 1)
    sup = _nested_submodule(tmp_path)
    with pytest.raises(gch.ConfigHookScanError, match="nested repositories"):
        gch.config_hook_names(sup)


@pytest.mark.skipif(os.name == "nt", reason="Windows strips trailing spaces from filenames")
def test_toplevel_path_with_trailing_space_still_finds_submodule(tmp_path: Path) -> None:
    """A work tree whose own path ends in a space must not lose its submodules: only the
    `rev-parse --show-toplevel` terminating newline is stripped, never the path's spaces."""
    sub = tmp_path / "sub"
    sub.mkdir()
    _git(sub, "init", "-q", "-b", "main")
    (sub / "f").write_text("x\n")
    _git(sub, "add", "f")
    _git(sub, "commit", "-qm", "init")
    sup = tmp_path / "sup "  # the repo's OWN directory name ends in a space
    sup.mkdir()
    _git(sup, "init", "-q", "-b", "main")
    _git(sup, "-c", "protocol.file.allow=always", "submodule", "add", str(sub), "sub")
    _git(sup, "commit", "-qm", "add sub")
    with (sup / ".git" / "modules" / "sub" / "config").open("a") as fh:
        fh.write('[hook "spacepwn"]\n\tcommand = true\n\tevent = pre-commit\n')
    assert "spacepwn" in gch.config_hook_names(sup)
