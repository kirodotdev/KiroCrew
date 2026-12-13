"""The backend SDK's nested-repo driver probe (seam level 81).

What is pinned: the name is exported at level 81 and takes ``repo`` then the keywords
``mode`` and ``git``; its verdict is the gateway's private probe's on every case that
probe tells apart, because it is that probe, looked up at call time; every probe git,
``check-attr`` and its input included, goes through the sandbox chokepoint at the
caller's tier and none reaches ``subprocess.run`` directly; through the real chokepoint
(its OS wrap stubbed) the ``GIT_CONFIG_*`` neutralizer entries survive the scrub and the
probe git still reads a nested repository's own config and the global config its
attributes bind; a top index git cannot list, a work tree this process cannot see and a
probe the sandbox did not start each refuse where the private probe would answer
``""`` or never run; the chokepoint's refusal is raised with no git run, and its
pass-through under the unsandboxed opt-in answers as the private probe; a bad ``mode``
or ``git`` is refused before any git runs; and the shared sandboxed runner feeds git its
input.
"""

from __future__ import annotations

import inspect
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from git_maintenance_helpers import git_maintenance_off_entries

from kiro_crew import git_config_hooks, platform_compat, sandbox
from kiro_crew.apps import backend_sdk as sdk
from kiro_crew.apps.backend_sdk import git_nested as sdk_git_nested
from kiro_crew.platform import update_governance as ug
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="no git on PATH")
#: The private probe's nested walk is pinned on POSIX, as
#: ``test_host_git_repo_exec_neutralization.py`` pins it.
posix_walk = pytest.mark.skipif(
    platform_compat.IS_WINDOWS, reason="the nested walk is pinned on POSIX"
)

#: The program the planted drivers name. The probe only reads config, so it never runs.
_PLANTED = "planted-driver-program"
#: One line the sandbox launcher writes when it did not start the command.
_LAUNCHER_REFUSAL = "sandbox: unshare(CLONE_NEWUSER) failed: errno 1"


def _never(*_args: Any, **_kwargs: Any) -> Any:
    raise AssertionError("ran a git the probe had to refuse first")


def _git() -> str:
    """The one git both probes run, so their verdicts can be compared."""
    found = shutil.which("git")
    assert found is not None
    return os.path.abspath(found)


@pytest.fixture(autouse=True)
def _no_host_git_config(_floor_monkeypatch):
    # Only the config a test plants is read. Set through the isolation floor's own
    # MonkeyPatch, so a test that points at its own global file still undoes cleanly.
    _floor_monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    _floor_monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


class _Chokepoint:
    """Stands in for ``sandbox.sandboxed_spawn_argv``: records, then hands the argv back."""

    def __init__(self) -> None:
        self.calls: list[tuple[list[str], str, dict[str, str]]] = []

    def __call__(self, argv, mode="standard", *, env=None, **_kw):
        given = dict(env) if env is not None else dict(os.environ)
        self.calls.append((list(argv), mode, given))
        return list(argv), dict(given), None


@pytest.fixture
def chokepoint(monkeypatch) -> _Chokepoint:
    recorder = _Chokepoint()
    monkeypatch.setattr("kiro_crew.sandbox.sandboxed_spawn_argv", recorder)
    return recorder


def _g(cwd: Path, *args: str) -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        GIT_AUTHOR_NAME="t",
        GIT_AUTHOR_EMAIL="t@t",
        GIT_COMMITTER_NAME="t",
        GIT_COMMITTER_EMAIL="t@t",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
    )
    env.update(git_maintenance_off_entries(env))
    subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )


def _repo(path: Path) -> Path:
    path.mkdir(parents=True)
    _g(path, "init", "-q")
    (path / "a.txt").write_text("one\n")
    _g(path, "add", "-A")
    _g(path, "commit", "-qm", "one")
    return path


def _with_nested(repo: Path, attributes: str = "* filter=pwn\n") -> Path:
    """Commit an initialized nested repo as a gitlink, its attributes binding ``pwn``."""
    nested = repo / "vendor" / "n"
    nested.mkdir(parents=True)
    _g(nested, "init", "-q")
    (nested / "x.txt").write_text("x\n")
    (nested / ".gitattributes").write_text(attributes)
    _g(nested, "add", "-A")
    _g(nested, "commit", "-qm", "n")
    _g(repo, "add", "vendor/n")
    _g(repo, "commit", "-qm", "gitlink")
    return nested


def _global_file(path: Path, section: str, key: str) -> Path:
    path.write_text(f"[{section}]\n\t{key} = {_PLANTED}\n")
    return path


# ── the name and its level ──────────────────────────────────────────────────


def test_the_name_is_exported_at_seam_level_eighty_one() -> None:
    assert "nested_repo_driver_reason" in sdk.__all__
    assert "nested_repo_driver_reason" in dir(sdk)
    assert sdk._LAZY_EXPORTS["nested_repo_driver_reason"] == "git_nested"
    assert sdk._EXPORT_LEVELS["nested_repo_driver_reason"] == 81 <= sdk.SDK_LEVEL
    routed = {name for name, module in sdk._LAZY_EXPORTS.items() if module == "git_nested"}
    assert routed == set(sdk_git_nested.__all__)
    assert sdk.nested_repo_driver_reason is sdk_git_nested.nested_repo_driver_reason


def test_its_parameters_are_repo_then_keyword_mode_and_git() -> None:
    params = inspect.signature(sdk.nested_repo_driver_reason).parameters
    assert list(params) == ["repo", "mode", "git"]
    keyword_only = [name for name, p in params.items() if p.kind is p.KEYWORD_ONLY]
    assert keyword_only == ["mode", "git"]
    assert params["mode"].default == "standard" and params["git"].default is None


# ── the verdict is the private probe's ──────────────────────────────────────


def _clean(tmp_path: Path, monkeypatch) -> Path:
    repo = _repo(tmp_path / "r")
    _with_nested(repo, attributes="*.bin binary\n")
    return repo


def _nested_local_filter(tmp_path: Path, monkeypatch) -> Path:
    repo = _repo(tmp_path / "r")
    _g(_with_nested(repo), "config", "filter.pwn.clean", _PLANTED)
    return repo


def _nested_worktree_driver(tmp_path: Path, monkeypatch) -> Path:
    repo = _repo(tmp_path / "r")
    nested = _with_nested(repo)
    _g(nested, "config", "--local", "extensions.worktreeConfig", "true")
    _g(nested, "config", "--worktree", "diff.pwn.textconv", _PLANTED)
    return repo


def _nested_included_driver(tmp_path: Path, monkeypatch) -> Path:
    repo = _repo(tmp_path / "r")
    included = _global_file(tmp_path / "included.gitconfig", 'filter "pwn"', "smudge")
    _g(_with_nested(repo), "config", "include.path", str(included))
    return repo


def _global_driver_bound(tmp_path: Path, monkeypatch) -> Path:
    repo = _repo(tmp_path / "r")
    _with_nested(repo)
    user = _global_file(tmp_path / "global.gitconfig", 'filter "pwn"', "clean")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(user))
    return repo


def _global_driver_not_bound(tmp_path: Path, monkeypatch) -> Path:
    repo = _repo(tmp_path / "r")
    _with_nested(repo)
    user = _global_file(tmp_path / "global.gitconfig", 'filter "other"', "clean")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(user))
    return repo


def _past_the_depth_bound(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setattr(ug, "_MAX_NESTED_REPO_DEPTH", 0)
    return _clean(tmp_path, monkeypatch)


def _past_the_count_bound(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setattr(ug, "_MAX_NESTED_REPOS", 0)
    return _clean(tmp_path, monkeypatch)


def _nested_config_deleted(tmp_path: Path, monkeypatch) -> Path:
    repo = _repo(tmp_path / "r")
    (_with_nested(repo) / ".git" / "config").unlink()
    return repo


_CASES = [
    pytest.param(_clean, "", id="clean"),
    pytest.param(_nested_local_filter, "filter.pwn.clean", id="nested-local-filter"),
    pytest.param(_nested_worktree_driver, "diff.pwn.textconv", id="nested-worktree-driver"),
    pytest.param(_nested_included_driver, "filter.pwn.smudge", id="nested-included-driver"),
    pytest.param(_global_driver_bound, "filter.pwn.clean", id="global-driver-bound"),
    pytest.param(_global_driver_not_bound, "", id="global-driver-not-bound"),
    pytest.param(_past_the_depth_bound, ug._NESTED_REPO_LIMIT, id="past-the-depth-bound"),
    pytest.param(_past_the_count_bound, ug._NESTED_REPO_LIMIT, id="past-the-count-bound"),
    pytest.param(_nested_config_deleted, ug._NESTED_REPO_INCOMPLETE, id="nested-config-deleted"),
]


@needs_git
@posix_walk
@pytest.mark.parametrize(("build", "expected"), _CASES)
def test_the_verdict_is_the_private_probes_on_every_case_it_distinguishes(
    tmp_path, monkeypatch, chokepoint, build, expected
) -> None:
    repo = build(tmp_path, monkeypatch)
    private = ug.nested_repo_exec_driver_reason(str(repo), git=_git())
    public = sdk.nested_repo_driver_reason(repo, git=_git())
    assert public == private
    if expected in ("", ug._NESTED_REPO_LIMIT, ug._NESTED_REPO_INCOMPLETE):
        assert public == expected
    else:
        assert public == f"repository declares {expected}"
    assert chokepoint.calls, "the probe ran no git through the chokepoint"


@needs_git
@posix_walk
def test_a_probe_that_times_out_refuses_as_the_private_probe_does(
    tmp_path, monkeypatch, chokepoint
) -> None:
    repo = _clean(tmp_path, monkeypatch)
    real_run, real_scan_run = subprocess.run, git_config_hooks._run

    def _times_out(real):
        def run(argv, *args, **kwargs):
            if "ls-files" in argv:
                raise subprocess.TimeoutExpired(argv, 10)
            return real(argv, *args, **kwargs)

        return run

    monkeypatch.setattr(ug.subprocess, "run", _times_out(real_run))
    monkeypatch.setattr(git_config_hooks, "_run", _times_out(real_scan_run))
    assert ug.nested_repo_exec_driver_reason(str(repo), git=_git()) == ug._NESTED_REPO_INCOMPLETE
    assert sdk.nested_repo_driver_reason(repo, git=_git()) == ug._NESTED_REPO_INCOMPLETE


def test_it_is_the_private_probe_read_at_call_time(monkeypatch, chokepoint, tmp_path) -> None:
    asked: list[tuple[str, dict[str, Any]]] = []

    def probe(proj: str, **kwargs: Any) -> str:
        asked.append((proj, kwargs))
        return "repository declares filter.x.clean"

    monkeypatch.setattr(ug, "nested_repo_exec_driver_reason", probe)
    assert sdk.nested_repo_driver_reason(tmp_path) == "repository declares filter.x.clean"
    ((proj, kwargs),) = asked
    assert proj == str(tmp_path)
    assert kwargs["git"] == "git" and callable(kwargs["run"])


def test_a_relative_repo_is_joined_to_this_process_once(monkeypatch, chokepoint, tmp_path) -> None:
    asked: list[str] = []
    monkeypatch.setattr(ug, "nested_repo_exec_driver_reason", lambda p, **_k: asked.append(p) or "")
    monkeypatch.chdir(tmp_path)
    assert sdk.nested_repo_driver_reason("inner") == ""
    assert asked == [os.path.join(os.getcwd(), "inner")]


# ── every probe git goes through the chokepoint ─────────────────────────────


def _pins(env: dict[str, str]) -> list[tuple[str, str]]:
    return [
        (env[f"GIT_CONFIG_KEY_{i}"], env[f"GIT_CONFIG_VALUE_{i}"])
        for i in range(int(env["GIT_CONFIG_COUNT"]))
    ]


@needs_git
@posix_walk
@pytest.mark.parametrize("mode", ["standard", "strict"])
def test_every_probe_git_goes_through_the_chokepoint_at_the_callers_mode(
    tmp_path, monkeypatch, chokepoint, mode
) -> None:
    repo = _global_driver_bound(tmp_path, monkeypatch)
    git = _git()
    ran: list[tuple[list[str], dict[str, Any]]] = []
    real_scan_run = git_config_hooks._run

    def scan_run(argv, **kwargs):
        ran.append((list(argv), dict(kwargs)))
        return real_scan_run(argv, **kwargs)

    direct: list[list[str]] = []
    real_run = subprocess.run

    def watched(argv, *args, **kwargs):
        direct.append(list(argv) if isinstance(argv, (list, tuple)) else [str(argv)])
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(git_config_hooks, "_run", scan_run)
    monkeypatch.setattr(subprocess, "run", watched)

    assert "filter.pwn.clean" in sdk.nested_repo_driver_reason(repo, mode=mode, git=git)
    assert chokepoint.calls and len(ran) == len(chokepoint.calls)
    assert not [argv for argv in direct if argv and os.path.basename(argv[0]) == "git"]
    subcommands = set()
    for (argv, seen_mode, env), (run_argv, run_kwargs) in zip(chokepoint.calls, ran):
        assert argv[0] == git and seen_mode == mode
        assert run_argv == argv
        subcommands.add(argv[1])
        pins = {key.lower(): value for key, value in _pins(env)}
        assert "core.fsmonitor" in pins and pins["core.attributesfile"] == os.devnull
        assert run_kwargs["env"]["GIT_TERMINAL_PROMPT"] == "0"
        if argv[1] == "check-attr":
            assert run_kwargs["input"].endswith(b"\0")
        else:
            assert run_kwargs["stdin"] == subprocess.DEVNULL
    assert {"rev-parse", "ls-files", "config", "check-attr"} <= subcommands


@needs_git
@posix_walk
def test_the_neutralizer_entries_and_both_config_views_survive_the_real_scrub(
    tmp_path, monkeypatch
) -> None:
    """Through the real chokepoint (its OS wrap stubbed): the env the probe git starts
    with keeps every ``GIT_CONFIG_*`` entry the probe set, and that git still reads the
    nested repository's own config and the global config (``$HOME/.gitconfig``) its
    attributes bind."""
    monkeypatch.setattr(sandbox, "wrap_argv", lambda argv, **kw: (list(argv), None))
    given: list[dict[str, str]] = []
    real_chokepoint = sandbox.sandboxed_spawn_argv

    def through(argv, mode="standard", *, env=None, **kwargs):
        given.append(dict(env or {}))
        return real_chokepoint(argv, mode, env=env, **kwargs)

    monkeypatch.setattr(sandbox, "sandboxed_spawn_argv", through)
    started: list[dict[str, str]] = []
    real_scan_run = git_config_hooks._run

    def scan_run(argv, **kwargs):
        started.append(dict(kwargs["env"]))
        return real_scan_run(argv, **kwargs)

    monkeypatch.setattr(git_config_hooks, "_run", scan_run)

    # The nested repository's own config.
    local = _nested_local_filter(tmp_path / "local", monkeypatch)
    assert sdk.nested_repo_driver_reason(local) == "repository declares filter.pwn.clean"
    # The global config, read from the home the probe git starts with.
    home = tmp_path / "home"
    home.mkdir()
    _global_file(home / ".gitconfig", 'filter "pwn"', "clean")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("GIT_CONFIG_GLOBAL", raising=False)
    bound = _repo(tmp_path / "bound" / "r")
    _with_nested(bound)
    assert sdk.nested_repo_driver_reason(bound) == "repository declares filter.pwn.clean"

    assert given and len(started) == len(given)
    for before, after in zip(given, started):
        assert _pins(after) == _pins(before)
        assert ("core.attributesFile", os.devnull) in _pins(after)
        assert after.get("HOME") == before.get("HOME")


# ── refusals the private probe does not make ────────────────────────────────


@needs_git
@posix_walk
def test_a_top_index_it_cannot_list_refuses_where_the_private_probe_answers_empty(
    tmp_path, chokepoint
) -> None:
    repo = _repo(tmp_path / "r")
    (repo / ".git" / "index").write_bytes(b"garbage")
    assert ug.nested_repo_exec_driver_reason(str(repo), git=_git()) == ""
    assert sdk.nested_repo_driver_reason(repo, git=_git()) == ug._NESTED_REPO_INCOMPLETE


@needs_git
@posix_walk
def test_a_work_tree_that_is_not_a_directory_here_refuses(
    tmp_path, monkeypatch, chokepoint
) -> None:
    repo = _clean(tmp_path, monkeypatch)
    assert sdk.nested_repo_driver_reason(repo) == ""
    elsewhere = str(tmp_path / "not-here")
    real_scan_run = git_config_hooks._run

    def reports_another_root(argv, **kwargs):
        if "--show-toplevel" in argv:
            return subprocess.CompletedProcess(argv, 0, f"{elsewhere}\n".encode(), b"")
        return real_scan_run(argv, **kwargs)

    monkeypatch.setattr(git_config_hooks, "_run", reports_another_root)
    assert sdk.nested_repo_driver_reason(repo) == ug._NESTED_REPO_INCOMPLETE


def test_a_probe_the_sandbox_did_not_start_refuses_and_never_reads_as_clean(
    monkeypatch, chokepoint, tmp_path
) -> None:
    ran: list[list[str]] = []

    def launcher_refused(argv, **_kwargs):
        ran.append(list(argv))
        return subprocess.CompletedProcess(argv, 1, b"", f"{_LAUNCHER_REFUSAL}\n".encode())

    monkeypatch.setattr(git_config_hooks, "_run", launcher_refused)
    reason = sdk.nested_repo_driver_reason(tmp_path)
    assert reason.startswith(f"{ug._NESTED_REPO_INCOMPLETE}: ")
    assert "did not start" in reason and _LAUNCHER_REFUSAL in reason
    assert len(ran) == 1


# ── the chokepoint decides where git runs ───────────────────────────────────


def test_the_chokepoints_refusal_is_raised_with_no_git_run(monkeypatch, tmp_path) -> None:
    def no_backend(argv, mode="standard", *, env=None, **_kw):
        raise sandbox.SandboxUnavailableError("no backend", "no_backend", "probe said no")

    monkeypatch.setattr("kiro_crew.sandbox.sandboxed_spawn_argv", no_backend)
    monkeypatch.setattr(git_config_hooks, "_run", _never)
    with pytest.raises(sdk.SandboxUnavailableError) as raised:
        sdk.nested_repo_driver_reason(tmp_path)
    assert (raised.value.kind, raised.value.detail) == ("no_backend", "probe said no")


@needs_git
@posix_walk
def test_under_the_unsandboxed_opt_in_it_answers_as_the_private_probe(
    tmp_path, monkeypatch, chokepoint
) -> None:
    # The chokepoint hands the argv back unwrapped under the opt-in, as the stub does.
    repo = _nested_local_filter(tmp_path, monkeypatch)
    public = sdk.nested_repo_driver_reason(repo, git=_git())
    assert public == ug.nested_repo_exec_driver_reason(str(repo), git=_git())
    assert public == "repository declares filter.pwn.clean"


# ── arguments ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("mode", ["off", "cc", "auto", "", "STRICT"])
def test_a_mode_it_does_not_accept_is_refused_before_any_git_runs(
    monkeypatch, tmp_path, mode
) -> None:
    monkeypatch.setattr("kiro_crew.sandbox.sandboxed_spawn_argv", _never)
    monkeypatch.setattr(ug, "nested_repo_exec_driver_reason", _never)
    with pytest.raises(ValueError):
        sdk.nested_repo_driver_reason(tmp_path, mode=mode)


def test_a_git_that_is_not_an_executable_path_is_refused_before_any_git_runs(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.setattr("kiro_crew.sandbox.sandboxed_spawn_argv", _never)
    monkeypatch.setattr(ug, "nested_repo_exec_driver_reason", _never)
    plain = tmp_path / "plain"
    plain.write_text("not a program\n")
    plain.chmod(0o644)
    for git in ("git", "relative/git", str(tmp_path / "missing"), str(tmp_path)):
        with pytest.raises(ValueError):
            sdk.nested_repo_driver_reason(tmp_path, git=git)
    if not platform_compat.IS_WINDOWS:
        with pytest.raises(ValueError):
            sdk.nested_repo_driver_reason(tmp_path, git=str(plain))
    with pytest.raises(TypeError):
        sdk.nested_repo_driver_reason(tmp_path, git=b"/usr/bin/git")  # type: ignore[arg-type]


def test_the_install_mode_is_resolved_once_per_call(monkeypatch, chokepoint, tmp_path) -> None:
    resolved: list[str] = []
    monkeypatch.setattr(
        sdk_git_nested, "_resolved_mode", lambda checked: resolved.append(checked) or "strict"
    )
    monkeypatch.setattr(ug, "nested_repo_exec_driver_reason", lambda _p, **_k: "")
    assert sdk.nested_repo_driver_reason(tmp_path, mode=sdk.INSTALL_SANDBOX_MODE) == ""
    assert resolved == [sdk.INSTALL_SANDBOX_MODE]


# ── the shared sandboxed runner ─────────────────────────────────────────────


@pytest.mark.parametrize(("stdin", "echoed"), [(b"a\0b\0", b"a\0b\0"), (None, b"")])
def test_the_sandboxed_runner_feeds_git_its_input(chokepoint, tmp_path, stdin, echoed) -> None:
    echo = [sys.executable, "-c", "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"]
    returncode, stdout, _stderr = git_config_hooks.run_sandboxed_git(
        sandbox.sandboxed_spawn_argv,
        echo,
        mode="strict",
        env=dict(os.environ),
        cwd=str(tmp_path),
        stdin=stdin,
    )
    assert (returncode, stdout) == (0, echoed)
    ((argv, mode, _env),) = chokepoint.calls
    assert argv == echo and mode == "strict"
