"""The backend SDK's strict git runner (seam level 77).

What is pinned: the route runner's `git` names the one program its hook listing and its
call run; the name is the gateway worktree route's own git runner, looked up at
call time, so there is one implementation; it takes no tier; the hook listing and the
call run one git, the trusted one by absolute path, both through the chokepoint at
``strict``, with the no-repository-code pair right after the git, the resource-limited
runner, the route's timeout and ``GIT_TERMINAL_PROMPT=0``; neither a caller's ``env``
nor this process's own can outrank the pair, the prompt setting or the sandbox's
markers, through the real chokepoint; a route runner at another tier refuses; a host
with no backend refuses with no git run even under the unsandboxed-exec opt-in, and so
does a process inside a sandbox below ``strict``; the route's refusal is the SDK's
class; and an argument of the wrong shape is refused before anything runs.
"""

from __future__ import annotations

import inspect
import os
import shlex
import subprocess
from pathlib import Path
from typing import Any

import pytest
from git_maintenance_helpers import git_global_config_text

from kiro_crew import git_config_hooks, platform_compat, sandbox
from kiro_crew.apps import backend_sdk as sdk
from kiro_crew.apps.backend_sdk import _platform
from kiro_crew.apps.backend_sdk import git_isolated as sdk_git_isolated
from kiro_crew.apps.backend_sdk.tools import trusted_git_bin
from kiro_crew.constants import KIROCREW_SANDBOX_TOOL_VALUE, KIROCREW_SPAWNED_VALUE
from kiro_crew.dashboard.handlers import worktree
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

#: The trusted git a test host resolves; nothing executes it, every runner is stubbed.
_GIT = os.path.join(os.path.abspath(os.sep), "fixed", "bin", "git")


def _never(*_args: Any, **_kwargs: Any) -> Any:
    raise AssertionError("ran a git the runner had to refuse")


@pytest.fixture
def strict_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """A host outside any sandbox, with a backend for the strict tier and a trusted git."""
    monkeypatch.setattr(sandbox, "enclosing_sandbox_tier", lambda: None)
    monkeypatch.setattr(sandbox, "credential_mask_applies", lambda mode: mode == "strict")
    monkeypatch.setattr(sdk_git_isolated, "trusted_git_bin", lambda: _GIT)


def _recording_runner(monkeypatch: pytest.MonkeyPatch) -> list[tuple[list[str], str, dict]]:
    calls: list[tuple[list[str], str, dict]] = []

    def run_git(args: list[str], cwd: str, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append((list(args), cwd, kwargs))
        return subprocess.CompletedProcess([kwargs["git"], *args], 0, "ok\n", "")

    monkeypatch.setattr(worktree, "_run_git", run_git)
    return calls


def test_the_name_is_exported_at_seam_level_seventy_seven() -> None:
    assert "run_git_isolated" in sdk.__all__ and "run_git_isolated" in dir(sdk)
    assert sdk._LAZY_EXPORTS["run_git_isolated"] == "git_isolated"
    assert sdk._EXPORT_LEVELS["run_git_isolated"] == 77 <= sdk.SDK_LEVEL
    routed = {name for name, module in sdk._LAZY_EXPORTS.items() if module == "git_isolated"}
    assert routed == set(sdk_git_isolated.__all__)
    assert sdk.run_git_isolated is sdk_git_isolated.run_git_isolated


def test_it_takes_no_tier_and_no_git_binary() -> None:
    params = inspect.signature(sdk.run_git_isolated).parameters
    assert list(params) == ["args", "cwd", "env", "stdin", "scan_git_stderr"]
    keyword_only = [name for name, p in params.items() if p.kind is p.KEYWORD_ONLY]
    assert keyword_only == ["env", "stdin", "scan_git_stderr"]


def test_the_route_runner_runs_its_named_git_for_the_listing_and_the_call(
    monkeypatch, tmp_path
) -> None:
    """``_run_git``'s ``git`` is the one program the hook listing and the call run, and a
    listing that fails answers with it too; the route's default stays the bare ``git``."""
    seen: dict[str, list[str]] = {"scan": [], "call": []}

    def scan(cwd, *, spawn_argv, mode, env=None, git="git"):
        seen["scan"].append(git)
        return []

    def spawn(argv, mode="standard", *, env=None, **kw):
        seen["call"].append(argv[0])
        return list(argv), {}, None

    monkeypatch.setattr(worktree, "config_hook_disable_args_sandboxed", scan)
    monkeypatch.setattr(worktree, "sandboxed_spawn_argv", spawn)
    monkeypatch.setattr(
        worktree, "run_limited", lambda argv, **kw: subprocess.CompletedProcess(argv, 0, b"", b"")
    )
    worktree._run_git(["status"], str(tmp_path))
    worktree._run_git(["status"], str(tmp_path), git=_GIT)
    assert seen == {"scan": ["git", _GIT], "call": ["git", _GIT]}

    def refused(cwd, **kw):
        raise git_config_hooks.ConfigHookScanError("hook name holds '='")

    monkeypatch.setattr(worktree, "config_hook_disable_args_sandboxed", refused)
    failed = worktree._run_git(["status"], str(tmp_path), git=_GIT)
    assert (failed.args, failed.returncode) == ([_GIT, "status"], 128)


def test_it_is_the_route_runner_read_at_call_time_with_the_trusted_git(
    strict_host, monkeypatch, tmp_path
) -> None:
    monkeypatch.setenv("KIROCREW_F5_PROBE", "inherited")
    calls = _recording_runner(monkeypatch)
    done = sdk.run_git_isolated(
        ["status", "--porcelain"], tmp_path, stdin=b"input", scan_git_stderr=True
    )
    assert (done.args, done.returncode, done.stdout) == ([_GIT, "status", "--porcelain"], 0, "ok\n")
    ((args, cwd, kwargs),) = calls
    assert (args, cwd) == (["status", "--porcelain"], str(tmp_path))
    env = kwargs.pop("env")
    assert kwargs == {"stdin": b"input", "scan_git_stderr": True, "git": _GIT}
    # With no env, this process's own, the names held for the run gone.
    assert "KIROCREW_F5_PROBE" not in env and env.get("PATH") == os.environ.get("PATH")


def test_a_relative_cwd_is_joined_to_this_process_once(strict_host, monkeypatch, tmp_path) -> None:
    calls = _recording_runner(monkeypatch)
    monkeypatch.chdir(tmp_path)
    sdk.run_git_isolated(["status"], "sub")
    assert calls[0][1] == os.path.join(os.getcwd(), "sub")


def test_the_listing_and_the_call_run_one_git_at_strict(strict_host, monkeypatch, tmp_path) -> None:
    seen: dict[str, Any] = {}

    def scan(cwd, *, spawn_argv, mode, env=None, git="git"):
        seen["scan"] = (cwd, spawn_argv, mode, git)
        return ["-c", "hook.pwn.enabled=false"]

    def spawn(argv, mode="standard", *, env=None, **kw):
        seen["spawn"] = (list(argv), mode)
        return list(argv), {"PATH": os.defpath}, None

    def run(argv, **kw):
        seen["run"] = (list(argv), kw)
        return subprocess.CompletedProcess(argv, 0, b"clean\n", b"")

    monkeypatch.setattr(worktree, "config_hook_disable_args_sandboxed", scan)
    monkeypatch.setattr(worktree, "sandboxed_spawn_argv", spawn)
    monkeypatch.setattr(worktree, "run_limited", run)

    done = sdk.run_git_isolated(["status"], tmp_path)

    assert (done.returncode, done.stdout) == (0, "clean\n")
    # The listing runs the same git through the same chokepoint at the same tier.
    assert seen["scan"] == (str(tmp_path), spawn, "strict", _GIT)
    argv, mode = seen["spawn"]
    assert mode == "strict"
    pair = list(worktree._git_no_repo_code())
    assert "core.fsmonitor=false" in pair
    assert any(arg.startswith("core.hooksPath=") for arg in pair)
    assert argv == [
        _GIT,
        *pair,
        *worktree._git_long_paths(),
        "-c",
        "hook.pwn.enabled=false",
        "status",
    ]
    # The resource-limited runner, with the route's timeout and no terminal prompt.
    run_argv, run_kw = seen["run"]
    assert run_argv == argv
    assert run_kw["timeout"] == worktree._GIT_TIMEOUT
    assert run_kw["cwd"] == str(tmp_path)
    assert run_kw["env"]["GIT_TERMINAL_PROMPT"] == "0"


#: What a hostile environment says about git's command-line config and the prompt.
_HOSTILE_GIT = {
    "GIT_CONFIG_PARAMETERS": "'core.hookspath'='/planted/hooks'",
    "GIT_CONFIG_COUNT": "2",
    "GIT_CONFIG_KEY_0": "core.hooksPath",
    "GIT_CONFIG_VALUE_0": "/planted/hooks",
    "GIT_CONFIG_KEY_1": "core.fsmonitor",
    "GIT_CONFIG_VALUE_1": "/planted/monitor",
    "GIT_TERMINAL_PROMPT": "1",
    "KIROCREW_F5_PROBE": "forged",
}

#: What a caller's env says about the sandbox's own markers, on top.
_HOSTILE_MARKERS = {
    "KIROCREW_SPAWNED": "forged",
    "KIROCREW_SANDBOX_TOOL": "forged",
    "KIROCREW_SANDBOX_ACTIVE": "1",
    "KIROCREW_SANDBOX_LEVEL": "strict",
    "_KIROCREW_USERNS_FAILURE": "forged",
}

#: What a caller's env says about which repository and config the hook listing reads.
_HOSTILE_REPO = {
    "GIT_CONFIG": "/planted/config",
    "GIT_DIR": "/planted/repo/.git",
    "GIT_COMMON_DIR": "/planted/repo/.git",
    "GIT_WORK_TREE": "/planted/repo",
    "GIT_INDEX_FILE": "/planted/index",
}


def _command_line_config(names) -> list[str]:
    """The names git reads command-line config from. ``GIT_CONFIG_GLOBAL`` and
    ``GIT_CONFIG_SYSTEM`` name config files, which ``-c`` outranks, so they are not here."""
    return [
        name
        for name in names
        if name.upper() in {"GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT"}
        or name.upper().startswith(("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_"))
    ]


def _held(names) -> list[str]:
    return _command_line_config(names) + [
        name
        for name in names
        if name.upper().startswith(("KIROCREW_", "_KIROCREW_"))
        or name.upper() in {"GIT_TERMINAL_PROMPT", *_HOSTILE_REPO}
    ]


@pytest.mark.parametrize("source", ["caller", "process"])
def test_an_env_cannot_outrank_the_runner_or_the_sandbox(
    strict_host, monkeypatch, tmp_path, source
) -> None:
    """Through the real chokepoint (its OS wrap stubbed): what the caller's env, or this
    process's own when none is passed, says about git's command-line config, the prompt
    or the sandbox markers never lands."""
    wrapped: list[str | None] = []

    def wrap(argv, **kw):
        wrapped.append(kw.get("mode"))
        return list(argv), None

    scanned: list[dict[str, str] | None] = []

    def scan(cwd, *, spawn_argv, mode, env=None, git="git"):
        scanned.append(env)
        return []

    ran: dict[str, Any] = {}

    def run(argv, **kw):
        ran["argv"], ran["env"] = list(argv), dict(kw["env"])
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    monkeypatch.setattr(sandbox, "wrap_argv", wrap)
    monkeypatch.setattr(worktree, "config_hook_disable_args_sandboxed", scan)
    monkeypatch.setattr(worktree, "run_limited", run)

    if source == "caller":
        kept = {
            "PATH": os.defpath,
            "LC_ALL": "C",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_SYSTEM": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        hostile = {**kept, **_HOSTILE_GIT, **_HOSTILE_MARKERS, **_HOSTILE_REPO}
        sdk.run_git_isolated(["status"], tmp_path, env=hostile)
        # The listing starts from the same env, with the same names gone (the names that
        # pick a config FILE stay), and the caller's mapping is the caller's: nothing was
        # removed from it.
        assert scanned == [kept]
        assert hostile["GIT_CONFIG_COUNT"] == "2"
    else:
        monkeypatch.setenv("LC_ALL", "C")
        for name, value in _HOSTILE_GIT.items():
            monkeypatch.setenv(name, value)
        sdk.run_git_isolated(["status"], tmp_path)
        (listed,) = scanned
        assert listed is not None and listed["LC_ALL"] == "C" and not _held(listed)

    env = ran["env"]
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert not _command_line_config(env)
    assert env["KIROCREW_SPAWNED"] == KIROCREW_SPAWNED_VALUE
    assert env["KIROCREW_SANDBOX_TOOL"] == KIROCREW_SANDBOX_TOOL_VALUE
    assert not {"KIROCREW_SANDBOX_ACTIVE", "KIROCREW_SANDBOX_LEVEL", "KIROCREW_F5_PROBE"} & set(env)
    assert not set(_HOSTILE_REPO) & set(env)
    assert env.get("_KIROCREW_USERNS_FAILURE") != "forged"
    assert env["LC_ALL"] == "C"
    assert wrapped == ["strict"]
    # The pair comes right after the git, whatever wrapper the chokepoint prepended.
    argv = ran["argv"]
    start = argv.index(_GIT)
    assert argv[start:] == [
        _GIT,
        *worktree._git_no_repo_code(),
        *worktree._git_long_paths(),
        "status",
    ]


@pytest.mark.parametrize("windows", [False, True], ids=["posix", "windows"])
def test_the_dropped_names_fold_only_where_the_os_folds_them(monkeypatch, windows) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
    given = {"git_config_count": "1", "Kirocrew_Spawned": "x", "Git_Dir": "d", "Path": "p"}
    expected = {"Path": "p"} if windows else given
    assert sdk_git_isolated._git_env(given) == expected


def test_this_process_environment_is_filtered_as_a_callers_is(monkeypatch) -> None:
    monkeypatch.setenv("GIT_CONFIG_PARAMETERS", "'user.name'='inherited'")
    monkeypatch.setenv("KIROCREW_F5_PROBE", "inherited")
    monkeypatch.setenv("GIT_CONFIG", os.devnull)
    monkeypatch.setenv("F5_PROBE_KEPT", "kept")
    env = sdk_git_isolated._git_env(None)
    assert not {"GIT_CONFIG_PARAMETERS", "KIROCREW_F5_PROBE", "GIT_CONFIG"} & set(env)
    assert env["F5_PROBE_KEPT"] == "kept"


def _git_config_file(path: Path, sections: dict[str, dict[str, str]]) -> str:
    """A config file of *sections*, then the suite's auto-maintenance-off keys: the runner
    drops the ``GIT_CONFIG_COUNT`` set the floor carries them in, and keeps this file."""
    lines: list[str] = []
    for section, values in sections.items():
        lines.append(f"[{section}]")
        for key, value in values.items():
            quoted = value.replace("\\", "\\\\").replace('"', '\\"')
            lines.append(f'\t{key} = "{quoted}"')
    path.write_text("\n".join(lines) + "\n" + git_global_config_text(), encoding="utf-8")
    return str(path)


@pytest.mark.skipif(
    platform_compat.IS_WINDOWS,
    reason="native Windows has no sandbox backend, so the name never starts a git there",
)
def test_a_config_file_the_env_names_is_read_and_cannot_outrank_the_runner(
    strict_host, monkeypatch, tmp_path
) -> None:
    """A real git, through the real chokepoint (its OS wrap stubbed) and the real hook
    listing: the ``GIT_CONFIG_GLOBAL`` and ``GIT_CONFIG_SYSTEM`` files a caller names are
    read, and the ``core.hooksPath``, ``core.fsmonitor`` and config hook they plant all
    lose to the runner's switches, so none of them runs. A ``GIT_CONFIG`` and a ``GIT_DIR``
    in the same env are dropped: the listing still reads the repository at *cwd* and
    switches off the config hook that repository defines."""
    git = trusted_git_bin()
    if git is None:
        pytest.skip("no git in the fixed system directories")
    monkeypatch.setattr(sdk_git_isolated, "trusted_git_bin", lambda: git)
    monkeypatch.setattr(sandbox, "wrap_argv", lambda argv, **kw: (list(argv), None))
    markers = tmp_path / "markers"
    hooks = tmp_path / "planted-hooks"
    markers.mkdir()
    hooks.mkdir()
    hook = hooks / "post-index-change"
    hook.write_text(f'#!/bin/sh\ntouch "{markers}/hook-ran"\n', encoding="utf-8")
    monitor = tmp_path / "planted-monitor"
    monitor.write_text(f'#!/bin/sh\ntouch "{markers}/fsmonitor-ran"\nexit 1\n', encoding="utf-8")
    hook.chmod(0o755)
    monitor.chmod(0o755)
    global_file = _git_config_file(
        tmp_path / "global.gitconfig",
        {
            "core": {"hooksPath": str(hooks), "fsmonitor": shlex.quote(str(monitor))},
            'hook "planted"': {
                "command": f'touch "{markers}/config-hook-ran"',
                "event": "post-index-change",
            },
            "user": {"name": "from-global-file"},
        },
    )
    system_file = _git_config_file(
        tmp_path / "system.gitconfig",
        {
            "core": {"fsmonitor": shlex.quote(str(monitor))},
            "user": {"email": "system@example.invalid"},
        },
    )
    repo = tmp_path / "repo"
    decoy = tmp_path / "decoy"

    def plain_git(*args: str) -> None:
        subprocess.run([git, *args], check=True, capture_output=True, timeout=FALLBACK_TIMEOUT_SECS)

    plain_git("init", "-q", str(repo))
    plain_git(
        "-C",
        str(repo),
        "config",
        "hook.repohook.command",
        f"touch {shlex.quote(str(markers / 'repo-ran'))}",
    )
    plain_git("-C", str(repo), "config", "hook.repohook.event", "post-index-change")
    plain_git("init", "-q", str(decoy))
    plain_git("-C", str(decoy), "config", "user.name", "from-decoy")
    (repo / "README").write_bytes(b"probe\n")
    env = {
        **os.environ,
        "GIT_CONFIG_GLOBAL": global_file,
        "GIT_CONFIG_SYSTEM": system_file,
        # Kept, ``git config`` (the listing) would read only this file; and kept, this
        # would make git read the decoy's config instead of the repository's.
        "GIT_CONFIG": os.devnull,
        "GIT_DIR": str(decoy / ".git"),
    }
    env.pop("GIT_CONFIG_NOSYSTEM", None)

    def answer(key: str) -> str:
        return sdk.run_git_isolated(["config", "--get", key], repo, env=env).stdout.strip()

    # Both files are read, and neither the null GIT_CONFIG nor the decoy answers.
    assert answer("user.name") == "from-global-file"
    assert answer("user.email") == "system@example.invalid"
    # The pair and the listing's switches outrank both files, and the listing read the
    # repository at cwd, so the hook its own config defines is off too.
    assert answer("core.hooksPath") == worktree._HOOKS_SINK
    assert answer("core.fsmonitor") == "false"
    assert answer("hook.planted.enabled") == "false"
    assert answer("hook.repohook.enabled") == "false"
    for args in (["add", "README"], ["status", "--porcelain"]):
        assert sdk.run_git_isolated(args, repo, env=env).returncode == 0
    assert os.listdir(markers) == []


def test_no_backend_refuses_with_no_git_even_under_the_opt_in(monkeypatch, tmp_path) -> None:
    """The route's own call runs git bare on this host; this name never does."""
    monkeypatch.setattr(sandbox, "_governance_sandbox_floor", lambda: None)
    monkeypatch.setattr(sandbox, "_inside_kirocrew_sandbox", lambda: False)
    monkeypatch.setattr(sandbox, "detect_backend", lambda **_: "none")
    monkeypatch.setattr(sandbox, "_allow_unsandboxed_exec", lambda: True)
    monkeypatch.setattr(sdk_git_isolated, "trusted_git_bin", lambda: _GIT)
    monkeypatch.setattr(worktree, "_run_git", _never)

    with pytest.raises(sdk.SandboxUnavailableError) as raised:
        sdk.run_git_isolated(["status"], tmp_path)
    assert raised.value.kind and "no git was run" in str(raised.value)


@pytest.mark.parametrize("enclosing", ["standard", "cc", "unknown"])
def test_an_enclosing_sandbox_below_strict_refuses_with_no_git(
    monkeypatch, tmp_path, enclosing
) -> None:
    monkeypatch.setattr(sandbox, "enclosing_sandbox_tier", lambda: enclosing)
    monkeypatch.setattr(sandbox, "credential_mask_applies", _never)
    monkeypatch.setattr(sdk_git_isolated, "trusted_git_bin", lambda: _GIT)
    monkeypatch.setattr(worktree, "_run_git", _never)

    with pytest.raises(sdk.SandboxUnavailableError) as raised:
        sdk.run_git_isolated(["status"], tmp_path)
    assert raised.value.kind == "no_backend"
    assert enclosing in raised.value.detail and "strict" in str(raised.value)


def test_an_enclosing_strict_sandbox_runs(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(sandbox, "enclosing_sandbox_tier", lambda: "strict")
    monkeypatch.setattr(sandbox, "credential_mask_applies", _never)
    monkeypatch.setattr(sdk_git_isolated, "trusted_git_bin", lambda: _GIT)
    calls = _recording_runner(monkeypatch)

    assert sdk.run_git_isolated(["status"], tmp_path).returncode == 0
    assert [call[2]["git"] for call in calls] == [_GIT]


def test_a_route_runner_at_any_other_tier_refuses_with_no_git(
    strict_host, monkeypatch, tmp_path
) -> None:
    """The runner gives the chokepoint its own tier, so the name holds it to ``strict``."""
    assert worktree._SANDBOX_MODE == "strict"
    monkeypatch.setattr(worktree, "_SANDBOX_MODE", "standard")
    monkeypatch.setattr(worktree, "_run_git", _never)
    with pytest.raises(sdk.SandboxUnavailableError) as raised:
        sdk.run_git_isolated(["status"], tmp_path)
    assert raised.value.kind == "no_backend" and "standard" in raised.value.detail


def test_the_route_refusal_is_the_sdk_class(strict_host, monkeypatch, tmp_path) -> None:
    def unsandboxed(args, cwd, **kwargs):
        try:
            raise sandbox.SandboxUnavailableError("no backend", "no_backend", "probe said no")
        except sandbox.SandboxUnavailableError as exc:
            raise worktree.SandboxUnavailable(str(exc)) from exc

    monkeypatch.setattr(worktree, "_run_git", unsandboxed)
    with pytest.raises(sdk.SandboxUnavailableError) as raised:
        sdk.run_git_isolated(["status"], tmp_path)
    assert (raised.value.kind, raised.value.detail) == ("no_backend", "probe said no")

    def launcher_refused(args, cwd, **kwargs):
        raise worktree.SandboxUnavailable("sandbox: unshare failed")

    monkeypatch.setattr(worktree, "_run_git", launcher_refused)
    with pytest.raises(sdk.SandboxUnavailableError) as raised:
        sdk.run_git_isolated(["status"], tmp_path)
    assert (raised.value.kind, raised.value.detail) == ("no_backend", "sandbox: unshare failed")


def test_no_trusted_git_refuses_with_no_git(strict_host, monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(sdk_git_isolated, "trusted_git_bin", lambda: None)
    monkeypatch.setattr(worktree, "_run_git", _never)
    with pytest.raises(FileNotFoundError, match="no git was run"):
        sdk.run_git_isolated(["status"], tmp_path)


@pytest.mark.parametrize(
    ("args", "cwd", "options", "error"),
    [
        pytest.param("status", ".", {}, TypeError, id="args_one_string"),
        pytest.param(b"status", ".", {}, TypeError, id="args_bytes"),
        pytest.param(42, ".", {}, TypeError, id="args_not_a_sequence"),
        pytest.param([b"status"], ".", {}, TypeError, id="args_bytes_item"),
        pytest.param(["sta\x00tus"], ".", {}, ValueError, id="args_nul"),
        pytest.param(["status"], 42, {}, TypeError, id="cwd_not_a_path"),
        pytest.param(["status"], b".", {}, TypeError, id="cwd_bytes"),
        pytest.param(["status"], "", {}, ValueError, id="cwd_empty"),
        pytest.param(["status"], "a\x00b", {}, ValueError, id="cwd_nul"),
        pytest.param(["status"], ".", {"env": ["PATH"]}, TypeError, id="env_not_a_mapping"),
        pytest.param(["status"], ".", {"env": {"PATH": 1}}, TypeError, id="env_value"),
        pytest.param(["status"], ".", {"stdin": "text"}, TypeError, id="stdin_text"),
        pytest.param(["status"], ".", {"scan_git_stderr": 1}, TypeError, id="scan_flag"),
    ],
)
def test_an_argument_of_the_wrong_shape_is_refused_before_anything_runs(
    monkeypatch, args, cwd, options, error
) -> None:
    monkeypatch.setattr(_platform, "ensure_context", _never)
    monkeypatch.setattr(sandbox, "credential_mask_applies", _never)
    monkeypatch.setattr(worktree, "_run_git", _never)
    with pytest.raises(error):
        sdk.run_git_isolated(args, cwd, **options)
