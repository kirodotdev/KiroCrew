"""The backend SDK's git names for a git the caller runs itself (seam level 98).

What is pinned: both names are exported at level 98 from ``git_unsandboxed``, the hook
listing taking ``cwd`` then the keywords ``env`` and ``git``, the nested-repo probe
``repo`` then the keyword ``git``, and neither a ``mode``, a runner, a spawner or a
``run``; each is its private owner, looked up at call time, given the caller's arguments
and the checked ``git`` and nothing else; no git either one starts goes through the
sandbox chokepoint and neither resolves the platform context; on one corpus of
repositories the probe answers exactly as the private probe does, and on one corpus the
listing returns or raises exactly as the private listing does; a ``git`` that is not the
absolute path of an executable file is refused before any git starts; and the module
keeps no state between calls.
"""

from __future__ import annotations

import inspect
import os
import shutil
import subprocess
import sys
import types
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from git_maintenance_helpers import git_maintenance_off_entries
from nested_repo_cases import (
    CASES,
    PLANTED,
    clean,
    expected_answer,
    git_in,
    global_file,
    make_repo,
    nested_local_filter,
)

from kiro_crew import git_config_hooks, platform_compat, sandbox
from kiro_crew.apps import backend_sdk as sdk
from kiro_crew.apps.backend_sdk import _platform, git_hooks
from kiro_crew.apps.backend_sdk import git_unsandboxed as sdk_git_unsandboxed
from kiro_crew.platform import bootstrap
from kiro_crew.platform import update_governance as ug
from kiro_crew.testing.synthetic_credentials import github_classic

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="no git on PATH")
#: The private probe's nested walk is pinned on POSIX, as
#: ``test_app_backend_sdk_nested_repo_driver.py`` pins it.
posix_walk = pytest.mark.skipif(
    platform_compat.IS_WINDOWS, reason="the nested walk is pinned on POSIX"
)

_NAMES = ("git_hook_disable_args_unsandboxed", "nested_repo_driver_reason_unsandboxed")
_PINS = git_config_hooks._SUBMODULE_RECURSION_PINS


def _never(*_args: Any, **_kwargs: Any) -> Any:
    raise AssertionError("reached a step the call had to refuse or leave alone")


@pytest.fixture(autouse=True)
def _no_host_git_config(tmp_path, _floor_monkeypatch):
    # Only the config a test plants is read. Set through the isolation floor's own
    # MonkeyPatch, so a test that points at its own global file still undoes cleanly.
    _floor_monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    _floor_monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    _floor_monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))


def _gitlink(parent: Path, rel: str) -> Path:
    """Commit an initialized repository at *parent*/*rel* into *parent* as a gitlink."""
    nested = parent / rel
    nested.mkdir(parents=True)
    git_in(nested, "init", "-q")
    (nested / "x.txt").write_text("x\n", encoding="utf-8")
    git_in(nested, "add", "-A")
    git_in(nested, "commit", "-qm", "n")
    git_in(parent, "add", rel)
    git_in(parent, "commit", "-qm", f"gitlink {rel}")
    return nested


def _append_config(gitdir: Path, text: str) -> None:
    with (gitdir / "config").open("a", encoding="utf-8") as fh:
        fh.write(text)


# ── the names and their level ───────────────────────────────────────────────


@pytest.mark.parametrize("name", _NAMES)
def test_both_names_are_exported_at_seam_level_ninety_eight(name: str) -> None:
    assert name in sdk.__all__ and name in dir(sdk)
    assert sdk._LAZY_EXPORTS[name] == "git_unsandboxed"
    assert sdk._EXPORT_LEVELS[name] == 98 <= sdk.SDK_LEVEL
    assert getattr(sdk, name) is getattr(sdk_git_unsandboxed, name)


def test_the_module_routes_exactly_its_own_names() -> None:
    routed = {name for name, module in sdk._LAZY_EXPORTS.items() if module == "git_unsandboxed"}
    assert routed == set(sdk_git_unsandboxed.__all__) == set(_NAMES)


def test_the_listing_takes_cwd_then_keyword_env_and_git() -> None:
    params = inspect.signature(sdk.git_hook_disable_args_unsandboxed).parameters
    assert list(params) == ["cwd", "env", "git"]
    keyword_only = [name for name, p in params.items() if p.kind is p.KEYWORD_ONLY]
    assert keyword_only == ["env", "git"]
    assert params["env"].default is None and params["git"].default is None


def test_the_probe_takes_repo_then_keyword_git() -> None:
    params = inspect.signature(sdk.nested_repo_driver_reason_unsandboxed).parameters
    assert list(params) == ["repo", "git"]
    assert params["git"].kind is params["git"].KEYWORD_ONLY and params["git"].default is None


@pytest.mark.parametrize("name", _NAMES)
@pytest.mark.parametrize("knob", ["mode", "runner", "spawn_argv", "run", "extra_visible_dirs"])
def test_no_parameter_picks_a_tier_or_where_git_runs(name: str, knob: str) -> None:
    assert knob not in inspect.signature(getattr(sdk, name)).parameters


# ── each name is its private owner, read at call time ───────────────────────


def test_the_listing_is_the_private_listing_read_at_call_time(monkeypatch, tmp_path) -> None:
    asked: list[tuple[Any, dict[str, Any]]] = []
    answer = ["-c", "hook.x.enabled=false"]

    def listing(cwd: Any, **kwargs: Any) -> list[str]:
        asked.append((cwd, kwargs))
        return answer

    monkeypatch.setattr(git_config_hooks, "config_hook_disable_args", listing)
    env = {"PROBE": "1"}
    assert sdk.git_hook_disable_args_unsandboxed(tmp_path, env=env) is answer
    ((cwd, kwargs),) = asked
    assert cwd is tmp_path and kwargs == {"git": "git", "env": env} and kwargs["env"] is env

    sdk.git_hook_disable_args_unsandboxed("relative", git=sys.executable)
    assert asked[-1] == ("relative", {"git": sys.executable, "env": None})

    monkeypatch.setattr(git_config_hooks, "config_hook_disable_args", lambda _cwd, **_k: ["later"])
    assert sdk.git_hook_disable_args_unsandboxed(tmp_path) == ["later"]


def test_the_probe_is_the_private_probe_read_at_call_time(monkeypatch, tmp_path) -> None:
    asked: list[tuple[Any, dict[str, Any]]] = []

    def probe(proj: Any, **kwargs: Any) -> str:
        asked.append((proj, kwargs))
        return "repository declares filter.x.clean"

    monkeypatch.setattr(ug, "nested_repo_exec_driver_reason", probe)
    answer = sdk.nested_repo_driver_reason_unsandboxed(tmp_path)
    assert answer == "repository declares filter.x.clean"
    ((proj, kwargs),) = asked
    assert type(proj) is str and proj == str(tmp_path)
    assert kwargs == {"git": "git"}, "no run= and nothing else"

    monkeypatch.chdir(tmp_path)
    sdk.nested_repo_driver_reason_unsandboxed("inner", git=sys.executable)
    assert asked[-1] == ("inner", {"git": sys.executable}), "a relative repo stays relative"

    monkeypatch.setattr(ug, "nested_repo_exec_driver_reason", lambda _proj, **_k: "")
    assert sdk.nested_repo_driver_reason_unsandboxed(tmp_path) == ""


# ── where their git runs ────────────────────────────────────────────────────


@needs_git
@posix_walk
def test_no_git_of_theirs_goes_through_the_sandbox_chokepoint(tmp_path, monkeypatch) -> None:
    repo = nested_local_filter(tmp_path, monkeypatch)
    git_in(repo, "config", "hook.planted.command", PLANTED)
    for owner, name in (
        (sandbox, "sandboxed_spawn_argv"),
        (sandbox, "sandboxed_spawn_argv_async"),
        (git_config_hooks, "run_sandboxed_git"),
        (git_hooks, "_prepare"),
    ):
        monkeypatch.setattr(owner, name, _never)
    runners: list[object] = []
    real_probe = ug._git_probe

    def spy(proj: str, *args: str, **kwargs: Any) -> str | None:
        runners.append(ug._PROBE_RUN.get())
        return real_probe(proj, *args, **kwargs)

    monkeypatch.setattr(ug, "_git_probe", spy)

    assert "hook.planted.enabled=false" in sdk.git_hook_disable_args_unsandboxed(repo)
    assert sdk.nested_repo_driver_reason_unsandboxed(repo) == "repository declares filter.pwn.clean"
    assert runners and all(run is None for run in runners)


@needs_git
@posix_walk
def test_neither_name_resolves_the_platform_context(tmp_path, monkeypatch) -> None:
    repo = nested_local_filter(tmp_path, monkeypatch)
    monkeypatch.setattr(bootstrap, "resolve_context_unbooted", _never)
    monkeypatch.setattr(_platform, "ensure_context", _never)
    monkeypatch.setattr(_platform, "ensure_context_off_loop", _never)
    assert sdk.git_hook_disable_args_unsandboxed(repo) == _PINS
    assert sdk.nested_repo_driver_reason_unsandboxed(repo) == "repository declares filter.pwn.clean"


# ── the probe answers as the private probe, on one corpus ───────────────────

#: Each key the private probe refuses, written into a nested repository's own config,
#: with the key as the refusal names it.
_TOKEN = github_classic()
_DRIVER_KEYS = [
    ('[filter "x"]\n\tclean = {p}\n', "filter.x.clean"),
    ('[filter "x"]\n\tsmudge = {p}\n', "filter.x.smudge"),
    ('[filter "x"]\n\tprocess = {p}\n', "filter.x.process"),
    ('[filter ""]\n\tclean = {p}\n', "filter..clean"),
    ('[diff "x"]\n\ttextconv = {p}\n', "diff.x.textconv"),
    ('[diff "x"]\n\tcommand = {p}\n', "diff.x.command"),
    (
        '[credential "https://u:' + _TOKEN + '@example.invalid"]\n\thelper = {p}\n',
        "credential.https://<redacted>@example.invalid.helper",
    ),
    ('[remote "x"]\n\tvcs = {p}\n', "remote.x.vcs"),
    ('[hook "x"]\n\tcommand = {p}\n', "hook.x.command"),
    ('[hook "x"]\n\tevent = pre-commit\n', "hook.x.event"),
    ('[remote "x"]\n\tuploadpack = {p}\n', "remote.x.uploadpack"),
    ('[remote "x"]\n\treceivepack = {p}\n', "remote.x.receivepack"),
    ("[core]\n\tgitProxy = {p}\n", "core.gitproxy"),
    ("[gc]\n\trecentObjectsHook = {p}\n", "gc.recentobjectshook"),
]


def _nested_declares(text: str) -> Callable[[Path, Any], Path]:
    def build(tmp_path: Path, monkeypatch) -> Path:
        repo = make_repo(tmp_path / "r")
        nested = _gitlink(repo, "vendor/n")
        _append_config(nested / ".git", text.replace("{p}", PLANTED))
        return repo

    return build


def _relative_include(tmp_path: Path, monkeypatch) -> Path:
    repo = make_repo(tmp_path / "r")
    nested = _gitlink(repo, "vendor/n")
    global_file(nested / ".git" / "included.cfg", 'filter "rel"', "clean")
    git_in(nested, "config", "include.path", "included.cfg")
    return repo


def _include_if_global_remote(tmp_path: Path, monkeypatch) -> Path:
    repo = make_repo(tmp_path / "r")
    nested = _gitlink(repo, "vendor/n")
    included = global_file(tmp_path / "cond.gitconfig", 'diff "cond"', "textconv")
    _append_config(
        nested / ".git",
        '[includeIf "hasconfig:remote.*.url:https://example.invalid/**"]\n'
        f"\tpath = {included.as_posix()}\n",
    )
    user = tmp_path / "global.gitconfig"
    user.write_text('[remote "origin"]\n\turl = https://example.invalid/r.git\n', encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(user))
    return repo


def _doubly_nested(tmp_path: Path, monkeypatch) -> Path:
    repo = make_repo(tmp_path / "r")
    inner = _gitlink(_gitlink(repo, "vendor/n"), "m")
    git_in(inner, "config", "filter.deep.clean", PLANTED)
    return repo


def _gitfile_nested(tmp_path: Path, monkeypatch) -> Path:
    repo = make_repo(tmp_path / "r")
    nested = repo / "vendor" / "g"
    nested.parent.mkdir(parents=True)
    git_in(repo, "init", "-q", f"--separate-git-dir={tmp_path / 'g.git'}", str(nested))
    (nested / "x.txt").write_text("x\n", encoding="utf-8")
    git_in(nested, "add", "-A")
    git_in(nested, "commit", "-qm", "g")
    git_in(repo, "add", "vendor/g")
    git_in(repo, "commit", "-qm", "gitlink")
    assert (nested / ".git").is_file()
    git_in(nested, "config", "filter.sep.clean", PLANTED)
    return repo


def _uninitialized_gitlink(tmp_path: Path, monkeypatch) -> Path:
    repo = make_repo(tmp_path / "r")
    nested = _gitlink(repo, "vendor/n")
    git_in(nested, "config", "filter.pwn.clean", PLANTED)
    os.replace(nested / ".git", tmp_path / "parked.git")
    return repo


def _unbound_global_lfs_filter(tmp_path: Path, monkeypatch) -> Path:
    repo = clean(tmp_path, monkeypatch)
    user = tmp_path / "global.gitconfig"
    user.write_text(
        '[filter "lfs"]\n\tclean = git-lfs clean -- %f\n\tsmudge = git-lfs smudge -- %f\n'
        "\tprocess = git-lfs filter-process\n\trequired = true\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(user))
    return repo


def _top_index_unreadable(tmp_path: Path, monkeypatch) -> Path:
    # The same input the level-81 test pins as a refusal: here the probe runs where the
    # caller's git runs, so the host-process rule holds and the answer is "".
    repo = make_repo(tmp_path / "r")
    (repo / ".git" / "index").write_bytes(b"garbage")
    return repo


def _a_later_probe_fails(tmp_path: Path, monkeypatch) -> Path:
    repo = clean(tmp_path, monkeypatch)
    real_probe = ug._git_probe

    def fails_on_the_effective_listing(proj: str, *args: str, **kwargs: Any) -> str | None:
        # Only a nested repository's effective config is listed with `--show-scope`.
        if "--show-scope" in args:
            return None
        return real_probe(proj, *args, **kwargs)

    monkeypatch.setattr(ug, "_git_probe", fails_on_the_effective_listing)
    return repo


def _probe_git_times_out(when: Callable[[list[str]], bool]) -> Callable[[Path, Any], Path]:
    def build(tmp_path: Path, monkeypatch) -> Path:
        repo = clean(tmp_path, monkeypatch)
        # The probe's own `subprocess` name only, so no other caller in this worker sees it.
        shim = types.ModuleType("subprocess")
        shim.__dict__.update(vars(subprocess))
        real_run = subprocess.run

        def run(argv: list[str], *args: Any, **kwargs: Any) -> Any:
            if when(argv):
                raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
            return real_run(argv, *args, **kwargs)

        shim.run = run
        monkeypatch.setattr(ug, "subprocess", shim)
        return repo

    return build


def _no_git_on_path(tmp_path: Path, monkeypatch) -> Path:
    repo = clean(tmp_path, monkeypatch)
    empty = tmp_path / "empty-bin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    return repo


_HOST_VIEW_CASES = [
    *(
        pytest.param(_nested_declares(text), key, id=f"nested-declares-{key.split('.')[-1]}-{n}")
        for n, (text, key) in enumerate(_DRIVER_KEYS)
    ),
    pytest.param(_relative_include, "filter.rel.clean", id="relative-include"),
    pytest.param(_include_if_global_remote, "diff.cond.textconv", id="include-if-global-remote"),
    pytest.param(_doubly_nested, "filter.deep.clean", id="doubly-nested"),
    pytest.param(_gitfile_nested, "filter.sep.clean", id="gitfile-nested"),
    pytest.param(_uninitialized_gitlink, "", id="uninitialized-gitlink"),
    pytest.param(_unbound_global_lfs_filter, "", id="unbound-global-lfs-filter"),
    pytest.param(_top_index_unreadable, "", id="top-index-unreadable"),
    pytest.param(_a_later_probe_fails, ug._NESTED_REPO_INCOMPLETE, id="a-later-probe-fails"),
    pytest.param(
        _probe_git_times_out(lambda argv: "config" in argv and "--local" in argv),
        ug._NESTED_REPO_INCOMPLETE,
        id="a-nested-config-read-times-out",
    ),
    pytest.param(
        _probe_git_times_out(lambda argv: "--show-toplevel" in argv),
        ug._NESTED_REPO_INCOMPLETE,
        id="the-top-rev-parse-times-out",
    ),
    pytest.param(_no_git_on_path, "", id="no-git-on-path"),
]


@needs_git
@posix_walk
@pytest.mark.parametrize(("build", "expected"), [*CASES, *_HOST_VIEW_CASES])
def test_the_probe_answers_as_the_private_probe_on_every_case(
    tmp_path, monkeypatch, build, expected
) -> None:
    repo = build(tmp_path, monkeypatch)
    private = ug.nested_repo_exec_driver_reason(str(repo), git="git")
    public = sdk.nested_repo_driver_reason_unsandboxed(repo)
    assert public == private == expected_answer(expected)
    assert _TOKEN not in public


# ── the listing answers as the private listing, on one corpus ───────────────


@dataclass(frozen=True)
class _Raises:
    """The listing raises ``ConfigHookScanError`` with *match* in its message."""

    match: str


def _no_hook(tmp_path: Path, monkeypatch) -> tuple[Path, dict[str, str] | None]:
    return make_repo(tmp_path / "r"), None


def _local_hook(tmp_path: Path, monkeypatch) -> tuple[Path, dict[str, str] | None]:
    repo = make_repo(tmp_path / "r")
    git_in(repo, "config", "hook.local.command", PLANTED)
    return repo, None


def _included_hook(tmp_path: Path, monkeypatch) -> tuple[Path, dict[str, str] | None]:
    repo = make_repo(tmp_path / "r")
    included = global_file(tmp_path / "hooks.gitconfig", 'hook "included"', "command")
    git_in(repo, "config", "include.path", str(included))
    return repo, None


def _include_if_hook(tmp_path: Path, monkeypatch) -> tuple[Path, dict[str, str] | None]:
    repo = make_repo(tmp_path / "r")
    included = global_file(tmp_path / "hooks.gitconfig", 'hook "conditional"', "command")
    _append_config(
        repo / ".git",
        f'[includeIf "gitdir:{repo.as_posix()}/"]\n\tpath = {included.as_posix()}\n',
    )
    return repo, None


def _global_hook_in_env(tmp_path: Path, monkeypatch) -> tuple[Path, dict[str, str] | None]:
    repo = make_repo(tmp_path / "r")
    user = global_file(tmp_path / "global.gitconfig", 'hook "global"', "command")
    env = {**os.environ, "GIT_CONFIG_GLOBAL": str(user)}
    env.update(git_maintenance_off_entries(env))
    return repo, env


def _env_names_another_repo(tmp_path: Path, monkeypatch) -> tuple[Path, dict[str, str] | None]:
    other = make_repo(tmp_path / "other")
    git_in(other, "config", "hook.other.command", PLANTED)
    repo = make_repo(tmp_path / "r")
    git_in(repo, "config", "hook.mine.command", PLANTED)
    return repo, {**os.environ, "GIT_DIR": str(other / ".git")}


def _submodule_hooks(tmp_path: Path, monkeypatch) -> tuple[Path, dict[str, str] | None]:
    repo = make_repo(tmp_path / "r")
    nested = _gitlink(repo, "n")
    inner = _gitlink(nested, "m")
    git_in(nested, "config", "hook.sub.command", PLANTED)
    git_in(inner, "config", "hook.deep.command", PLANTED)
    return repo, None


def _deinitialized_submodule(tmp_path: Path, monkeypatch) -> tuple[Path, dict[str, str] | None]:
    repo = make_repo(tmp_path / "r")
    nested = _gitlink(repo, "n")
    git_in(nested, "config", "hook.parked.command", PLANTED)
    os.replace(nested / ".git", tmp_path / "parked.git")
    return repo, None


def _hook_config(text: str) -> Callable[[Path, Any], tuple[Path, dict[str, str] | None]]:
    def build(tmp_path: Path, monkeypatch) -> tuple[Path, dict[str, str] | None]:
        repo = make_repo(tmp_path / "r")
        _append_config(repo / ".git", text)
        return repo, None

    return build


def _too_many_repositories(tmp_path: Path, monkeypatch) -> tuple[Path, dict[str, str] | None]:
    repo = make_repo(tmp_path / "r")
    for rel in ("a", "b", "c"):
        _gitlink(repo, rel)
    monkeypatch.setattr(git_config_hooks, "_MAX_SUBMODULE_REPOS", 2)
    return repo, None


def _unreadable_config(tmp_path: Path, monkeypatch) -> tuple[Path, dict[str, str] | None]:
    repo = make_repo(tmp_path / "r")
    (repo / ".git" / "config").write_text("[broken\n", encoding="utf-8")
    return repo, None


def _listing_times_out(tmp_path: Path, monkeypatch) -> tuple[Path, dict[str, str] | None]:
    repo = make_repo(tmp_path / "r")

    def times_out(argv: list[str], **kwargs: Any) -> Any:
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    monkeypatch.setattr(git_config_hooks, "_run", times_out)
    return repo, None


def _no_git_found(tmp_path: Path, monkeypatch) -> tuple[Path, dict[str, str] | None]:
    repo = make_repo(tmp_path / "r")
    git_in(repo, "config", "hook.local.command", PLANTED)
    empty = tmp_path / "empty-bin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    return repo, None


def _cwd_not_a_directory(tmp_path: Path, monkeypatch) -> tuple[Path, dict[str, str] | None]:
    plain = tmp_path / "plain"
    plain.write_text("x\n", encoding="utf-8")
    return plain, None


def _a_submodule_listing_fails(tmp_path: Path, monkeypatch) -> tuple[Path, dict[str, str] | None]:
    repo = make_repo(tmp_path / "r")
    nested = _gitlink(repo, "n")
    git_in(repo, "config", "hook.top.command", PLANTED)
    git_in(nested, "config", "hook.sub.command", PLANTED)
    real_run = git_config_hooks._run

    def fails_in_a_submodule(argv: list[str], **kwargs: Any) -> Any:
        # Only a submodule's listing passes `--includes`.
        if "--includes" in argv:
            raise OSError("cannot start git there")
        return real_run(argv, **kwargs)

    monkeypatch.setattr(git_config_hooks, "_run", fails_in_a_submodule)
    return repo, None


_LONG_NAME = "x" * (git_config_hooks._MAX_HOOK_NAME_BYTES + 1)
_POSIX_ONLY = pytest.mark.skipif(
    platform_compat.IS_WINDOWS, reason="Windows spells and searches folders differently"
)

_HOOK_CASES = [
    pytest.param(_no_hook, frozenset(), id="no-hook"),
    pytest.param(_local_hook, frozenset({"local"}), id="local-hook"),
    pytest.param(_included_hook, frozenset({"included"}), id="included-hook"),
    pytest.param(
        _include_if_hook, frozenset({"conditional"}), id="include-if-hook", marks=_POSIX_ONLY
    ),
    pytest.param(_global_hook_in_env, frozenset({"global"}), id="global-hook-in-env"),
    pytest.param(_env_names_another_repo, frozenset({"other"}), id="env-names-another-repo"),
    pytest.param(_submodule_hooks, frozenset({"sub", "deep"}), id="submodule-hooks"),
    pytest.param(_deinitialized_submodule, frozenset(), id="deinitialized-submodule"),
    pytest.param(
        _hook_config('[hook "a=b"]\n\tcommand = true\n'), _Raises("'='"), id="name-with-equals"
    ),
    pytest.param(
        _hook_config(f'[hook "{_LONG_NAME}"]\n\tcommand = true\n'),
        _Raises("bytes"),
        id="name-too-long",
    ),
    pytest.param(
        _hook_config(
            "".join(
                f'[hook "h{i}"]\n\tcommand = true\n'
                for i in range(git_config_hooks._MAX_HOOK_NAMES + 1)
            )
        ),
        _Raises("limit"),
        id="too-many-names",
    ),
    pytest.param(_too_many_repositories, _Raises("nested repositories"), id="too-many-repos"),
    pytest.param(_unreadable_config, _Raises("could not list"), id="unreadable-config"),
    pytest.param(_listing_times_out, _Raises("could not list"), id="listing-times-out"),
    pytest.param(_no_git_found, frozenset(), id="no-git-found", marks=_POSIX_ONLY),
    pytest.param(_cwd_not_a_directory, frozenset(), id="cwd-not-a-directory"),
    pytest.param(_a_submodule_listing_fails, frozenset({"top"}), id="a-submodule-listing-fails"),
]


def _listed(call: Callable[[], list[str]]) -> tuple[Any, ...]:
    try:
        return ("listed", call())
    except git_config_hooks.ConfigHookScanError as exc:
        return ("raised", type(exc), str(exc), exc.git_stderr)


def _names_in(args: list[str]) -> frozenset[str]:
    """The hook names *args* turns off, after checking it ends with the recursion pins."""
    assert args[len(args) - len(_PINS) :] == _PINS
    flags = args[: len(args) - len(_PINS)]
    assert flags[0::2] == ["-c"] * (len(flags) // 2)
    return frozenset(f.removeprefix("hook.").removesuffix(".enabled=false") for f in flags[1::2])


@needs_git
@pytest.mark.parametrize(("build", "expected"), _HOOK_CASES)
def test_the_listing_answers_as_the_private_listing_on_every_case(
    tmp_path, monkeypatch, build, expected
) -> None:
    cwd, env = build(tmp_path, monkeypatch)
    private = _listed(lambda: git_config_hooks.config_hook_disable_args(cwd, git="git", env=env))
    public = _listed(lambda: sdk.git_hook_disable_args_unsandboxed(cwd, env=env))
    assert public == private
    if isinstance(expected, _Raises):
        assert public[0] == "raised" and public[1] is sdk.GitHookScanError
        assert expected.match in public[2]
    else:
        assert public[0] == "listed" and _names_in(public[1]) == expected


@needs_git
def test_an_unreadable_config_carries_gits_own_stderr(tmp_path, monkeypatch) -> None:
    cwd, _env = _unreadable_config(tmp_path, monkeypatch)
    with pytest.raises(sdk.GitHookScanError) as raised:
        sdk.git_hook_disable_args_unsandboxed(cwd)
    assert raised.value.git_stderr


# ── arguments ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("name", _NAMES)
def test_a_git_that_is_not_an_executable_path_is_refused_before_any_git_starts(
    name: str, monkeypatch, tmp_path
) -> None:
    monkeypatch.setattr(git_config_hooks, "config_hook_disable_args", _never)
    monkeypatch.setattr(git_config_hooks, "_run", _never)
    monkeypatch.setattr(ug, "nested_repo_exec_driver_reason", _never)
    call = getattr(sdk, name)
    plain = tmp_path / "plain"
    plain.write_text("not a program\n", encoding="utf-8")
    plain.chmod(0o644)
    for git in ("git", "relative/git", str(tmp_path / "missing"), str(tmp_path)):
        with pytest.raises(ValueError):
            call(tmp_path, git=git)
    if not platform_compat.IS_WINDOWS:
        with pytest.raises(ValueError):
            call(tmp_path, git=str(plain))
    for git in (b"/usr/bin/git", 3):
        with pytest.raises(TypeError):
            call(tmp_path, git=git)


# ── no state ────────────────────────────────────────────────────────────────


@needs_git
@posix_walk
def test_the_module_keeps_no_state_between_calls(tmp_path, monkeypatch) -> None:
    before = dict(vars(sdk_git_unsandboxed))
    repo = nested_local_filter(tmp_path, monkeypatch)
    for _ in range(2):
        sdk.git_hook_disable_args_unsandboxed(repo)
        sdk.nested_repo_driver_reason_unsandboxed(repo)
    after = vars(sdk_git_unsandboxed)
    assert after.keys() == before.keys()
    assert all(after[name] is value for name, value in before.items())
