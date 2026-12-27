"""What each third-party harness does with the MCP servers Crew hands it.

One run per harness: ``real_adapters/harness_probe/drive.py`` starts the REAL
pinned harness through Crew's own ``AcpClient`` / ``AcpRuntime``, in a throwaway
``HOME`` and ``KIROCREW_HOME``, against a loopback fake model and placeholder
keys. No account, no secret, no network beyond ``127.0.0.1``. The run records
which probe servers started with which value, which DECOY servers from the
harness's own user/project config started, and the tool bytes of the largest
model request.

Four checks read that record, each against a committed per-harness expectation in
``real_adapters/harness_probe/expectations.json``:

1. a literal-env MCP server mounts and lists its tool;
2. ``${VAR}`` and ``${env:VAR}`` in a server's env reach it expanded;
3. no server from the harness's OWN user or project config starts;
4. Crew's own tool specs on a model request stay under a ceiling.

A fifth check runs the harness again with a spec that mounts nothing (a tool-less
helper) and asserts which of the harness's own config servers still start.

The smoke checks run a third driver, ``real_adapters/harness_probe/harness_smoke.py``:
a Zed-style scenario set (turn, tool call, permission denied, cancel mid-tool, close
then resume, close) on the same setup, one check per supported backend/scenario pair.
Harnesses whose model cannot use the stub run only resume and close. The checks assert
behaviour rather than a measurement, so they hold at the pin AND at a newer release:
the weekly ``harness-smoke-weekly.yml`` runs them at both, pointing the overrides
below at an install ``real_adapters/install_adapters.py --latest`` made, and
``KIROCREW_REAL_ADAPTERS_MODULES`` at its ``node_modules``.

Each check first asserts the run matches the expectation EXACTLY, so a harness
that changes behaviour in either direction goes red here and the expectation is
re-measured. Where the expectation records a known defect, the check then marks
itself xfail with the issue that tracks it. A fix flips the measurement, the
exact match reds, and the fix PR updates the expectation, which removes the xfail.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from real_adapter_gate import GOOSE_PIN, MANIFEST_DIR, require_real_adapter

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, default_timeout

ROOT = Path(__file__).resolve().parents[1]
PROBE_DIR = MANIFEST_DIR / "harness_probe"
EXPECTATIONS = json.loads((PROBE_DIR / "expectations.json").read_text(encoding="utf-8"))
#: The adapters' install. The weekly smoke points it at a ``--latest`` install.
NODE_MODULES = Path(
    os.environ.get("KIROCREW_REAL_ADAPTERS_MODULES") or MANIFEST_DIR / "node_modules"
)
ISSUES = EXPECTATIONS["issues"]
#: Above this, Crew's own tool specs are sent instead of deferred (issue 3).
CREW_TOOL_BYTES_TARGET = EXPECTATIONS["crew_tool_bytes_target"]


def _entry(env: str, default: Path | None) -> str:
    value = os.environ.get(env, "")
    if value:
        return value if os.path.exists(value) else ""
    return str(default) if default is not None and default.exists() else ""


def _npm(*parts: str) -> Path:
    return NODE_MODULES.joinpath(*parts)


#: backend -> (override variable, default entry, what, install hint). The CI lane
#: sets every override to what it installed; a developer box falls back to the
#: lockfile's node_modules.
_ADAPTERS: dict[str, list[tuple[str, Path | None, str, str]]] = {
    "claude": [
        (
            "CLAUDE_AGENT_ACP_BIN",
            _npm(".bin", "claude-agent-acp"),
            "claude-agent-acp",
            "npm ci in test/real_adapters",
        )
    ],
    "codex": [
        (
            "CODEX_ACP_BIN",
            _npm("@agentclientprotocol", "codex-acp", "dist", "index.js"),
            "codex-acp",
            "npm ci in test/real_adapters",
        )
    ],
    "opencode": [
        ("OPENCODE_BIN", _npm(".bin", "opencode"), "opencode", "npm ci in test/real_adapters")
    ],
    "pi": [
        (
            "PI_ACP_BIN",
            _npm("pi-acp", "dist", "index.js"),
            "pi-acp",
            "npm ci in test/real_adapters",
        ),
        ("PI_ACP_PI_COMMAND", _npm(".bin", "pi"), "pi", "npm ci in test/real_adapters"),
    ],
    "deepseek": [("DSH_BIN", _npm(".bin", "dsh"), "dsh", "npm ci in test/real_adapters")],
    "strands": [
        ("STRANDS_BIN", _npm(".bin", "strands"), "strands", "npm ci in test/real_adapters"),
        (
            "STRANDS_PROBE_VENV",
            None,
            "the Strands project venv",
            "python3 -m venv <dir> && <dir>/bin/pip install --require-hashes "
            "-r test/real_adapters/strands-requirements.txt, then set STRANDS_PROBE_VENV=<dir>",
        ),
    ],
    "goose": [
        (
            "GOOSE_BIN",
            None,
            "goose",
            f"download goose {GOOSE_PIN['version']} ({GOOSE_PIN['url']}), check its sha256, set GOOSE_BIN",
        )
    ],
}

#: Where the smoke run's per-harness record is copied, when set (the weekly job).
SMOKE_OUT_ENV = "HARNESS_SMOKE_OUT"
#: The scenarios ``harness_smoke.py`` runs, one check each, in its order.
SMOKE_SCENARIOS = ("turn", "tool_call", "permission", "cancel", "resume", "close")
#: The harnesses the smoke drives: every one here that ``AcpClient`` spawns itself.
#: codex runs through ``AcpRuntime``, which the smoke driver does not drive yet.
SMOKE_BACKENDS = ("claude", "opencode", "goose", "pi", "deepseek", "strands")

#: Harnesses whose default model is not one the stub can stand in for, or that
#: refuse a turn without a provider key: their session runs, their turn does not.
_NO_TURN = {"deepseek", "strands"}
#: Only these backend/scenario pairs are contract checks. Unsupported turn scenarios
#: remain explicit ``skipped`` records in the weekly report, not accepted test results.
SMOKE_CASES = tuple(
    (backend, scenario)
    for backend in SMOKE_BACKENDS
    for scenario in SMOKE_SCENARIOS
    if backend not in _NO_TURN or scenario in ("resume", "close")
)
SMOKE_CASE_IDS = tuple(f"{backend}-{scenario}" for backend, scenario in SMOKE_CASES)

#: Each run once, kept even when it failed, timed out or wrote no record, so its
#: checks do not start the harness again; every return from ``_run`` re-asserts
#: ``ok`` through ``_checked``.
_RUNS: dict[tuple[str, bool, str, str], dict] = {}


def _checked(backend: str, result: dict) -> dict:
    """*result*, refused unless its run got through: a failed run backs no check."""
    assert result.get("ok"), f"{backend}: {result.get('error')}\n{result.get('traceback') or ''}"
    return result


def _tail(stream: str | bytes | None) -> str:
    """The end of a child's captured *stream*; a timeout hands it over as bytes."""
    if isinstance(stream, bytes):
        stream = stream.decode("utf-8", "replace")
    return (stream or "")[-3000:]


def _failed(key: tuple[str, bool, str, str], error: str) -> dict:
    """Cache a run that produced no record, then refuse it like any failed run."""
    _RUNS[key] = {"ok": False, "error": error}
    return _checked(key[0], _RUNS[key])


def _run(
    backend: str,
    tmp_path_factory: pytest.TempPathFactory,
    *,
    git_s: float = 60.0,
    run_s: float = 600.0,
    toolless: bool = False,
    script: str = "drive.py",
    claude_cli: str = "",
) -> dict:
    """The one probe run for *backend*, shared by its four checks.

    *toolless* is a second run whose spec mounts nothing (``PROBE_TOOLLESS``).
    *script* is the file in ``harness_probe/`` that runs, ``drive.py`` unless a
    check needs its own scenario; each writes ``<root>/out.json``. *claude_cli* names
    the ``claude`` wrapper a claude run starts (``PROBE_CLAUDE_CLI``)."""
    key = (backend, toolless, script, claude_cli)
    if key in _RUNS:
        return _checked(backend, _RUNS[key])
    entries = {}
    for env, default, what, install in _ADAPTERS[backend]:
        resolved = _entry(env, default)
        require_real_adapter(resolved, what=what, install=install)
        entries[env] = resolved
    node = shutil.which("node")
    require_real_adapter(node, what="node", install="install Node 22 or newer")
    suffix = ("-toolless" if toolless else "") + (f"-{claude_cli}" if claude_cli else "")
    root = tmp_path_factory.mktemp(f"probe-{backend}{suffix}-{Path(script).stem}")
    home, crew, work = root / "home", root / "crew", root / "work"
    for path in (home, crew, work, root / "tmp"):
        path.mkdir()
    # A git root stops every harness's upward project-config walk inside *root*.
    try:
        subprocess.run(
            ["git", "-c", "init.defaultBranch=main", "init", "-q", str(work)],
            check=True,
            encoding="utf-8",
            timeout=git_s,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return _failed(key, f"git init: {type(exc).__name__}: {exc}")
    if "STRANDS_PROBE_VENV" in entries:
        project = crew / "pi-gate" / "strands"
        project.mkdir(parents=True)
        (project / ".venv").symlink_to(entries.pop("STRANDS_PROBE_VENV"), target_is_directory=True)
    path_dirs = [
        str(NODE_MODULES / ".bin"),
        os.path.dirname(str(node)),
        "/usr/local/bin",
        "/usr/bin",
        "/bin",
    ]
    if "GOOSE_BIN" in entries:
        path_dirs.insert(0, os.path.dirname(entries["GOOSE_BIN"]))
    # Built from nothing, so no variable of the runner (or of a developer's shell)
    # reaches the harness: each one reads only what this run wrote.
    env = {
        "PATH": os.pathsep.join(path_dirs),
        "HOME": str(home),
        # Windows reads the home from USERPROFILE, not HOME: without it,
        # Path.home() in the ACP client stack raises before the driver writes out.json.
        "USERPROFILE": str(home),
        # The account's own home on Windows, which the driver refuses to write.
        **{name: os.environ[name] for name in ("HOMEDRIVE", "HOMEPATH") if name in os.environ},
        "USER": "probe",
        "LANG": "C.UTF-8",
        "TERM": "dumb",
        "KIROCREW_HOME": str(crew),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_DATA_HOME": str(home / ".local" / "share"),
        "XDG_STATE_HOME": str(home / ".local" / "state"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "TMPDIR": str(root / "tmp"),
        "PYTHONPATH": str(ROOT / "src"),
        # No __pycache__ beside the checkout's sources from this child or the
        # Python servers it starts: the run writes only under *root*.
        "PYTHONDONTWRITEBYTECODE": "1",
        "PROBE_REAL": "probe-real-7f3a",
        "PROBE_NO_TURN": "1" if backend in _NO_TURN else "0",
        "NO_BROWSER": "1",
        "DO_NOT_TRACK": "1",
        "PROBE_SANDBOX_STAND_IN": os.environ.get("PROBE_SANDBOX_STAND_IN", ""),
        "PROBE_TOOLLESS": "1" if toolless else "0",
        "PROBE_CLAUDE_CLI": claude_cli,
        **entries,
    }
    # A hung harness costs *run_s* once: the failure is cached like a failed record,
    # so the harness's other checks fail at once instead of starting it again.
    try:
        completed = subprocess.run(
            [sys.executable, str(PROBE_DIR / script), backend, str(root)],
            env=env,
            cwd=str(work),
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=run_s,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        output = f"{_tail(getattr(exc, 'stdout', None))}\n{_tail(getattr(exc, 'stderr', None))}"
        return _failed(key, f"{script}: {type(exc).__name__}: {exc}\n{output}")
    out_file = root / "out.json"
    if not out_file.exists():
        output = f"{_tail(completed.stdout)}\n{_tail(completed.stderr)}"
        return _failed(key, f"no {out_file.name}, exit {completed.returncode}\n{output}")
    result = json.loads(out_file.read_text(encoding="utf-8"))
    _RUNS[key] = result
    if script == "harness_smoke.py" and os.environ.get(SMOKE_OUT_ENV):
        # The weekly job's artifact: one record per harness, read by its report step.
        out_dir = Path(os.environ[SMOKE_OUT_ENV])
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / f"{backend}.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    return _checked(backend, result)


def _expected(backend: str) -> dict:
    return EXPECTATIONS["backends"][backend]


def _backends(*, needs: str) -> list:
    return [name for name, spec in EXPECTATIONS["backends"].items() if needs in spec]


@pytest.mark.real_adapter
@pytest.mark.parametrize("backend", _backends(needs="literal"))
def test_a_literal_env_server_mounts_with_its_tool(backend, tmp_path_factory):
    run = _run(backend, tmp_path_factory)
    expected = _expected(backend)["literal"]
    assert run["cells"]["p-literal"] == expected, (
        f"{backend}: the literal-env probe measured {run['cells']['p-literal']!r}, "
        f"expectations.json says {expected!r}; re-measure and update it"
    )
    if expected != "Y":
        pytest.xfail(
            f"{backend} mounts none of the spec's own servers here: {ISSUES['pi_spec_servers']}"
        )


@pytest.mark.real_adapter
@pytest.mark.parametrize("probe", ["p-dollar", "p-envprefix"])
@pytest.mark.parametrize("backend", _backends(needs="expansion"))
def test_env_references_reach_the_server_expanded(backend, probe, tmp_path_factory):
    run = _run(backend, tmp_path_factory)
    expected = _expected(backend)["expansion"][probe]
    assert run["cells"][probe] == expected, (
        f"{backend}: {probe} measured {run['cells'][probe]!r}, expectations.json says "
        f"{expected!r}; re-measure and update it"
    )
    if expected != "Y":
        pytest.xfail(
            f"{backend} forwards the {probe} reference unexpanded: {ISSUES['env_expansion']}"
        )


@pytest.mark.real_adapter
@pytest.mark.parametrize("backend", _backends(needs="ambient"))
def test_the_harness_own_mcp_config_stays_out_of_the_session(backend, tmp_path_factory):
    run = _run(backend, tmp_path_factory)
    expected = sorted(_expected(backend)["ambient"])
    assert run["decoys"] == expected, (
        f"{backend}: ambient decoys that started {run['decoys']}, expectations.json says "
        f"{expected}; re-measure and update it"
    )
    if expected:
        pytest.xfail(
            f"{backend} mounts its own config's servers {expected}: {ISSUES['ambient_config']}"
        )


@pytest.mark.real_adapter
@pytest.mark.parametrize("backend", _backends(needs="toolless_ambient"))
def test_a_toolless_helper_starts_none_of_the_harness_own_mcp_config(backend, tmp_path_factory):
    run = _run(backend, tmp_path_factory, toolless=True)
    expected = sorted(_expected(backend)["toolless_ambient"])
    assert run["decoys"] == expected, (
        f"{backend}: a tool-less helper started the ambient decoys {run['decoys']}, "
        f"expectations.json says {expected}; re-measure and update it"
    )
    if expected:
        pytest.xfail(
            f"{backend} helper mounts its own config's servers {expected}: "
            f"{ISSUES['ambient_config']}"
        )


@pytest.mark.real_adapter
@pytest.mark.parametrize("backend", _backends(needs="crew_tool_bytes_ceiling"))
def test_crew_tool_specs_on_a_request_stay_under_the_ceiling(backend, tmp_path_factory):
    run = _run(backend, tmp_path_factory)
    assert "request" in run, f"{backend}: the turn made no model request: {run.get('turn_error')}"
    measured = run["request"]["crew_tool_bytes"]
    ceiling = _expected(backend)["crew_tool_bytes_ceiling"]
    assert measured <= ceiling, (
        f"{backend}: Crew's tool specs are {measured} bytes on one request, over this "
        f"harness's recorded ceiling {ceiling}"
    )
    if ceiling > CREW_TOOL_BYTES_TARGET:
        assert measured > CREW_TOOL_BYTES_TARGET, (
            f"{backend}: Crew's tool specs are down to {measured} bytes; lower "
            f"crew_tool_bytes_ceiling in expectations.json to {CREW_TOOL_BYTES_TARGET}"
        )
        pytest.xfail(f"{backend} sends {measured} bytes of Crew tool specs: {ISSUES['tool_specs']}")


@pytest.mark.real_adapter
def test_a_claude_session_that_asked_no_mode_asks_crew_before_an_mcp_call(tmp_path_factory):
    """With no mode asked and no settings tier naming one, a call of a tool no seeded
    ask rule names (a mounted MCP server's) reaches ``session/request_permission``.

    claude-agent-acp 0.101.0 and later start such a session in ``auto``, where
    Claude's own classifier decides that call and Crew is never asked; Crew's seed
    names ``default`` to prevent that. The shell call before it asks in either mode
    (the seeded ``Bash`` ask rule), and a reject means it does not run.
    """
    run = _run("claude", tmp_path_factory, script="permission_probe.py")
    assert run["bash_requests"] >= 1, f"claude: the stub model never sent the Bash call: {run}"
    assert run["permissions"] >= 1, f"claude: the shell call never asked: {run}"
    assert run["ran"] is False, f"claude: the rejected shell call ran: {run}"
    assert run["stop_reason"] == "end_turn", run
    assert run["mcp_requests"] >= 1, f"claude: the stub model never sent the MCP call: {run}"
    assert (run["mode"], run["seed_mode"]) == ("default", "default"), run
    assert run["mcp_permissions"] >= 1, f"claude: the MCP call never asked Crew: {run}"
    assert run["mcp_stop_reason"] == "end_turn", run


def _settings_over_stdin(argv: list[str]) -> bool:
    """Whether a Claude Code start asked for its settings in the initialize request."""
    fields = [a.split("=", 1)[1] for a in argv if a.startswith("--initialize-fields=")]
    fields += [argv[i + 1] for i, a in enumerate(argv[:-1]) if a == "--initialize-fields"]
    return any("settings" in field.split(",") for field in fields)


def _settings_in_flag(argv: list[str]) -> bool:
    """Whether a start carries the session's settings in ``--settings``. The wrapper
    records the argv it was given, before a launcher's own ``--settings``."""
    return any(a == "--settings" or a.startswith("--settings=") for a in argv)


#: The Claude delivery scenarios run on one worker, one after another, as the lane runs them.
_CLAUDE_DELIVERY_GROUP = "claude-settings-delivery"


def _claude_scenario(tmp_path_factory: pytest.TempPathFactory, mode: str) -> dict:
    """One Claude delivery scenario's run behind the *mode* wrapper (``PROBE_CLAUDE_CLI``),
    bounded by half the test's own timeout so a stalled run names its scenario."""
    return _run("claude", tmp_path_factory, claude_cli=mode, run_s=default_timeout())


def _claude_turn(run: dict) -> list[list[str]]:
    """The run's Claude Code session starts, once its turn reached the loopback model.

    The adapter's ``claude auth status --json`` probe is left out: it passes the
    session's settings in ``--settings`` on every release, and a failure there only
    leaves the reported sign-in unrefreshed (``auth-status-reporter.js``)."""
    assert "request" in run, f"claude: no model request: {run.get('turn_error')}"
    starts = [argv for argv in run["claude_starts"] if "auth" not in argv]
    assert starts, "claude: the wrapper recorded no Claude Code session start"
    return starts


def test_the_claude_wrapper_names_an_adapter_outside_an_npm_install(tmp_path):
    """A shim outside ``node_modules`` has no agent SDK beside it: the driver says which
    variable to fix instead of stopping on ``StopIteration``."""
    shim = tmp_path / "claude-agent-acp"
    shim.write_text("#!/bin/sh\n", encoding="utf-8")
    script = (
        "import runpy, sys; "
        f"sys.argv = ['drive.py', 'claude', {str(tmp_path)!r}]; "
        f"runpy.run_path({str(PROBE_DIR / 'drive.py')!r}, run_name='probe')"
        "['wrap_claude_code']('record')"
    )
    env = {**os.environ, "HOME": str(tmp_path), "CLAUDE_AGENT_ACP_BIN": str(shim)}
    completed = subprocess.run(
        # -B and the temp cwd: the driver imports its sibling stub_model, whose bytecode
        # cache would otherwise land in the checkout.
        [sys.executable, "-B", "-c", script],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
    )
    assert completed.returncode == 1, completed.stderr
    assert "CLAUDE_AGENT_ACP_BIN" in completed.stderr
    assert "StopIteration" not in completed.stderr


@pytest.mark.real_adapter
@pytest.mark.xdist_group(_CLAUDE_DELIVERY_GROUP)
def test_claude_session_settings_go_over_stdin(tmp_path_factory):
    """No session settings on the command line, so their size cannot fail the spawn
    with ``E2BIG``."""
    starts = _claude_turn(_claude_scenario(tmp_path_factory, "record"))
    assert all(_settings_over_stdin(argv) for argv in starts), starts
    assert not any(_settings_in_flag(argv) for argv in starts), starts


@pytest.mark.real_adapter
@pytest.mark.xdist_group(_CLAUDE_DELIVERY_GROUP)
def test_claude_behind_a_launcher_that_adds_settings_still_runs_its_turn(tmp_path_factory):
    """Claude Code refuses stdin settings beside the launcher's ``--settings``,
    and the session starts again with them in the flag."""
    starts = _claude_turn(_claude_scenario(tmp_path_factory, "adds-settings"))
    assert _settings_over_stdin(starts[0]), starts
    assert _settings_in_flag(starts[-1]), starts
    assert not _settings_over_stdin(starts[-1]), starts


@pytest.mark.real_adapter
@pytest.mark.xdist_group(_CLAUDE_DELIVERY_GROUP)
def test_claude_code_without_stdin_settings_still_runs_its_turn(tmp_path_factory):
    """A Claude Code older than 2.1.328 has no ``--initialize-fields=settings``."""
    starts = _claude_turn(_claude_scenario(tmp_path_factory, "old-cli"))
    assert _settings_over_stdin(starts[0]), starts
    assert _settings_in_flag(starts[-1]) and not _settings_over_stdin(starts[-1]), starts


@pytest.mark.real_adapter
@pytest.mark.xdist_group(_CLAUDE_DELIVERY_GROUP)
def test_a_resumed_claude_chat_behind_such_a_launcher_loads_its_session(tmp_path_factory):
    """claude-agent-acp starts Claude Code for ``session/load`` as for ``session/new``,
    so the launcher refuses the resume over stdin, and the next attempt loads the same
    session in the flag."""
    run = _claude_scenario(tmp_path_factory, "resume-adds-settings")
    assert (run["resumed"], run["resumed_session"]) == (True, run["first_session"]), run
    starts = [a for a in run["claude_starts"] if "auth" not in a][run["first_starts"] :]
    resumes = [a for a in starts if any(x.startswith("--resume") for x in a)]
    assert resumes and _settings_over_stdin(resumes[0]), starts
    assert _settings_in_flag(resumes[-1]) and not _settings_over_stdin(resumes[-1]), starts
    assert sum(1 for a in starts if _settings_over_stdin(a)) <= 2, starts


def _load_drive(monkeypatch, tmp_path, backend: str):
    """``drive.py`` as a module, with the argv and home its own process would have."""
    import importlib.util

    monkeypatch.setattr(sys, "argv", ["drive.py", backend, str(tmp_path)])
    monkeypatch.setattr(sys, "path", list(sys.path))  # drive.py prepends its own dir
    monkeypatch.setenv("HOME", str(tmp_path))
    spec = importlib.util.spec_from_file_location("probe_drive", PROBE_DIR / "drive.py")
    drive = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(drive)
    return drive


def test_a_start_that_stalls_once_reaches_crews_own_retry(monkeypatch, tmp_path):
    """Crew's client starts a fresh process when a harness never answers. No timer of
    the driver's may end the run before that, or one stalled start fails every check
    that reads the run. The loop's clock is moved, so no real time passes."""
    import asyncio
    import inspect

    import kiro_crew.acp.client as client_mod
    from kiro_crew.acp.client_timeouts import _INIT_TIMEOUT
    from kiro_crew.acp.transport_errors import AcpTimeoutError

    drive = _load_drive(monkeypatch, tmp_path, "goose")
    monkeypatch.setattr(drive, "TOOLLESS", True)  # no probe servers to wait for
    monkeypatch.setenv("PROBE_NO_TURN", "1")
    client = client_mod.AcpClient(work_dir=tmp_path, acp_backend="goose")
    loop = asyncio.new_event_loop()
    real_time, skipped, starts = loop.time, [], []

    async def spawn():
        starts.append("spawn")

    async def initialize():
        # Each start spends the client's whole window; only the first is a stall.
        skipped.append(_INIT_TIMEOUT)
        for _ in range(3):  # loop passes in which an expired timer would cancel this
            await asyncio.sleep(0)
        if len(starts) == 1:
            raise AcpTimeoutError(message="ACP session/new timed out")

    async def nothing():
        return None

    monkeypatch.setattr(loop, "time", lambda: real_time() + sum(skipped))
    monkeypatch.setattr(client, "_spawn", spawn)
    monkeypatch.setattr(client, "_initialize_session", initialize)
    for name in ("_snapshot_process_tree", "_cleanup_failed_live_spawn", "shutdown"):
        monkeypatch.setattr(client, name, nothing)
    monkeypatch.setattr(client_mod, "AcpClient", lambda **_kwargs: client)
    try:
        assert loop.run_until_complete(drive.drive_client()) == {}
    finally:
        loop.close()

    assert starts == ["spawn", "spawn"]
    # The run's lost-run ceiling leaves room for both windows.
    assert inspect.signature(_run).parameters["run_s"].default > sum(skipped)


def test_the_codex_session_waits_for_every_mcp_server_before_its_turn(monkeypatch, tmp_path):
    """The probe's mount wait sees only the probe servers, so codex's own
    startup wait is what keeps a slow kirocrew-core's tools on the measured request.
    The driver asks for it on top of whatever meta the client already sends."""
    from types import SimpleNamespace

    drive = _load_drive(monkeypatch, tmp_path, "codex")

    calls = []

    def own(method, params, agent, **kwargs):
        calls.append(method)
        return {**params, "_meta": {"own": 1}}, agent

    harness = SimpleNamespace(session_request=own)
    drive.await_codex_mcp_startup(harness)

    new, agent = harness.session_request("session/new", {"cwd": "w"}, "a", agent_capabilities={})
    assert (new, agent) == (
        {
            "cwd": "w",
            "_meta": {"own": 1, "mcpStartupAwaitTimeoutMs": drive.CODEX_MCP_STARTUP_AWAIT_MS},
        },
        "a",
    )
    # The driver's wrapper raises the cap on session/new only.
    load, _ = harness.session_request("session/load", {"cwd": "w"}, "a", agent_capabilities={})
    assert load == {"cwd": "w", "_meta": {"own": 1}}
    assert calls == ["session/new", "session/load"]
    # The wait must end before the runtime's own session/new budget floor does.
    from kiro_crew.acp.runtime_start import _SESSION_NEW_TIMEOUT

    assert drive.CODEX_MCP_STARTUP_AWAIT_MS / 1000 < _SESSION_NEW_TIMEOUT


@pytest.mark.real_adapter
@pytest.mark.parametrize(("backend", "scenario"), SMOKE_CASES, ids=SMOKE_CASE_IDS)
def test_the_harness_passes_the_smoke_scenario(backend, scenario, tmp_path_factory):
    """One supported Zed-style scenario on the real harness.

    ``harness_smoke.py`` says what each scenario asserts. A ``skipped`` result for one
    of these supported pairs is a failure rather than an accepted lane result."""
    run = _run(backend, tmp_path_factory, script="harness_smoke.py")
    scenarios = run["scenarios"]
    assert "error" not in scenarios, f"{backend}: the session failed: {scenarios['error']}"
    result = scenarios.get(scenario)
    assert result is not None, f"{backend}: {scenario} did not run: {sorted(scenarios)}"
    assert result["status"] == "pass", (
        f"{backend} {run.get('agent_version')}: {scenario} failed: {result['detail']}\n"
        f"model requests: {run.get('model_requests')}"
    )


#: The harnesses that share a process with the runtime fabric on, off Crew's own engine.
_SHARED_PROCESS_BACKENDS = ("claude", "codex", "deepseek", "goose")


@pytest.mark.real_adapter
@pytest.mark.parametrize("backend", _SHARED_PROCESS_BACKENDS)
def test_two_sessions_on_one_process_keep_their_same_named_servers_apart(backend, tmp_path_factory):
    """The recording behind ``ACP_BACKENDS_SAME_NAME_MCP_PER_SESSION``.

    Each step names how many calls the two ``note`` servers had answered by its end, so a
    call that reached the other session's server moves the wrong count.
    """
    from kiro_crew.agent_sdk.backends import (
        ACP_BACKENDS_SAME_NAME_MCP_PER_SESSION,
        CHAT_SHARING_MIN_VERSIONS,
    )
    from kiro_crew.mcp_hot_reload import parse_kiro_cli_version

    run = _run(backend, tmp_path_factory, script="shared_sessions.py")
    seen = [(row["step"], row["a"], row["b"]) for row in run["seen"]]
    assert seen == [
        ("a calls", 1, 0),
        ("b calls", 1, 1),
        ("both call", 2, 2),
        ("a calls after b closed", 3, 2),
        ("b calls after its restore", 3, 3),
    ], f"{backend}: a call did not reach its own session's server: {run}"
    stops = [row["stop"] for row in run["seen"]]
    assert stops == ["end_turn", "end_turn", ["end_turn", "end_turn"], "end_turn", "end_turn"], run
    assert run["restored_same_id"] is True, run
    # A start never waits for a neighbour's call to a server both declare alike
    # (at least one: dsh starts each server twice).
    assert run["held_when_answered"] is True and run["held_stop"] == "end_turn", run
    assert run["twins_started_by_the_answer"] >= 1, f"{backend}: the third session waited: {run}"
    assert backend in ACP_BACKENDS_SAME_NAME_MCP_PER_SESSION
    # The release measured is one the floor admits.
    assert (parse_kiro_cli_version(run["agent_version"]) or ()) >= CHAT_SHARING_MIN_VERSIONS[
        backend
    ], run["agent_version"]
