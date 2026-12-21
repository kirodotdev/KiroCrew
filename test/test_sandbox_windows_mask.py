"""The Windows harness mask: Codex, OpenCode, Copilot CLI, Pi, Strands and goose behind a mask.

Native Windows has no sandbox backend, so an enforced harness was refused there. Six
harnesses now start through ``kiro_crew.sandbox_windows_launcher``: a standard user at
Low integrity, with the credential mask labelled unreadable from below Medium. These
tests pin the launcher's plan and label rules, the predicate every surface reads, the
one function every child of such a harness is wrapped by, and, on a Windows host, the
launcher itself against a planted secret.

``conftest._windows_harness_mask_absent`` exempts this module, so the verdict here is
the one each test sets.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import dataclasses
import inspect
import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import platform_compat, sandbox, sandbox_run_dir, sandbox_spawn, sandbox_windows
from kiro_crew import sandbox_windows_launcher as launcher
from kiro_crew.acp import launch as launch_mod
from kiro_crew.acp.harness import harness_for, process_adapter_for
from kiro_crew.acp.harness.base import SpawnPlan
from kiro_crew.agent_sdk import tool_gate as gate
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_CODEX,
    ACP_BACKEND_COPILOT,
    ACP_BACKEND_GOOSE,
    ACP_BACKEND_KIRO,
    ACP_BACKEND_OPENCODE,
    ACP_BACKEND_PI,
    ACP_BACKEND_STRANDS,
)
from kiro_crew.mcp_gateway import session_confinement
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.links import make_dir_link
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

MASKED = sorted(gate.WINDOWS_MASK_STATE_FOLDERS)
ON_WINDOWS = sys.platform == "win32"


def _host(monkeypatch: pytest.MonkeyPatch, *, windows: bool, verdict: str | None) -> None:
    """A host with no sandbox backend, and the Windows mask answering *verdict*."""
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
    monkeypatch.setattr(sandbox, "_governance_sandbox_floor", lambda: None)
    monkeypatch.setattr(sandbox, "detect_backend", lambda **_: "none")
    monkeypatch.setattr(sandbox, "_inside_kirocrew_sandbox", lambda: False)
    monkeypatch.setattr(sandbox, "_allow_unsandboxed_exec", lambda: False)
    monkeypatch.setattr(sandbox_windows, "mask_refusal", lambda mode: verdict)


# ── Which harnesses, and the predicate every surface reads ──


def test_the_masked_harnesses_are_the_ones_driven_live() -> None:
    assert MASKED == sorted(
        [
            ACP_BACKEND_CODEX,
            ACP_BACKEND_COPILOT,
            ACP_BACKEND_GOOSE,
            ACP_BACKEND_OPENCODE,
            ACP_BACKEND_PI,
            ACP_BACKEND_STRANDS,
        ]
    )
    assert all(gate.is_enforced(backend) for backend in MASKED)


@pytest.mark.parametrize("backend", MASKED)
def test_a_masked_harness_is_admitted_where_the_mask_applies(monkeypatch, backend) -> None:
    _host(monkeypatch, windows=True, verdict="")
    assert gate.sandbox_floor_refusal(backend, "auto") == ""
    gate.enforce_sandbox_floor(backend, "auto")


@pytest.mark.parametrize("backend", MASKED)
def test_a_host_that_cannot_mask_refuses_with_its_reason(monkeypatch, backend) -> None:
    _host(monkeypatch, windows=True, verdict="the volume keeps no access lists")
    refusal = gate.sandbox_floor_refusal(backend, "auto")
    assert refusal == (
        f"{gate.label_for(backend)} cannot start on this Windows host: "
        "the volume keeps no access lists."
    )
    with pytest.raises(gate.ToolGateUnroutable, match="cannot start on this Windows host"):
        gate.enforce_sandbox_floor(backend, "auto")


def test_an_enforced_harness_off_the_list_keeps_the_refusal(monkeypatch) -> None:
    """Membership is the claim of a live run: pi made none, whatever the host can do."""
    _host(monkeypatch, windows=True, verdict="")
    refusal = gate.sandbox_floor_refusal(ACP_BACKEND_PI, "auto")
    assert "cannot run on native Windows" in refusal
    assert gate.windows_mask_state(ACP_BACKEND_PI, "auto") is None


@pytest.mark.parametrize(
    "backend,verdict,cause",
    [
        (ACP_BACKEND_OPENCODE, "", ""),
        (ACP_BACKEND_OPENCODE, "the volume keeps no access lists", "host"),
        (ACP_BACKEND_PI, "", "platform"),
    ],
)
def test_the_harness_row_names_native_windows_only_where_no_mask_runs_the_harness(
    monkeypatch, backend, verdict, cause
) -> None:
    from kiro_crew.dashboard.handlers import acp_backend_status

    _host(monkeypatch, windows=True, verdict=verdict)
    assert acp_backend_status._sandbox_refusal(backend) == cause


def test_the_mask_is_not_asked_off_windows(monkeypatch) -> None:
    _host(monkeypatch, windows=False, verdict="")
    assert "native Windows" not in gate.sandbox_floor_refusal(ACP_BACKEND_CODEX, "auto")
    assert gate.sandbox_floor_refusal(ACP_BACKEND_CODEX, "auto") != ""
    assert gate.windows_mask_state(ACP_BACKEND_CODEX, "auto") is None


def test_kiro_cli_is_untouched(monkeypatch) -> None:
    _host(monkeypatch, windows=True, verdict="")
    assert gate.sandbox_floor_refusal(ACP_BACKEND_KIRO, "off") == ""
    assert gate.windows_mask_state(ACP_BACKEND_KIRO, "auto") is None


def test_the_backend_question_is_not_changed(monkeypatch) -> None:
    """The mask is not a backend: what every other spawn asks still answers no."""
    _host(monkeypatch, windows=True, verdict="")
    assert sandbox.credential_mask_applies("auto") is False


@pytest.mark.parametrize(
    "verdict,masked",
    [("", True), ("no lower level left", False), (None, False)],
)
def test_the_state_recipes_are_handed_out_only_when_the_mask_masks(
    monkeypatch, verdict, masked
) -> None:
    _host(monkeypatch, windows=True, verdict=verdict)
    state = gate.windows_mask_state(ACP_BACKEND_CODEX, "auto")
    assert (state == gate.WINDOWS_MASK_STATE_FOLDERS[ACP_BACKEND_CODEX]) is masked


def test_a_backend_that_masks_keeps_the_job(monkeypatch) -> None:
    """Where a sandbox backend applies the mask, the launcher is not used as well."""
    _host(monkeypatch, windows=True, verdict="")
    monkeypatch.setattr(sandbox, "credential_mask_applies", lambda mode: True)
    assert gate.windows_mask_state(ACP_BACKEND_CODEX, "auto") is None


def test_the_program_folder_is_left_unlabelled(tmp_path) -> None:
    """Only the Browser Harness prefix: ``browser-engine`` is a retired marker of the
    earlier browser integration, masked like the session material beside it."""
    kept = (
        str(tmp_path / "data" / ".vault"),
        str(tmp_path / "data" / "browser-engine"),
        str(tmp_path / "home" / ".aws"),
    )
    program = str(tmp_path / "data" / "browser-harness")
    assert gate.windows_mask_hidden((program, *kept)) == kept


def test_other_state_is_every_masked_harness_but_this_one() -> None:
    other = gate.windows_mask_other_state(ACP_BACKEND_CODEX)
    assert not any(recipe in other for recipe in gate.WINDOWS_MASK_STATE_FOLDERS[ACP_BACKEND_CODEX])
    for backend in (
        ACP_BACKEND_COPILOT,
        ACP_BACKEND_GOOSE,
        ACP_BACKEND_OPENCODE,
        ACP_BACKEND_PI,
        ACP_BACKEND_STRANDS,
    ):
        assert all(recipe in other for recipe in gate.WINDOWS_MASK_STATE_FOLDERS[backend])


def test_a_harness_is_exposed_its_own_files_and_no_other_harness_s(monkeypatch, tmp_path) -> None:
    """``~/.aws/config`` is Codex's on every platform. An OpenCode or Copilot CLI session
    must not read it because Codex exists; a live Codex session's files stay readable
    through its plan instead."""
    monkeypatch.setattr(os.path, "expanduser", lambda path: str(tmp_path))
    hidden = (str(tmp_path / ".aws"), str(tmp_path / ".ssh"), str(tmp_path / "stage"))
    inside = str(tmp_path / "stage" / "mcp.json")
    outside = str(tmp_path / "elsewhere" / "mcp.json")
    aws_config = str(tmp_path / ".aws" / "config")
    assert ".aws/config" in gate.ADAPTER_EXPOSED_CREDENTIAL_LEAVES[ACP_BACKEND_CODEX]
    assert aws_config in gate.windows_mask_expose_files(ACP_BACKEND_CODEX, hidden)
    for backend in (ACP_BACKEND_COPILOT, ACP_BACKEND_OPENCODE):
        files = gate.windows_mask_expose_files(backend, hidden, (inside, outside))
        assert aws_config not in files
        assert str(tmp_path / ".ssh" / "known_hosts") in files
        assert inside in files and outside not in files


# ── One entry point for every child of the harness ──


def _wrap_recorder() -> tuple[list, object]:
    calls: list = []

    async def wrap(argv, **options):
        calls.append((list(argv), options))
        return ["wrapped", *argv], "cleanup"

    return calls, wrap


def test_every_other_spawn_reaches_the_wrap_unchanged(monkeypatch) -> None:
    _host(monkeypatch, windows=False, verdict="")
    calls, wrap = _wrap_recorder()
    result = asyncio.run(
        launch_mod.wrap_harness_child(
            wrap,
            ACP_BACKEND_CODEX,
            ["codex", "--version"],
            mode="auto",
            write=("w",),
            grant=("g",),
            project="p",
            extra_hidden_dirs=("h",),
            strip_python_env=True,
        )
    )
    assert result == (["wrapped", "codex", "--version"], "cleanup")
    assert calls == [
        (
            ["codex", "--version"],
            {"mode": "auto", "extra_hidden_dirs": ("h",), "strip_python_env": True},
        )
    ]


@pytest.mark.parametrize("backend", [ACP_BACKEND_PI, ACP_BACKEND_KIRO])
def test_a_harness_off_the_list_is_never_sent_to_the_launcher(monkeypatch, backend) -> None:
    _host(monkeypatch, windows=True, verdict="")
    monkeypatch.setattr(sandbox_windows, "mask_argv", lambda *a, **k: pytest.fail("launcher used"))
    calls, wrap = _wrap_recorder()
    asyncio.run(
        launch_mod.wrap_harness_child(wrap, backend, ["x"], mode="auto", extra_hidden_dirs=("h",))
    )
    assert len(calls) == 1


def test_a_masked_harness_child_is_started_through_the_launcher(monkeypatch, tmp_path) -> None:
    _host(monkeypatch, windows=True, verdict="")
    monkeypatch.setattr(os.path, "expanduser", lambda path: str(tmp_path))
    seen: dict = {}

    def mask_argv(argv, **options):
        seen.update(options, argv=list(argv))
        return ["launcher", *argv], "plan.json"

    monkeypatch.setattr(sandbox_windows, "mask_argv", mask_argv)
    calls, wrap = _wrap_recorder()
    hidden = (
        str(tmp_path / ".aws"),
        str(tmp_path / "data" / "browser-harness"),
        # Strands loads its gate from here at Low; a persisted label would stop it.
        str(tmp_path / "data" / "pi-gate"),
    )
    result = asyncio.run(
        launch_mod.wrap_harness_child(
            wrap,
            ACP_BACKEND_COPILOT,
            ["copilot", "--acp"],
            mode="auto",
            write=("proj", "scratch"),
            grant=("scratch",),
            project="proj",
            extra_hidden_dirs=hidden,
            extra_expose_files=(str(tmp_path / ".aws" / "sso.json"),),
        )
    )
    assert result == (["launcher", "copilot", "--acp"], "plan.json")
    assert calls == [], "a masked child also went through the unmasked wrap"
    assert seen["argv"] == ["copilot", "--acp"]
    assert seen["hidden"] == (str(tmp_path / ".aws"),)
    assert str(tmp_path / ".aws" / "sso.json") in seen["expose"]
    assert seen["state"] == gate.WINDOWS_MASK_STATE_FOLDERS[ACP_BACKEND_COPILOT]
    assert seen["other_state"] == gate.windows_mask_other_state(ACP_BACKEND_COPILOT)
    assert (seen["write"], seen["grant"], seen["project"]) == (
        ("proj", "scratch"),
        ("scratch",),
        "proj",
    )


def test_a_masked_child_with_no_hidden_path_does_not_fall_back_to_the_plain_wrap(
    monkeypatch, tmp_path
) -> None:
    """The plain wrap masks nothing on Windows; the launcher refuses an empty hide list."""
    _host(monkeypatch, windows=True, verdict="")
    monkeypatch.setattr(sandbox_windows, "_ensure_run_dir", lambda: str(tmp_path))
    monkeypatch.setattr(sandbox_windows, "config_dir", lambda: tmp_path / "data")
    calls, wrap = _wrap_recorder()
    argv, plan_path = asyncio.run(
        launch_mod.wrap_harness_child(wrap, ACP_BACKEND_CODEX, ["codex", "--version"], mode="auto")
    )
    assert calls == []
    assert argv[3] == str(Path(launcher.__file__).resolve())
    with pytest.raises(launcher.Refusal, match="hides nothing"):
        launcher.load_plan(plan_path)


def test_the_session_child_names_its_folders_from_what_the_launch_tail_hands_over(
    monkeypatch,
) -> None:
    _host(monkeypatch, windows=True, verdict="")
    seen: dict = {}

    def mask_argv(argv, **options):
        seen.update(options)
        return ["launcher", *argv], "plan.json"

    monkeypatch.setattr(sandbox_windows, "mask_argv", mask_argv)
    calls, wrap = _wrap_recorder()
    asyncio.run(
        launch_mod.wrap_harness_session(
            ACP_BACKEND_OPENCODE,
            wrap,
            ["opencode", "acp"],
            mode="auto",
            project_folder="proj",
            extra_private_dirs=("scratch",),
            extra_hidden_dirs=("h",),
        )
    )
    assert calls == []
    assert (seen["write"], seen["grant"], seen["project"]) == (
        ("proj", "scratch"),
        ("scratch",),
        "proj",
    )


@pytest.mark.parametrize("backend", MASKED)
def test_every_masked_adapter_sends_its_session_child_through_the_mask(backend) -> None:
    """The mask is applied by the adapter's own ``SpawnPlan.wrap_child``, so an adapter
    that hides credential homes and leaves the hook out would start its session with
    no mask on Windows. Read off the source: building a plan needs a live host."""
    adapter = process_adapter_for(backend) or harness_for(backend)
    tree = ast.parse(inspect.getsource(inspect.getmodule(type(adapter))))
    plans = [
        {keyword.arg: ast.unparse(keyword.value) for keyword in node.keywords}
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and ast.unparse(node.func) == "SpawnPlan"
    ]
    masking = [plan for plan in plans if "extra_hidden_dirs" in plan]
    assert masking, "the adapter builds no plan that hides anything"
    for plan in masking:
        assert plan.get("wrap_child", "").startswith(
            "functools.partial(launch_mod.wrap_harness_session, "
        )


def test_every_other_host_hands_the_wrap_what_it_was_given() -> None:
    """Kiro CLI and every host off the list reach the sandbox wrap through the default:
    the wrap's own awaitable comes straight back, with nothing added before it."""
    answer = object()
    calls: list = []

    def wrap(argv, **options):
        calls.append((argv, options))
        return answer

    request = {field.name: field.default for field in dataclasses.fields(launch_mod.LaunchRequest)}
    for wrap_child in (SpawnPlan(argv=[]).wrap_child, request["wrap_child"]):
        assert wrap_child(wrap, ["kiro-cli"], mode="auto", is_kiro_cli=True) is answer
    assert calls == [(["kiro-cli"], {"mode": "auto", "is_kiro_cli": True})] * 2


def test_a_start_cancelled_while_its_plan_is_written_leaves_no_plan(monkeypatch, tmp_path) -> None:
    """Every launcher reads the exposed files of every plan in the run folder. A plan
    whose start was cancelled has no child, so left behind it would keep its files
    readable to the other masked harnesses for as long as the gateway runs."""
    _host(monkeypatch, windows=True, verdict="")
    plan = tmp_path / "cancelled-plan.json"
    finish = threading.Event()
    calls, wrap = _wrap_recorder()

    async def cancelled_start() -> None:
        loop = asyncio.get_running_loop()
        writing = asyncio.Event()

        def mask_argv(argv, **options):
            loop.call_soon_threadsafe(writing.set)
            assert finish.wait(FALLBACK_TIMEOUT_SECS)
            plan.write_text("{}", encoding="utf-8")
            return ["launcher", *argv], str(plan)

        monkeypatch.setattr(sandbox_windows, "mask_argv", mask_argv)
        start = asyncio.ensure_future(
            launch_mod.wrap_harness_child(wrap, ACP_BACKEND_CODEX, ["codex"], mode="auto")
        )
        await asyncio.wait_for(writing.wait(), FALLBACK_TIMEOUT_SECS)
        start.cancel()
        finish.set()
        with pytest.raises(asyncio.CancelledError):
            await start

    asyncio.run(cancelled_start())
    assert not plan.exists() and calls == []


def test_a_masked_session_runs_its_mcp_servers_per_chat(monkeypatch) -> None:
    """A Low-integrity child cannot open the gateway's owner-only pipe."""
    _host(monkeypatch, windows=True, verdict="")
    monkeypatch.setattr(sandbox_spawn, "credential_mask_applies", lambda mode: False)
    assert session_confinement.uses_shared_backends(ACP_BACKEND_CODEX, "auto") is False
    assert session_confinement.uses_shared_backends(ACP_BACKEND_PI, "auto") is True
    assert session_confinement.uses_shared_backends(ACP_BACKEND_KIRO, "auto") is True


# ── The plan the gateway writes ──


def test_mask_argv_writes_a_plan_the_launcher_accepts(monkeypatch, tmp_path) -> None:
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    monkeypatch.setattr(sandbox_windows, "_ensure_run_dir", lambda: str(run_dir))
    monkeypatch.setattr(sandbox_windows, "config_dir", lambda: tmp_path / "data")
    hidden = [str(tmp_path / "home" / ".aws"), "relative-is-dropped"]
    argv, plan_path = sandbox_windows.mask_argv(
        ["codex-acp", "--flag"],
        mode="auto",
        hidden=hidden,
        expose=[str(tmp_path / "home" / ".aws" / "config")],
        state=gate.WINDOWS_MASK_STATE_FOLDERS[ACP_BACKEND_CODEX],
        other_state=gate.windows_mask_other_state(ACP_BACKEND_CODEX),
        write=[str(tmp_path / "proj")],
        grant=[],
        project=str(tmp_path / "proj"),
    )
    assert argv[:3] == [sys.executable, "-I", "-S"]
    assert argv[3] == str(Path(launcher.__file__).resolve())
    assert argv[4] == plan_path and argv[5:] == ["codex-acp", "--flag"]
    name = os.path.basename(plan_path)
    assert name.startswith(f"kirocrew_sandbox_{os.getpid()}_")
    assert any(
        name.startswith(prefix) and name.endswith(suffixes)
        for prefix, suffixes in sandbox_run_dir._RUN_DIR_ARTIFACTS.items()
    ), "the run-directory sweep would not reclaim the plan"
    plan = launcher.load_plan(plan_path)
    assert plan["hide"] == [os.path.realpath(hidden[0])]
    assert plan["project"] == os.path.realpath(str(tmp_path / "proj"))
    assert plan["data_home"] == os.path.realpath(str(tmp_path / "data"))
    assert os.path.realpath(os.path.dirname(launcher.__file__)) in plan["program"]
    assert os.path.realpath(sys.prefix) in plan["program"]
    # The unlabelled data-home leaves hold programs: a write folder in one is refused,
    # under the active data home and under every known spelling of it.
    data = os.path.realpath(str(tmp_path / "data"))
    home = plan["home"]
    for leaf in gate.WINDOWS_MASK_UNHIDDEN_LEAVES:
        assert os.path.join(data, leaf) in plan["program"]
        for prefix in (".kiro/crew", ".kirocrew"):
            assert os.path.realpath(os.path.join(home, prefix, leaf)) in plan["program"]
    venv = os.path.join(data, "pi-gate", "strands", ".venv")
    assert "Kiro Crew program" in launcher.project_refusal(
        venv, plan["home"], plan["data_home"], program=plan["program"]
    )
    assert plan["set_env"]["KIROCREW_SANDBOX_ACTIVE"] == "1"


def _mask_plan(monkeypatch, tmp_path) -> dict:
    """The plan ``mask_argv`` writes for the launcher, which reads nothing else."""
    run_dir = tmp_path / "run"
    run_dir.mkdir(exist_ok=True)
    monkeypatch.setattr(sandbox_windows, "_ensure_run_dir", lambda: str(run_dir))
    monkeypatch.setattr(sandbox_windows, "config_dir", lambda: tmp_path / "data")
    _argv, plan_path = sandbox_windows.mask_argv(
        ["codex"], mode="auto", hidden=[str(tmp_path / "home" / ".aws")], state=()
    )
    return launcher.load_plan(plan_path)


def test_an_unpacked_update_is_the_program_too(monkeypatch, tmp_path) -> None:
    """What waits in ``.0`` to ``.9`` of the desktop install runs after the next restart,
    so the plan names those folders and no session gets one as its project folder."""
    from kiro_crew.platform import desktop_installer_update as desktop

    install = tmp_path / "Programs" / "App"
    monkeypatch.setattr(desktop, "install_dir", lambda start=None: install)
    plan = _mask_plan(monkeypatch, tmp_path)
    folders = [os.path.realpath(install / f".{n}") for n in range(10)]
    assert [path for path in plan["program"] if path in folders] == folders

    def refusal(folder: Path) -> str:
        return launcher.project_refusal(
            str(folder), plan["home"], plan["data_home"], program=plan["program"]
        )

    for folder in (install / ".3", install / ".9" / "resources" / "backend-dist"):
        assert "Kiro Crew program" in refusal(folder)
    assert not refusal(tmp_path / "Programs" / "Other")

    monkeypatch.setattr(desktop, "install_dir", lambda start=None: None)
    program = _mask_plan(monkeypatch, tmp_path)["program"]
    assert not set(program) & set(folders), "not a desktop install"


def test_a_plan_that_cannot_be_written_is_not_left_half_written(monkeypatch, tmp_path) -> None:
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    monkeypatch.setattr(sandbox_windows, "_ensure_run_dir", lambda: str(run_dir))
    monkeypatch.setattr(sandbox_windows, "config_dir", lambda: tmp_path / "data")

    def full_disk(*_args, **_kwargs):
        raise OSError(28, "no space")

    monkeypatch.setattr(sandbox_windows.json, "dump", full_disk)
    with pytest.raises(OSError, match="no space"):
        sandbox_windows.mask_argv(["codex"], mode="auto", hidden=[str(tmp_path / ".aws")], state=())
    assert list(run_dir.iterdir()) == []


def test_the_host_verdict_names_what_stops_the_mask(monkeypatch) -> None:
    """On Windows: the tier first, then a gateway that is itself sandboxed, then the host."""
    monkeypatch.setattr(sandbox_windows, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(sandbox_windows, "effective_sandbox_mode", lambda mode: mode)
    monkeypatch.setattr(sandbox_windows, "_inside_kirocrew_sandbox", lambda: True)
    monkeypatch.setattr(sandbox_windows, "_host_refusal", lambda: "the host says no")
    assert "agent.sandbox is 'off'" in sandbox_windows.mask_refusal("off")
    assert "inside a Kiro Crew sandbox" in sandbox_windows.mask_refusal("auto")
    monkeypatch.setattr(sandbox_windows, "_inside_kirocrew_sandbox", lambda: False)
    assert sandbox_windows.mask_refusal("auto") == "the host says no"


def _plan(tmp_path: Path, **over: object) -> str:
    body: dict = {
        "version": launcher.PLAN_VERSION,
        "hide": [str(tmp_path / "home" / ".aws")],
        "expose": [],
        "write": [],
        "grant": [],
        "state": [],
        "other_state": [],
        "project": "",
        "home": str(tmp_path / "home"),
        "data_home": str(tmp_path / "data"),
        "set_env": {},
    }
    body.update(over)
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(body), encoding="utf-8")
    return str(path)


@pytest.mark.parametrize(
    "over",
    [
        {"version": 2},
        {"hide": []},
        {"hide": ["relative"]},
        {"write": ["relative"]},
        {"program": ["relative"]},
        {"ceiling": ["relative"]},
        {"kiro_cli": ["relative"]},
        {"kiro_home": ["relative"]},
        {"home": "relative"},
        {"project": "relative"},
        {"state": [{"env": "X", "home": ["..", "up"], "leaf": ""}]},
        {"state": [{"env": "X", "home": ["a"], "leaf": "b/c"}]},
        {"set_env": {"A": 1}},
    ],
    ids=lambda over: next(iter(over)),
)
def test_a_plan_the_launcher_cannot_read_exactly_is_refused(tmp_path, over) -> None:
    with pytest.raises(launcher.Refusal):
        launcher.load_plan(_plan(tmp_path, **over))


def test_a_missing_plan_is_refused(tmp_path) -> None:
    with pytest.raises(launcher.Refusal):
        launcher.load_plan(str(tmp_path / "absent.json"))


def test_state_folders_follow_the_harness_own_variables(tmp_path) -> None:
    home = str(tmp_path / "home")
    moved = str(tmp_path / "moved")
    recipes = [
        {"env": "CODEX_HOME", "home": [".codex"], "leaf": ""},
        {"env": "CODEX_SQLITE_HOME", "home": None, "leaf": ""},
        {"env": "XDG_DATA_HOME", "home": [".local", "share"], "leaf": "opencode"},
        {"env": "XDG_CACHE_HOME", "home": [".cache"], "leaf": "opencode"},
    ]
    environ = {"CODEX_HOME": moved, "XDG_CACHE_HOME": "not-absolute"}
    assert launcher.state_folders(recipes, environ, home) == [
        moved,
        os.path.join(home, ".local", "share", "opencode"),
        os.path.join(home, ".cache", "opencode"),
    ]


def test_strands_state_is_the_strands_home(tmp_path) -> None:
    home = str(tmp_path / "home")
    recipes = gate.WINDOWS_MASK_STATE_FOLDERS[ACP_BACKEND_STRANDS]
    assert launcher.state_folders(recipes, {"USERPROFILE": home}, home) == [
        os.path.join(home, ".strands")
    ]


def test_pi_state_is_its_agent_folder_its_session_folder_and_pi_acp(tmp_path) -> None:
    home = str(tmp_path / "home")
    moved = str(tmp_path / "moved")
    sessions = str(tmp_path / "sessions")
    recipes = gate.WINDOWS_MASK_STATE_FOLDERS[ACP_BACKEND_PI]
    assert all(launcher._is_recipe(dict(recipe)) for recipe in recipes)
    assert launcher.state_folders(recipes, {}, home) == [
        os.path.join(home, ".pi", "agent"),
        os.path.join(home, ".pi", "pi-acp"),
    ]
    environ = {"PI_CODING_AGENT_DIR": moved, "PI_CODING_AGENT_SESSION_DIR": sessions}
    assert launcher.state_folders(recipes, environ, home) == [
        moved,
        sessions,
        os.path.join(home, ".pi", "pi-acp"),
    ]


def test_a_project_that_is_or_holds_a_protected_folder_is_refused(tmp_path) -> None:
    home = str(tmp_path / "users" / "me")
    data = str(tmp_path / "users" / "me" / ".kiro" / "crew")
    root = os.path.splitdrive(home)[0] + os.sep
    assert "user folder" in launcher.project_refusal(home, home, data)
    assert "user folder" in launcher.project_refusal(str(tmp_path / "users"), home, data)
    assert "data folder" in launcher.project_refusal(data, home, data)
    assert "drive root" in launcher.project_refusal(root, home, data)
    assert launcher.project_refusal(os.path.join(home, "work"), home, data) == ""
    assert launcher.project_refusal("", home, data) == ""
    # A sibling that only shares a prefix is not inside.
    assert not launcher.is_under(home + "-other", home)


def test_a_folder_that_holds_or_sits_in_the_gateway_program_is_refused(
    monkeypatch, tmp_path
) -> None:
    """The launcher and the gateway run above Low integrity from their own folders. A
    harness that could write one of them would run its own code outside the mask at the
    next start, so no folder it is given may hold one or sit in one: a checkout the
    gateway is installed from, or a project with the gateway's environment inside it."""
    home, data = str(tmp_path / "home"), str(tmp_path / "data")
    checkout = tmp_path / "home" / "checkout"
    program = [str(checkout / "src" / "kiro_crew"), str(checkout / ".venv")]
    for folder in (checkout, checkout / "src", checkout / ".venv" / "Lib" / "site-packages"):
        assert "Kiro Crew program" in launcher.project_refusal(
            str(folder), home, data, program=program
        )
    worktree = str(tmp_path / "home" / "worktree")
    assert launcher.project_refusal(worktree, home, data, program=program) == ""
    # The launcher's own folder and its interpreter's count whatever the plan says.
    own = os.path.realpath(os.path.dirname(launcher.__file__))
    assert own in launcher.program_folders({})
    assert os.path.realpath(os.path.dirname(sys.executable)) in launcher.program_folders({})
    # At the start, before anything is labelled: the project, then every write folder.
    for over in ({"project": own}, {"write": [os.path.dirname(own)]}):
        mask, written, _home = _keeper(monkeypatch, tmp_path, refuse=set(), **over)
        with pytest.raises(launcher.Refusal, match="Kiro Crew program"):
            mask.apply(b"user")
        assert written == []
        shutil.rmtree(tmp_path / "home")


# ── Labels and access lists ──


def test_a_label_round_trips_and_an_inherit_only_entry_is_not_this_object() -> None:
    rules, level = launcher.HIDE
    raw = launcher.label_acl(rules, level, launcher._INHERIT_CHILDREN)
    assert launcher.parse_label(raw) == (rules, level, launcher._INHERIT_CHILDREN)
    inherit_only = launcher.label_acl(rules, level, launcher.INHERIT_ONLY_ACE)
    assert launcher.parse_label(inherit_only) is None
    assert launcher.parse_label(b"") is None
    assert launcher.parse_label(raw[:-2]) is None, "a truncated list was read as a label"


def test_a_folder_label_must_reach_what_is_created_in_it() -> None:
    rules, level = launcher.HIDE
    assert launcher.label_matches((rules, level, 0), launcher.HIDE, False)
    assert not launcher.label_matches((rules, level, 0), launcher.HIDE, True)
    assert launcher.label_matches((rules, level, launcher._INHERIT_CHILDREN), launcher.HIDE, True)
    assert not launcher.label_matches((rules, level, 0), launcher.EXPOSE, False)
    assert not launcher.label_matches(None, launcher.HIDE, False)


def test_exposure_is_read_from_the_plans_never_from_a_label(tmp_path) -> None:
    """An ordinary Medium label is one any tool can leave on a credential, so it
    exempts nothing: only a file some live plan in the run folder exposes stays
    readable."""
    run = tmp_path / "run"
    run.mkdir()
    mine, theirs = str(tmp_path / "a.json"), str(tmp_path / "b.json")
    for name, expose in (("1_a", [mine]), ("2_b", [theirs]), ("3_c", ["relative"])):
        (run / f"{launcher.PLAN_PREFIX}{name}{launcher.PLAN_SUFFIX}").write_text(
            json.dumps({"expose": expose}), encoding="utf-8"
        )
    (run / f"{launcher.PLAN_PREFIX}4_d{launcher.PLAN_SUFFIX}").write_text("{", encoding="utf-8")
    (run / "other.json").write_text(json.dumps({"expose": [str(tmp_path / "x")]}), "utf-8")
    assert launcher.exposed_by_plans(str(run)) == {mine, theirs}
    assert launcher.exposed_by_plans(str(tmp_path / "absent")) == set()
    assert launcher.PLAN_PREFIX == sandbox_run_dir._SANDBOX_ARTIFACT_PREFIX
    assert launcher.PLAN_SUFFIX == sandbox_run_dir._WINDOWS_MASK_PLAN_SUFFIX


def test_an_access_list_round_trips_and_a_user_grant_is_found() -> None:
    user, other = launcher._SYSTEM, launcher._ADMINISTRATORS
    aces = [
        (launcher.ACCESS_ALLOWED_ACE_TYPE, launcher._INHERIT_CHILDREN, 0x1F01FF, other),
        (launcher.ACCESS_ALLOWED_ACE_TYPE, launcher.INHERIT_ONLY_ACE, 0x1F01FF, user),
    ]
    assert launcher.parse_dacl(launcher.build_dacl(aces)) == aces
    assert not launcher.grants_user(aces, user), "an inherit-only entry lets nobody in here"
    assert launcher.grants_user(aces, other)


def test_the_plan_environment_wins_whatever_the_case() -> None:
    env = launcher.child_environment(
        {"set_env": {"KIROCREW_SANDBOX_ACTIVE": "1"}},
        {"kirocrew_sandbox_active": "0", "PATH": "p"},
    )
    assert env == {"KIROCREW_SANDBOX_ACTIVE": "1", "PATH": "p"}


# ── The keeper ──


class _Labels(list):
    """The label writes a mask made, as paths under the test folder, in order.

    ``wanted`` keeps the last label asked for on each.
    """

    def __init__(self) -> None:
        super().__init__()
        self.wanted: dict[str, tuple] = {}


class _Clock:
    """The keeper's clock, moved by the test alone: no verdict depends on how fast it ran."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _keeper(monkeypatch, tmp_path, refuse: set[str], **plan_over: object):
    """A mask over ``tmp_path/home`` whose label writes are recorded, not made.

    Its plan sits in ``tmp_path/data/run`` and its clock (``mask._clock``) stands still.
    """
    written = _Labels()

    def write_label(_advapi32, path, wanted, is_dir):
        if os.path.basename(path) in refuse:
            raise OSError(5, "busy")
        rel = os.path.relpath(path, tmp_path).replace(os.sep, "/")
        if written.wanted.get(rel) == tuple(wanted):
            return False  # Already right: read, not written.
        written.append(rel)
        written.wanted[rel] = tuple(wanted)
        return True

    def open_entry(_kernel32, path):
        # The stand-in handle is the path: these tests pin which entries are labelled.
        if not os.path.lexists(path):
            raise OSError(2, "absent")
        # A junction is a link too, and the one an unprivileged Windows account can make.
        if os.path.islink(path) or os.path.isjunction(path):
            return None
        return path, os.path.isdir(path)

    monkeypatch.setattr(launcher, "open_entry", open_entry)
    monkeypatch.setattr(launcher, "close_entry", lambda _kernel32, handle: None)
    monkeypatch.setattr(launcher, "final_path", lambda _kernel32, handle: handle)
    monkeypatch.setattr(launcher, "link_count", lambda _kernel32, handle: os.stat(handle).st_nlink)
    monkeypatch.setattr(launcher, "write_label", write_label)
    monkeypatch.setattr(launcher, "read_label", lambda _advapi32, handle: None)
    home = tmp_path / "home"
    (home / ".aws" / "sso").mkdir(parents=True)
    (home / ".aws" / "credentials").write_text("x", encoding="utf-8")
    hide = [str(home / ".aws"), str(home / ".netrc")]
    plan = launcher.load_plan(_plan(tmp_path, **{"hide": hide, "home": str(home), **plan_over}))
    own = (
        tmp_path / "data" / "run" / f"{launcher.PLAN_PREFIX}{os.getpid()}_own{launcher.PLAN_SUFFIX}"
    )
    return launcher.Mask(plan, None, None, {}, str(own), _Clock()), written, home


def test_a_file_another_live_plan_exposes_stays_readable(monkeypatch, tmp_path) -> None:
    """Session B's hand-off file sits in a folder session A hides. A reads B's plan
    on every tick, so it labels that one file readable and everything beside it hidden."""
    mask, written, home = _keeper(monkeypatch, tmp_path, refuse=set())
    theirs = home / ".aws" / "sso" / "handoff.json"
    theirs.write_text("x", encoding="utf-8")
    assert mask.keep() is False
    assert written.wanted["home/.aws/sso/handoff.json"] == launcher.HIDE
    run = tmp_path / "data" / "run"
    run.mkdir(parents=True)
    (run / f"{launcher.PLAN_PREFIX}9_b{launcher.PLAN_SUFFIX}").write_text(
        json.dumps({"expose": [str(theirs)]}), encoding="utf-8"
    )
    assert mask.keep() is False, "a plan that appeared must be read on the next tick"
    assert written.wanted["home/.aws/sso/handoff.json"] == launcher.EXPOSE
    assert written.wanted["home/.aws/credentials"] == launcher.HIDE


def test_a_spared_file_another_session_hid_is_readable_at_start_and_on_every_tick(
    monkeypatch, tmp_path
) -> None:
    """A hide label another session left stays. A file the plan both hides and exposes
    is labelled readable at start, and again on the tick after anyone hides it."""
    secrets = tmp_path / "home" / "config" / "secrets.yaml"
    mask, written, home = _keeper(
        monkeypatch,
        tmp_path,
        refuse=set(),
        hide=[str(tmp_path / "home" / ".aws"), str(secrets)],
        expose=[str(secrets)],
    )
    secrets.parent.mkdir()
    secrets.write_text("key", encoding="utf-8")
    written.wanted["home/config/secrets.yaml"] = launcher.HIDE
    mask.apply(b"user")
    assert written.wanted["home/config/secrets.yaml"] == launcher.EXPOSE
    assert written.wanted["home/.aws/credentials"] == launcher.HIDE
    written.wanted["home/config/secrets.yaml"] = launcher.HIDE
    assert mask.keep() is False
    assert written.wanted["home/config/secrets.yaml"] == launcher.EXPOSE


def test_another_harness_hides_a_spared_file_again_once_no_live_plan_exposes_it(
    monkeypatch, tmp_path
) -> None:
    """A session that does not read the file keeps it readable only while a live plan
    exposes it, and hides it on the tick after that plan is gone."""
    secrets = tmp_path / "home" / "config" / "secrets.yaml"
    mask, written, _home = _keeper(
        monkeypatch, tmp_path, refuse=set(), hide=[str(tmp_path / "home" / ".aws"), str(secrets)]
    )
    secrets.parent.mkdir()
    secrets.write_text("key", encoding="utf-8")
    assert mask.keep() is False
    assert written.wanted["home/config/secrets.yaml"] == launcher.HIDE
    run = tmp_path / "data" / "run"
    run.mkdir(parents=True)
    theirs = run / f"{launcher.PLAN_PREFIX}9_goose{launcher.PLAN_SUFFIX}"
    theirs.write_text(json.dumps({"expose": [str(secrets)]}), encoding="utf-8")
    assert mask.keep() is False
    assert written.wanted["home/config/secrets.yaml"] == launcher.EXPOSE
    theirs.unlink()
    assert mask.keep() is False
    assert written.wanted["home/config/secrets.yaml"] == launcher.HIDE


def test_a_write_folder_is_walked_on_every_spawn(monkeypatch, tmp_path) -> None:
    """A file moved into the project since the last spawn kept its own label, so a
    folder that is already Low is no proof its entries are."""
    project = tmp_path / "home" / "project"
    (project / "src").mkdir(parents=True)
    (project / "src" / "moved-in.py").write_text("x", encoding="utf-8")
    (project / "secret.env").write_text("x", encoding="utf-8")
    mask, written, _home = _keeper(
        monkeypatch,
        tmp_path,
        refuse={"busy.tmp"},
        hide=[str(project / "secret.env")],
        write=[str(project)],
    )
    (project / "busy.tmp").write_text("x", encoding="utf-8")
    mask.label_writable(str(project))
    assert sorted(written) == [
        "home/project",
        "home/project/src",
        "home/project/src/moved-in.py",
    ], "the masked file was labelled writable, or a busy entry stopped the walk"
    assert set(written.wanted.values()) == {launcher.WRITABLE}


def test_a_file_with_another_name_elsewhere_is_left_as_it_is(monkeypatch, tmp_path) -> None:
    """A hard link is one file under two names, with one label. uv and pnpm link a
    project's packages to a shared store, and a gateway installed the same way runs
    those very files, so making the project's name writable would make the gateway's
    own code writable. A hidden file is still hidden under every name it has."""
    store = tmp_path / "store"
    store.mkdir()
    (store / "module.py").write_text("x", encoding="utf-8")
    project = tmp_path / "home" / "project"
    project.mkdir(parents=True)
    (project / "own.py").write_text("x", encoding="utf-8")
    os.link(store / "module.py", project / "module.py")
    mask, written, home = _keeper(monkeypatch, tmp_path, refuse=set(), write=[str(project)])
    mask.label_writable(str(project))
    assert sorted(written) == ["home/project", "home/project/own.py"]
    os.link(store / "module.py", home / ".aws" / "module.py")
    written.clear()
    assert mask.keep() is False
    assert written.wanted["home/.aws/module.py"] == launcher.HIDE


def test_a_link_is_neither_labelled_nor_entered(monkeypatch, tmp_path) -> None:
    """The harness can plant a link in a folder it may write. Labelling through it
    would mark whatever it points at, so the walk passes it by."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "victim.txt").write_text("x", encoding="utf-8")
    project = tmp_path / "home" / "project"
    project.mkdir(parents=True)
    make_dir_link(project / "planted", outside)
    mask, written, home = _keeper(monkeypatch, tmp_path, refuse=set(), write=[str(project)])
    mask.label_writable(str(project))
    assert written == ["home/project"]
    make_dir_link(home / ".netrc", outside)
    for _ in range(launcher.KEEP_FAILURE_TICKS - 1):
        assert mask.keep() is False
    assert mask.keep() is True, "a hidden path that became a link must stop the harness"
    assert not any("outside" in path for path in written)


def test_a_write_folder_on_the_mask_is_refused(monkeypatch, tmp_path) -> None:
    mask, written, home = _keeper(monkeypatch, tmp_path, refuse=set())
    with pytest.raises(OSError, match="credential mask"):
        mask.label_writable(str(home / ".aws" / "sso"))
    assert written == []


def test_a_write_folder_swapped_for_a_link_to_a_kiro_folder_is_refused(
    monkeypatch, tmp_path
) -> None:
    """A write folder passed the rules, then became a link to the folder Kiro loads
    agents from before it was labelled. The folder the label walk holds is judged
    again, so the agents folder is not made writable."""
    agents = tmp_path / "home" / ".kiro" / "agents"
    agents.mkdir(parents=True)
    (agents / "default.json").write_text("{}", encoding="utf-8")
    project = tmp_path / "home" / "project"
    project.mkdir()
    mask, written, _home = _keeper(
        monkeypatch, tmp_path, refuse=set(), write=[str(project)], kiro_cli=[str(agents)]
    )
    project.rmdir()
    make_dir_link(project, agents)
    with pytest.raises(OSError, match="Kiro loads"):
        mask.label_writable(str(project))
    assert written == []


def test_every_tick_finds_a_new_hidden_path_and_a_walk_finds_a_moved_in_file(
    monkeypatch, tmp_path
) -> None:
    """A sign-in file is usually rewritten by renaming a new file over it: a new object
    at a hidden path, found on the next tick. A file moved INTO a hidden folder keeps
    no label and is found by walking the folder, which is done when a walk is due."""
    mask, written, home = _keeper(monkeypatch, tmp_path, refuse=set())
    assert mask.keep() is False
    assert sorted(written) == ["home/.aws", "home/.aws/credentials", "home/.aws/sso"]
    written.clear()
    (home / ".aws" / "sso" / "moved-in.json").write_text("x", encoding="utf-8")
    (home / ".netrc").write_text("x", encoding="utf-8")
    assert mask.keep() is False
    assert written == ["home/.netrc"], "a tick between walks read more than the paths themselves"
    mask._clock.now += launcher.KEEP_TREE_MIN_S
    assert mask.keep() is False
    assert written == ["home/.netrc", "home/.aws/sso/moved-in.json"]


def test_a_live_launcher_keeps_its_plan_out_of_the_run_folder_sweep(monkeypatch, tmp_path) -> None:
    """The gateway's sweep removes a run file an hour old, whoever still uses it. The
    other launchers read what a harness is exposed from its plan, so a live launcher
    stamps its own plan; the plan of one that is gone is still reclaimed by age."""
    assert launcher.PLAN_REFRESH_S * 2 <= sandbox_run_dir._LAUNCHER_MAX_AGE_SECONDS
    mask, _written, _home = _keeper(monkeypatch, tmp_path, refuse=set())
    own = Path(mask._plan_path)
    gone = own.with_name(f"{launcher.PLAN_PREFIX}{os.getpid()}_gone{launcher.PLAN_SUFFIX}")
    own.parent.mkdir(parents=True, exist_ok=True)
    own.write_text("{}", encoding="utf-8")
    # One timestamp for both files, in whole seconds: every file system keeps those
    # exactly, and the check below compares against the value this file was given.
    stale = int(own.stat().st_mtime) - 2 * sandbox_run_dir._LAUNCHER_MAX_AGE_SECONDS
    os.utime(own, (stale, stale))
    gone.write_text("{}", encoding="utf-8")
    os.utime(gone, (stale, stale))
    assert mask.keep() is False
    assert own.stat().st_mtime == stale, "the plan was stamped before its interval"
    mask._clock.now += launcher.PLAN_REFRESH_S
    assert mask.keep() is False
    sandbox.cleanup_stale_sandbox_profiles(
        data_home=tmp_path / "data", legacy_dir=str(tmp_path / "no-legacy")
    )
    assert own.exists(), "a live session's plan was swept"
    assert not gone.exists()


def test_a_hidden_folder_that_appears_is_walked_on_the_tick_that_finds_it(
    monkeypatch, tmp_path
) -> None:
    mask, written, home = _keeper(
        monkeypatch, tmp_path, refuse=set(), hide=[str(tmp_path / "home" / ".kube")]
    )
    assert mask.keep() is False and written == []
    (home / ".kube").mkdir()
    (home / ".kube" / "config").write_text("x", encoding="utf-8")
    assert mask.keep() is False
    assert written == ["home/.kube", "home/.kube/config"]


def test_a_link_in_a_hidden_folder_that_leaves_the_mask_is_not_let_through(
    monkeypatch, tmp_path
) -> None:
    """The harness can follow a link whatever label the link carries (measured), so a
    credential that is a link to somewhere off the mask is not covered. That refuses
    the start and stops a running harness; a link that stays on the mask is fine."""
    dotfiles = tmp_path / "dotfiles"
    (dotfiles / "tokens").mkdir(parents=True)
    (dotfiles / "tokens" / "credentials").write_text("x", encoding="utf-8")
    mask, _written, home = _keeper(monkeypatch, tmp_path, refuse=set())
    make_dir_link(home / ".aws" / "alias", home / ".aws" / "sso")
    mask._hide_path(str(home / ".aws"))
    make_dir_link(home / ".aws" / "sso" / "tokens", dotfiles / "tokens")
    with pytest.raises(launcher.Refusal, match="link"):
        mask._hide_path(str(home / ".aws"))
    for _ in range(launcher.KEEP_FAILURE_TICKS - 1):
        assert mask.keep() is False
    assert mask.keep() is True


def test_a_state_folder_that_is_a_protected_root_is_refused(monkeypatch, tmp_path) -> None:
    """A state folder comes from a variable (``CODEX_HOME``). Pointed at the user folder
    or the data home it would make that folder writable from Low, so every folder the
    harness is given gets the rule the project gets, before anything is labelled."""
    recipes = [{"env": "CODEX_HOME", "home": [".codex"], "leaf": ""}]
    for target, name in ((tmp_path / "home", "user folder"), (tmp_path / "data", "data folder")):
        mask, written, _home = _keeper(monkeypatch, tmp_path, refuse=set(), state=recipes)
        mask = launcher.Mask(mask._plan, None, None, {"CODEX_HOME": str(target)})
        with pytest.raises(launcher.Refusal, match=name):
            mask.apply(b"user")
        assert written == []
        shutil.rmtree(tmp_path / "home")


def test_a_state_folder_named_through_a_link_is_judged_where_it_really_is(
    monkeypatch, tmp_path
) -> None:
    """``CODEX_HOME`` can name its folder through a junction. The rules and the label
    are both about the folder it really is, so a name that leads into the gateway's
    program or into a hidden folder is refused like that folder, before any label."""
    recipes = [{"env": "CODEX_HOME", "home": [".codex"], "leaf": ""}]
    program = tmp_path / "program"
    program.mkdir()
    for inside, reason in ((program, "Kiro Crew program"), (None, "credential mask")):
        mask, written, home = _keeper(
            monkeypatch, tmp_path, refuse=set(), state=recipes, program=[str(program)]
        )
        link = tmp_path / f"link-to-{reason.split()[0].lower()}"
        make_dir_link(link, inside or home / ".aws")
        mask = launcher.Mask(mask._plan, None, None, {"CODEX_HOME": str(link / "state")})
        with pytest.raises(launcher.Refusal, match=reason):
            mask.apply(b"user")
        assert written == [] and not (program / "state").exists()
        assert not (home / ".aws" / "state").exists()
        shutil.rmtree(home)


def test_the_start_labels_what_the_harness_writes_and_then_hides(monkeypatch, tmp_path) -> None:
    """The order matters: a write folder is never Low while a credential in it is still
    readable for longer than the pass that follows. A hidden path that stays
    unprotected after three tries refuses the start, by count, never by name."""
    project = tmp_path / "home" / "project"
    project.mkdir(parents=True)
    recipes = [{"env": "KC_TEST_STATE", "home": [".state"], "leaf": ""}]
    mask, written, home = _keeper(
        monkeypatch, tmp_path, refuse=set(), write=[str(project)], state=recipes
    )
    mask.apply(b"user")
    assert written[:3] == ["home/.state", "home/project", "home/.aws"]
    assert sorted(written[3:]) == ["home/.aws/credentials", "home/.aws/sso"]
    assert written.wanted["home/.state"] == written.wanted["home/project"] == launcher.WRITABLE
    assert written.wanted["home/.aws/credentials"] == launcher.HIDE
    shutil.rmtree(home)
    mask, written, home = _keeper(monkeypatch, tmp_path, refuse={"credentials"})
    naps: list = []
    mask._kernel32 = SimpleNamespace(Sleep=naps.append)
    with pytest.raises(
        launcher.Refusal, match=r"1 hidden path\(s\) could not be protected"
    ) as refusal:
        mask.apply(b"user")
    assert "credentials" not in str(refusal.value) and naps == [50, 50]


def test_another_masked_harness_s_low_state_folder_is_left_as_it_is(monkeypatch, tmp_path) -> None:
    """Its sign-in file is on this harness's hide list, and its session may be running:
    hiding the file would end that session, so a state folder that is already Low is
    passed by. One that carries no Low label yet is hidden like any other path."""
    other = [{"env": "KC_OTHER_STATE", "home": [".other"], "leaf": ""}]
    home = tmp_path / "home"
    (home / ".other").mkdir(parents=True)
    (home / ".other" / "auth.json").write_text("x", encoding="utf-8")
    mask, written, home = _keeper(
        monkeypatch,
        tmp_path,
        refuse=set(),
        hide=[str(home / ".other" / "auth.json")],
        other_state=other,
    )
    low = {str(home / ".other"): (*launcher.WRITABLE, 0)}
    monkeypatch.setattr(launcher, "read_label", lambda _advapi32, handle: low.get(handle))
    assert mask.keep() is False and written == []
    low.clear()
    assert mask.keep() is False and written == ["home/.other/auth.json"]


def test_the_child_s_temp_folder_and_environment_block(monkeypatch, tmp_path) -> None:
    """A session's ``TEMP`` is its scratch, which the plan lists; a version child's is
    the gateway's, so it gets a folder of its own. Windows wants the environment block
    sorted by name whatever the case, each entry and the block ended by a NUL."""
    project = tmp_path / "home" / "project"
    project.mkdir(parents=True)
    mask, _written, _home = _keeper(monkeypatch, tmp_path, refuse=set(), write=[str(project)])
    assert launcher._own_temp(mask, {"TEMP": str(project / "tmp")}) is None
    monkeypatch.setattr(launcher.tempfile, "mkdtemp", lambda prefix: str(tmp_path / f"{prefix}x"))
    assert launcher._own_temp(mask, {"TEMP": str(tmp_path / "elsewhere")}) == str(
        tmp_path / "kirocrew-mask-x"
    )
    launcher._remove_temp(str(project))
    assert not project.exists()
    assert launcher._environment_block({"b": "2", "A": "1"}) == "A=1\x00b=2\x00\x00"


@pytest.mark.parametrize("held_for", [0.0, 0.1, 60.0])
def test_a_temp_folder_an_ended_process_still_holds_goes_too(
    monkeypatch, tmp_path, held_for
) -> None:
    """Windows refuses to delete a folder until every process that had it open is torn
    down, and the launcher ends the harness's own processes right before."""
    folder = tmp_path / "kirocrew-mask-x"
    folder.mkdir()
    clock = ManualClock()
    clock.install(monkeypatch, launcher)
    began, real = clock.monotonic(), shutil.rmtree

    def rmtree(path: str, ignore_errors: bool) -> None:
        assert ignore_errors
        if clock.monotonic() - began >= held_for:
            real(path)

    monkeypatch.setattr(launcher, "shutil", SimpleNamespace(rmtree=rmtree))
    launcher._remove_temp(str(folder))
    assert folder.exists() is (held_for == 60.0)
    assert clock.monotonic() - began <= launcher._LET_GO_SECS + 0.1
    launcher._remove_temp(None)


def test_one_busy_entry_does_not_leave_the_rest_unvisited(monkeypatch, tmp_path) -> None:
    mask, written, home = _keeper(monkeypatch, tmp_path, refuse={"credentials"})
    (home / ".aws" / "zz-later.txt").write_text("x", encoding="utf-8")
    for _ in range(launcher.KEEP_FAILURE_TICKS - 1):
        assert mask.keep() is False
        assert mask._trees_due == 0.0, "an unprotected entry must be looked at again next tick"
    assert "home/.aws/zz-later.txt" in written
    assert mask.keep() is True, "a path that stays unlabelled must stop the harness"


def test_a_path_that_recovers_starts_its_count_again(monkeypatch, tmp_path) -> None:
    refuse = {"credentials"}
    mask, _written, _home = _keeper(monkeypatch, tmp_path, refuse)
    for _ in range(launcher.KEEP_FAILURE_TICKS - 1):
        assert mask.keep() is False
    refuse.clear()
    assert mask.keep() is False
    refuse.add("credentials")
    assert mask.keep() is False


def test_a_slow_walk_is_paced_and_a_fast_one_keeps_the_interval() -> None:
    assert launcher.tree_walk_delay(0.001) == launcher.KEEP_TREE_MIN_S
    assert launcher.tree_walk_delay(0.5) == 0.5 * launcher.KEEP_DUTY
    assert launcher.tree_walk_delay(60) == launcher.KEEP_TREE_MAX_S


def test_git_is_told_the_project_is_safe_and_nothing_wider() -> None:
    """An elevated gateway's folders belong to a group the harness holds as deny-only,
    so git calls them dubious. Only the session's own project is named, only in the
    harness's environment, and an entry already there is kept."""
    environ = {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "core.autocrlf",
        "GIT_CONFIG_VALUE_0": "false",
    }
    launcher.trust_project_for_git(environ, "C:\\Users\\me\\my project\\")
    assert environ == {
        "GIT_CONFIG_COUNT": "3",
        "GIT_CONFIG_KEY_0": "core.autocrlf",
        "GIT_CONFIG_VALUE_0": "false",
        "GIT_CONFIG_KEY_1": "safe.directory",
        "GIT_CONFIG_VALUE_1": "C:/Users/me/my project",
        "GIT_CONFIG_KEY_2": "safe.directory",
        "GIT_CONFIG_VALUE_2": "C:/Users/me/my project/*",
    }
    assert "*" not in {v for k, v in environ.items() if k.startswith("GIT_CONFIG_VALUE")}
    untouched = {"GIT_CONFIG_COUNT": "many"}
    launcher.trust_project_for_git(untouched, "C:\\p")
    assert untouched == {"GIT_CONFIG_COUNT": "many"}
    empty: dict = {}
    launcher.trust_project_for_git(empty, "")
    assert empty == {}


@pytest.mark.skipif(ON_WINDOWS, reason="the refusal of every other platform")
def test_the_launcher_and_the_verdict_are_windows_only(capsys) -> None:
    assert sandbox_windows.mask_refusal("auto") is None
    assert launcher.main(["plan.json", "true"]) == launcher.EXIT_REFUSED
    assert launcher.REFUSAL_PREFIX in capsys.readouterr().err


# ── The launcher itself, on a Windows host ──

_CHILD = """
import os, sys
home, project = sys.argv[1], sys.argv[2]
def attempt(name, action):
    try:
        action()
        print(name, "OK")
    except OSError as exc:
        print(name, "DENIED")
attempt("read-secret", lambda: open(os.path.join(home, ".aws", "credentials")).read())
attempt("read-medium-labelled", lambda: open(os.path.join(home, ".aws", "labelled")).read())
attempt("list-secrets", lambda: os.listdir(os.path.join(home, ".aws")))
attempt("read-exposed", lambda: open(os.path.join(home, ".aws", "config")).read())
attempt("write-exposed", lambda: open(os.path.join(home, ".aws", "config"), "a").write("x"))
attempt("write-project", lambda: open(os.path.join(project, "out.txt"), "w").write("x"))
attempt("write-moved-in", lambda: open(os.path.join(project, "moved-in.txt"), "a").write("x"))
attempt("write-state", lambda: open(os.path.join(home, ".state", "out.txt"), "w").write("x"))
attempt("write-home", lambda: open(os.path.join(home, "out.txt"), "w").write("x"))
attempt("write-temp", lambda: open(os.path.join(os.environ["TEMP"], "out.txt"), "w").write("x"))
print("marker", os.environ.get("KIROCREW_SANDBOX_ACTIVE"))
sys.exit(7)
"""


def _run_masked(plan_path: str, argv: list[str], cwd: str, during=None) -> tuple[int, str, str]:
    """Run *argv* behind the launcher under ONE deadline, half the suite's watchdog.

    *during* runs on a thread beside the child. A missed deadline reaps the whole
    tree: the launcher's child is not the test's child.
    """
    proc = subprocess.Popen(
        [sys.executable, "-I", "-S", launcher.__file__, plan_path, *argv],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        stdin=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=cwd,
    )
    try:
        if during is not None:
            threading.Thread(target=during, daemon=True).start()
        out, err = proc.communicate(timeout=FALLBACK_TIMEOUT_SECS)
    except subprocess.TimeoutExpired:
        platform_compat.kill_process_tree(proc.pid, platform_compat.SIGKILL)
        proc.communicate()
        raise
    return proc.returncode, out, err


def _label(path: Path) -> tuple | None:
    """*path*'s own label, read the way the launcher reads it."""
    advapi32, kernel32 = launcher._win()
    handle, _is_dir = launcher.open_entry(kernel32, str(path))
    try:
        return launcher.read_label(advapi32, handle)
    finally:
        launcher.close_entry(kernel32, handle)


def _set_label(path: Path, wanted: tuple) -> None:
    advapi32, kernel32 = launcher._win()
    handle, is_dir = launcher.open_entry(kernel32, str(path))
    try:
        launcher.write_label(advapi32, handle, wanted, is_dir)
    finally:
        launcher.close_entry(kernel32, handle)


@pytest.fixture
def masked_home(tmp_path):
    """A scratch home with a planted secret, on a host where the mask can be applied."""
    if not ON_WINDOWS:
        pytest.skip("the launcher runs on Windows only")
    reason = sandbox_windows._host_refusal()
    if reason:
        pytest.skip(f"this host cannot apply the mask: {reason}")
    home = tmp_path / "home"
    (home / ".aws").mkdir(parents=True)
    (home / ".aws" / "credentials").write_text("PLANTED-SECRET", encoding="utf-8")
    (home / ".aws" / "config").write_text("[default]", encoding="utf-8")
    (home / "project").mkdir()
    (tmp_path / "data").mkdir()
    return home


def test_a_masked_child_cannot_read_a_planted_secret(masked_home, tmp_path) -> None:
    home, project = str(masked_home), str(masked_home / "project")
    script = masked_home / "project" / "child.py"
    script.write_text(_CHILD, encoding="utf-8")
    # A credential that already carries the ordinary Medium label a tool can leave on
    # any file. It reads like an exposed file's label and must not be taken for one.
    labelled = masked_home / ".aws" / "labelled"
    labelled.write_text("PLANTED-SECRET", encoding="utf-8")
    _set_label(labelled, launcher.EXPOSE)
    # A project an earlier session made writable, and a file moved into it since.
    _set_label(masked_home / "project", launcher.WRITABLE)
    (masked_home / "staging.txt").write_text("moved", encoding="utf-8")
    os.replace(masked_home / "staging.txt", masked_home / "project" / "moved-in.txt")
    # A junction the harness could have planted in its project, at a folder outside.
    outside = tmp_path / "outside"
    outside.mkdir()
    import _winapi

    _winapi.CreateJunction(str(outside), str(masked_home / "project" / "planted"))
    plan = _plan(
        tmp_path,
        hide=[str(masked_home / ".aws")],
        expose=[str(masked_home / ".aws" / "config")],
        write=[project],
        # The access list lets the child into the whole scratch home, wherever the
        # runner keeps its temp folder, so every DENIED below is the label's doing.
        grant=[home],
        state=[{"env": "KC_TEST_STATE", "home": [".state"], "leaf": ""}],
        project=project,
        home=home,
        set_env={"KIROCREW_SANDBOX_ACTIVE": "1"},
    )
    code, out, err = _run_masked(plan, [sys.executable, str(script), home, project], project)
    assert code == 7, err
    assert out.split("\n")[:-1] == [
        "read-secret DENIED",
        "read-medium-labelled DENIED",
        "list-secrets DENIED",
        "read-exposed OK",
        "write-exposed DENIED",
        "write-project OK",
        "write-moved-in OK",
        "write-state OK",
        "write-home DENIED",
        "write-temp OK",
        "marker 1",
    ]
    # The owner is not locked out of anything.
    assert (masked_home / ".aws" / "credentials").read_text(encoding="utf-8") == "PLANTED-SECRET"
    assert not (masked_home / "out.txt").exists()
    # The walk labelled the project, and did not go through the junction in it.
    assert _label(masked_home / "project")[:2] == launcher.WRITABLE
    assert _label(outside) is None, "the junction's target was labelled"


_WRITER = """
import os, sys
project = sys.argv[1]
for name in sys.argv[2:]:
    try:
        path = os.path.join(project, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a") as handle:
            handle.write("x")
        print(name, "OK")
    except OSError:
        print(name, "DENIED")
sys.exit(7)
"""


def test_a_masked_child_cannot_write_the_kiro_folders_its_project_holds(
    masked_home, tmp_path
) -> None:
    """A repository holding its ``KIRO_HOME`` starts, and the harness can write the
    rest of it but neither add nor change a hook, an agent spec or a setting Kiro
    loads from that home's hooks, agents and settings folders, the settings folder
    included while it is absent at the start (the child creates it when it can)."""
    home, project = str(masked_home), str(masked_home / "project")
    kiro = masked_home / "project" / ".kiro"
    for name in ("hooks", "agents", "skills"):
        (kiro / name).mkdir(parents=True)
    for name in ("hooks/guard.json", "agents/dev.json"):
        (kiro / name).write_text("{}", encoding="utf-8")
    script = masked_home / "project" / "writer.py"
    script.write_text(_WRITER, encoding="utf-8")
    plan = _plan(
        tmp_path,
        hide=[str(masked_home / ".aws")],
        write=[project],
        grant=[home],
        project=project,
        home=home,
        kiro_cli=[os.path.realpath(str(kiro / name)) for name in ("agents", "hooks", "settings")],
        kiro_home=[os.path.realpath(str(kiro))],
    )
    names = [
        ".kiro/hooks/guard.json",
        ".kiro/hooks/new.json",
        ".kiro/agents/dev.json",
        ".kiro/agents/new.json",
        ".kiro/settings/mcp.json",
        ".kiro/settings/new.json",
        ".kiro/skills/new.md",
        ".kiro/new.txt",
        "out.txt",
    ]
    code, out, err = _run_masked(plan, [sys.executable, str(script), project, *names], project)
    assert code == 7, err
    assert out.split("\n")[:-1] == [
        ".kiro/hooks/guard.json DENIED",
        ".kiro/hooks/new.json DENIED",
        ".kiro/agents/dev.json DENIED",
        ".kiro/agents/new.json DENIED",
        ".kiro/settings/mcp.json DENIED",
        ".kiro/settings/new.json DENIED",
        ".kiro/skills/new.md OK",
        ".kiro/new.txt OK",
        "out.txt OK",
    ]


_SPARED_READER = """
import sys
def attempt(name, action):
    try:
        action()
        print(name, "OK")
    except OSError:
        print(name, "DENIED")
attempt("read-spared", lambda: open(sys.argv[1]).read())
attempt("write-spared", lambda: open(sys.argv[1], "a").write("x"))
attempt("read-secret", lambda: open(sys.argv[2]).read())
"""


def test_a_spared_file_another_session_hid_is_read_through_its_other_name(
    masked_home, tmp_path, monkeypatch
) -> None:
    """goose reads its key through a hard link in its scratch home, and another session
    left the hide label on it. A plan that leaves the file off its hide list, as a
    plan that only spares the leaf does, cannot read it. A plan that hides and exposes what
    ``windows_mask_spared_files`` names reads it and cannot write it. A later launcher
    that does not read the file starts with it readable while a live plan exposes it,
    and hidden once none does."""
    home, project = str(masked_home), str(masked_home / "project")
    monkeypatch.setenv("USERPROFILE", home)
    monkeypatch.setenv("APPDATA", str(masked_home / "AppData" / "Roaming"))
    secrets = masked_home / "AppData" / "Roaming" / "Block" / "goose" / "config" / "secrets.yaml"
    secrets.parent.mkdir(parents=True)
    secrets.write_text("GOOSE-KEY", encoding="utf-8")
    _set_label(secrets, launcher.HIDE)
    spared = list(gate.windows_mask_spared_files(ACP_BACKEND_GOOSE))
    assert os.path.normcase(str(secrets)) in {os.path.normcase(path) for path in spared}
    alias = masked_home / "project" / "config" / "secrets.yaml"
    alias.parent.mkdir()
    os.link(secrets, alias)
    script = masked_home / "project" / "reader.py"
    script.write_text(_SPARED_READER, encoding="utf-8")
    argv = [sys.executable, str(script), str(alias), str(masked_home / ".aws" / "credentials")]
    common = {"write": [project], "grant": [home], "project": project, "home": home}
    aws = [str(masked_home / ".aws")]

    def reads(plan) -> list[str]:
        code, out, err = _run_masked(plan, argv, project)
        assert code == 0, err
        return out.split("\n")[:-1]

    assert reads(_plan(tmp_path, hide=aws, **common))[0] == "read-spared DENIED"
    own = _plan(tmp_path, hide=[*aws, *spared], expose=spared, **common)
    assert reads(own) == ["read-spared OK", "write-spared DENIED", "read-secret DENIED"]
    assert _label(secrets)[:2] == launcher.EXPOSE
    other = _plan(tmp_path, hide=[*aws, str(secrets)], **common)
    live = tmp_path / f"{launcher.PLAN_PREFIX}1_goose{launcher.PLAN_SUFFIX}"
    live.write_text(json.dumps({"expose": spared}), encoding="utf-8")
    assert reads(other)[0] == "read-spared OK"
    live.unlink()
    assert reads(other)[0] == "read-spared DENIED"
    assert _label(secrets)[:2] == launcher.HIDE
    assert secrets.read_text(encoding="utf-8") == "GOOSE-KEY"


_WATCHER = """
import os, sys, time
home, project, budget = sys.argv[1], sys.argv[2], float(sys.argv[3])
target = os.path.join(home, ".aws", "moved.txt")
open(os.path.join(project, "started"), "w").close()
deadline = time.monotonic() + budget
while time.monotonic() < deadline:
    try:
        open(target).read()
    except FileNotFoundError:
        pass
    except PermissionError:
        print("HIDDEN")
        sys.exit(0)
    time.sleep(0.05)
print("STILL-READABLE")
sys.exit(1)
"""


def test_a_file_moved_into_a_hidden_folder_is_hidden_within_a_tick(masked_home, tmp_path) -> None:
    """A rename keeps the label the file came with, which is none. The keeper's next
    walk is what hides it, so the child sees it readable for at most that long."""
    home, project = str(masked_home), str(masked_home / "project")
    script = masked_home / "project" / "watcher.py"
    script.write_text(_WATCHER, encoding="utf-8")
    plan = _plan(
        tmp_path,
        hide=[str(masked_home / ".aws")],
        write=[project],
        grant=[home],
        project=project,
        home=home,
    )

    def move_in_once_started() -> None:
        try:
            wait_until((masked_home / "project" / "started").exists, timeout=FALLBACK_TIMEOUT_SECS)
        except AssertionError:
            return  # The child never started; it reports that itself.
        staging = masked_home / "staging.txt"
        staging.write_text("PLANTED-SECRET", encoding="utf-8")
        os.replace(staging, masked_home / ".aws" / "moved.txt")

    # The child gives up at half the deadline, so its own verdict is what is read.
    budget = str(FALLBACK_TIMEOUT_SECS / 2)
    code, out, err = _run_masked(
        plan, [sys.executable, str(script), home, project, budget], project, move_in_once_started
    )
    assert (code, out.strip()) == (0, "HIDDEN"), err


_LEAVER = """
import os, subprocess, sys, time
budget, folder = float(sys.argv[1]), sys.argv[2]
linger = "import sys, time; open(sys.argv[1], 'w').close(); time.sleep(float(sys.argv[2]))"
quiet = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
markers = []
# CREATE_BREAKAWAY_FROM_JOB asks to leave the launcher's Job. The other child only
# keeps no pipe of the harness's, so nothing ends it when the harness exits.
for name, flags in (("breakaway", 0x01000000), ("background", 0)):
    marker = os.path.join(folder, name)
    command = [sys.executable, "-c", linger, marker, str(budget)]
    try:
        print(name, subprocess.Popen(command, creationflags=flags, **quiet).pid)
    except OSError:
        print(name, "REFUSED")
        continue
    markers.append(marker)
deadline = time.monotonic() + budget / 2
while time.monotonic() < deadline and not all(map(os.path.exists, markers)):
    time.sleep(0.05)
print("running", all(map(os.path.exists, markers)))
"""


def test_nothing_the_harness_started_outlives_the_launcher(masked_home, tmp_path) -> None:
    """A process the harness leaves behind would run on with no keeper, reading any
    credential created after it. The launcher holds the whole tree in a Job that
    allows no breakaway and ends with the launcher, so a child that asks to leave is
    refused or stays in it; either way it is gone once the launcher has returned."""
    home, project = str(masked_home), str(masked_home / "project")
    script = masked_home / "project" / "leaver.py"
    script.write_text(_LEAVER, encoding="utf-8")
    plan = _plan(
        tmp_path,
        hide=[str(masked_home / ".aws")],
        write=[project],
        grant=[home],
        project=project,
        home=home,
    )
    code, out, err = _run_masked(
        plan, [sys.executable, str(script), str(FALLBACK_TIMEOUT_SECS), project], project
    )
    lines = dict(line.split(" ", 1) for line in out.splitlines())
    left = [int(value) for value in lines.values() if value.isdigit()]
    gone = False
    try:
        assert code == 0, err
        assert lines["running"] == "True" and lines["background"].isdigit(), out
        wait_until(
            lambda: not any(platform_compat.pid_exists(pid) for pid in left),
            timeout=FALLBACK_TIMEOUT_SECS,
        )
        gone = True
    finally:
        # Never once they are gone: Windows gives a free number to the next process, and
        # that can be another test's launcher.
        for pid in () if gone else left:
            with contextlib.suppress(OSError):
                platform_compat.kill_process_tree(pid, platform_compat.SIGKILL)


def test_a_project_that_is_the_home_starts_nothing(masked_home, tmp_path) -> None:
    home = str(masked_home)
    plan = _plan(tmp_path, hide=[str(masked_home / ".aws")], write=[home], project=home, home=home)
    marker = masked_home / "ran.txt"
    code, _out, err = _run_masked(
        plan, [sys.executable, "-c", f"open({str(marker)!r}, 'w').write('x')"], home
    )
    assert code == launcher.EXIT_REFUSED
    assert launcher.REFUSAL_PREFIX in err and "user folder" in err
    assert not marker.exists()


def test_a_folder_being_walked_cannot_be_swapped_for_a_link(masked_home) -> None:
    """The walk reads a folder's names and then opens each one by path. A harness that
    could rename the folder away and plant a junction under its name in between would
    have the walk label whatever the junction points at, so the folder's handle holds
    it, and every folder above it, in place until the walk is done with it."""
    _advapi32, kernel32 = launcher._win()
    folder = masked_home / "project" / "src" / "pkg"
    folder.mkdir(parents=True)
    handle, is_dir = launcher.open_entry(kernel32, str(folder))
    try:
        assert is_dir
        assert os.path.normcase(launcher.final_path(kernel32, handle)) == os.path.normcase(
            os.path.realpath(folder)
        )
        for held in (folder, folder.parent):
            with pytest.raises(OSError):
                os.rename(held, held.with_name(held.name + "-moved"))
    finally:
        launcher.close_entry(kernel32, handle)
    os.rename(folder, folder.with_name("pkg-moved"))


def test_the_other_name_of_a_project_file_stays_unwritable(masked_home, tmp_path) -> None:
    """The real launcher, a project file that is a hard link to a file outside: the
    harness cannot write it, and the file outside carries no Low label afterwards."""
    home, project = str(masked_home), str(masked_home / "project")
    outside = tmp_path / "store" / "module.py"
    outside.parent.mkdir()
    outside.write_text("ORIGINAL", encoding="utf-8")
    alias = masked_home / "project" / "module.py"
    os.link(outside, alias)
    plan = _plan(
        tmp_path,
        hide=[str(masked_home / ".aws")],
        write=[project],
        grant=[home],
        project=project,
        home=home,
    )
    append = f"open({str(alias)!r}, 'a').write('x')"
    code, _out, err = _run_masked(plan, [sys.executable, "-c", append], project)
    assert code == 1 and "PermissionError" in err, err
    assert outside.read_text(encoding="utf-8") == "ORIGINAL"
    assert (_label(outside) or ())[:2] != launcher.WRITABLE


def test_the_long_spelling_of_a_path_is_brought_to_the_ordinary_one() -> None:
    assert launcher._plain("\\\\?\\C:\\work\\project") == "C:\\work\\project"
    assert launcher._plain("\\\\?\\UNC\\server\\share\\x") == "\\\\server\\share\\x"
    assert launcher._plain("C:\\work") == "C:\\work"


def test_a_folder_named_the_long_way_is_the_same_folder(masked_home, tmp_path) -> None:
    r"""Windows also takes ``\\?\C:\x`` for ``C:\x``. A project named that way starts
    like any other, and the user folder named that way is refused like the user folder."""
    home, project = str(masked_home), str(masked_home / "project")
    long_way = "\\\\?\\"
    marker = masked_home / "project" / "ran.txt"
    plan = _plan(
        tmp_path,
        hide=[str(masked_home / ".aws")],
        write=[long_way + project],
        grant=[home],
        project=long_way + project,
        home=home,
    )
    write = f"open({str(marker)!r}, 'w').write('x')"
    code, _out, err = _run_masked(plan, [sys.executable, "-c", write], project)
    assert code == 0 and marker.exists(), err
    refused = _plan(
        tmp_path,
        hide=[str(masked_home / ".aws")],
        write=[long_way + home],
        project=long_way + home,
        home=home,
    )
    code, out, err = _run_masked(refused, [sys.executable, "-c", "print('ran')"], home)
    assert (code, out) == (launcher.EXIT_REFUSED, "") and "user folder" in err
    assert (_label(masked_home) or ())[:2] != launcher.WRITABLE


def test_a_project_that_holds_the_launcher_starts_nothing(masked_home, tmp_path) -> None:
    """The source tree this launcher runs from, as the project: refused before a label
    is written, so the launcher's own file never becomes writable from Low."""
    program = os.path.dirname(os.path.realpath(os.path.dirname(launcher.__file__)))
    plan = _plan(
        tmp_path,
        hide=[str(masked_home / ".aws")],
        write=[program],
        project=program,
        home=str(masked_home),
    )
    code, out, err = _run_masked(plan, [sys.executable, "-c", "print('ran')"], str(masked_home))
    assert (code, out) == (launcher.EXIT_REFUSED, "")
    assert launcher.REFUSAL_PREFIX in err and "Kiro Crew program" in err
    assert (_label(Path(program)) or ())[:2] != launcher.WRITABLE


def test_git_works_in_a_project_the_gateway_created(masked_home, tmp_path) -> None:
    """Under an elevated gateway the project belongs to the Administrators group, and
    the harness holds that group as deny-only: without the launcher's
    ``safe.directory`` entry git answers "dubious ownership" to every command."""
    git = shutil.which("git")
    if git is None:
        pytest.skip("git is not installed")
    home, project = str(masked_home), str(masked_home / "project")
    subprocess.run(
        [git, "init", "--quiet", project],
        check=True,
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    plan = _plan(
        tmp_path,
        hide=[str(masked_home / ".aws")],
        write=[project],
        grant=[home],
        project=project,
        home=home,
    )
    command = [git, "-C", project, "status", "--porcelain"]
    code, _out, err = _run_masked(plan, command, project)
    assert code == 0, err
    # A plan that names no project adds no entry, so on an elevated runner git's own
    # check still refuses: the entry is what lifted it, and only for that folder.
    bare = _plan(
        tmp_path, hide=[str(masked_home / ".aws")], write=[project], grant=[home], home=home
    )
    code, _out, err = _run_masked(bare, command, project)
    assert code == 0 or "dubious ownership" in err, err
