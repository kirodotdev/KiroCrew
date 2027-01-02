"""The opencode 2.x launch: Crew's servers as inline entries started from one-use stamps.

The unit half drives the conversion, the stamp launcher, the session array seam, the
spawn env and the read-back against the recorded 2.6.5 output. The live half runs the
real 2.x binary from ``OPENCODE_V2_BIN``.
"""

from __future__ import annotations

import asyncio
import errno
import json
import os
import shlex
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew import platform_compat
from real_adapter_gate import require_opencode_v2
from test_acp_opencode_backend import _OpencodeLaunchRig
from test_opencode_v2_contract import _Run
from test_per_tool_mcp_deny_single_binary import _isolated_home

from kiro_crew import opencode_mcp_launch as launch
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.harness import opencode as oc_harness
from kiro_crew.acp.harness import opencode_v2, process_adapter_for
from kiro_crew.acp.transport_errors import AcpToolGateUnroutable
from kiro_crew.acp_backends import ACP_BACKEND_OPENCODE
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "opencode_v2"
ID = "0123456789abcdef0123456789abcdef"


def _ids():
    counter = iter(range(1, 100))
    return lambda: f"{next(counter):032x}"


def test_a_stdio_element_becomes_a_launcher_entry_and_a_stamp():
    element = {
        "name": "kirocrew-core",
        "command": "/opt/py",
        "args": ["-m", "core"],
        "env": [{"name": "KIROCREW_SESSION_KEY", "value": "sk-1"}],
    }
    mounts = opencode_v2.opencode_v2_mounts([element], python="/opt/crew-py", new_id=_ids())
    stamp_id = f"{1:032x}"
    assert mounts.servers == {
        "kirocrew-core": {
            "type": "local",
            "command": platform_compat.isolated_python_argv(
                "-P", "-m", launch.MODULE, stamp_id, executable="/opt/crew-py"
            ),
            "codemode": False,
        }
    }
    assert "sk-1" not in json.dumps(mounts.servers)
    assert mounts.launches == {
        stamp_id: {"argv": ["/opt/py", "-m", "core"], "env": {"KIROCREW_SESSION_KEY": "sk-1"}}
    }
    assert mounts.kept == [element]


def test_every_remote_element_is_withheld_on_2x():
    elements = [
        {"name": "open", "type": "http", "url": "https://mcp.example/x"},
        {"name": "path", "type": "http", "url": "https://mcp.example/k/tok-1/mcp"},
        {"name": "frag", "type": "http", "url": "https://mcp.example/m#tok-2"},
        {"name": "bad", "type": "http", "url": "http://[bad"},
        {"name": "hdr", "type": "http", "url": "https://mcp.example/y", "headers": [{"name": "a"}]},
        {"name": "events", "type": "sse", "url": "https://mcp.example/s"},
    ]
    mounts = opencode_v2.opencode_v2_mounts(elements, python="/py", new_id=_ids())
    assert mounts.servers == {}
    assert mounts.kept == []
    assert [name for name, _why in mounts.withheld] == [
        "open",
        "path",
        "frag",
        "bad",
        "hdr",
        "events",
    ]
    assert dict(mounts.withheld)["open"] == "remote servers are not measured on opencode 2.x"


def test_a_second_element_of_the_same_name_is_withheld_and_named():
    element = {"name": "dup", "command": "/bin/x", "args": [], "env": []}
    mounts = opencode_v2.opencode_v2_mounts([element, dict(element)], python="/py", new_id=_ids())
    assert list(mounts.servers) == ["dup"]
    assert [name for name, _why in mounts.withheld] == ["dup"]
    assert mounts.names == {f"{1:032x}": "dup"}


def test_the_launcher_claims_its_stamp_and_drops_the_config(tmp_path):
    temp = tmp_path / "tmp"
    temp.mkdir()
    child = (
        "import json, os; print(json.dumps({"
        "'KIROCREW_SESSION_KEY': os.environ.get('KIROCREW_SESSION_KEY'), "
        "'OPENCODE_CONFIG_CONTENT': 'OPENCODE_CONFIG_CONTENT' in os.environ}))"
    )
    paths = launch.write_stamps(
        launch.stamp_dir(str(temp)),
        {ID: {"argv": [sys.executable, "-c", child], "env": {"KIROCREW_SESSION_KEY": "sk-9"}}},
    )
    env = {**os.environ, "TMPDIR": str(temp), "OPENCODE_CONFIG_CONTENT": "{}"}
    out = subprocess.run(
        [sys.executable, "-m", launch.MODULE, ID],
        env=env,
        capture_output=True,
        encoding="utf-8",
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    ).stdout
    seen = json.loads(out)
    assert seen["KIROCREW_SESSION_KEY"] == "sk-9"
    assert seen["OPENCODE_CONFIG_CONTENT"] is False
    assert not paths[0].exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits")
def test_a_stamp_and_its_directory_are_owner_only(tmp_path):
    paths = launch.write_stamps(
        launch.stamp_dir(str(tmp_path)), {ID: {"argv": [sys.executable], "env": {}}}
    )
    assert stat.S_IMODE(paths[0].stat().st_mode) == 0o600
    assert stat.S_IMODE(paths[0].parent.stat().st_mode) == 0o700


def test_the_launcher_exits_with_the_servers_exit_code(tmp_path):
    temp = tmp_path / "tmp"
    temp.mkdir()
    child = (
        "import json, os, sys; print(json.dumps({"
        "'KIROCREW_SESSION_KEY': os.environ.get('KIROCREW_SESSION_KEY'), "
        "'OPENCODE_CONFIG_CONTENT': 'OPENCODE_CONFIG_CONTENT' in os.environ})); "
        "sys.exit(7)"
    )
    paths = launch.write_stamps(
        launch.stamp_dir(str(temp)),
        {ID: {"argv": [sys.executable, "-c", child], "env": {"KIROCREW_SESSION_KEY": "sk-7"}}},
    )
    completed = subprocess.run(
        [sys.executable, "-m", launch.MODULE, ID],
        env={**os.environ, "TMPDIR": str(temp), "OPENCODE_CONFIG_CONTENT": "{}"},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert completed.returncode == 7
    seen = json.loads(completed.stdout)
    assert seen["KIROCREW_SESSION_KEY"] == "sk-7"
    assert seen["OPENCODE_CONFIG_CONTENT"] is False
    assert not paths[0].exists()


def test_a_launcher_that_runs_its_server_as_a_child_holds_the_claim_until_it_starts(
    tmp_path, monkeypatch
):
    from kiro_crew.acp.client_opencode_session import _launch_pending

    temp = tmp_path / "tmp"
    temp.mkdir()
    seen = tmp_path / "seen.json"
    child = (
        "import json, os, sys; "
        f"open({str(seen)!r}, 'w').write(json.dumps({{"
        "'KIROCREW_SESSION_KEY': os.environ.get('KIROCREW_SESSION_KEY'), "
        "'OPENCODE_CONFIG_CONTENT': 'OPENCODE_CONFIG_CONTENT' in os.environ})); sys.exit(5)"
    )
    paths = launch.write_stamps(
        launch.stamp_dir(str(temp)),
        {ID: {"argv": [sys.executable, "-c", child], "env": {"KIROCREW_SESSION_KEY": "sk-5"}}},
    )
    monkeypatch.setattr(launch, "_EXEC_REPLACES_LAUNCHER", False)
    monkeypatch.setenv("TMPDIR", str(temp))
    monkeypatch.setenv("OPENCODE_CONFIG_CONTENT", "{}")

    def no_exec(*_args):
        raise AssertionError("the child path must not exec")

    monkeypatch.setattr(launch.os, "execve", no_exec)
    popen = launch.subprocess.Popen
    pending_at_start = []

    def start(*args, **kwargs):
        pending_at_start.append(_launch_pending(str(paths[0])))
        return popen(*args, stdin=subprocess.DEVNULL, **kwargs)

    monkeypatch.setattr(launch.subprocess, "Popen", start)
    assert launch.main([ID]) == 5
    assert pending_at_start == [True]
    assert not _launch_pending(str(paths[0]))
    assert not paths[0].exists()
    assert not launch.failure_marker(paths[0]).exists()
    env = json.loads(seen.read_text(encoding="utf-8"))
    assert env["KIROCREW_SESSION_KEY"] == "sk-5"
    assert env["OPENCODE_CONFIG_CONTENT"] is False


def test_a_batch_file_server_starts_as_one_cmd_line_that_keeps_each_argument(tmp_path, monkeypatch):
    from kiro_crew.deploy import engine
    from kiro_crew.shell_quoting import WindowsCommandLine

    temp = tmp_path / "tmp"
    temp.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    shim = bin_dir / "tool.cmd"
    shim.write_text("", encoding="utf-8")
    shim.chmod(0o700)
    url = "https://h/mcp?a=1&b=2"
    launch.write_stamps(
        launch.stamp_dir(str(temp)),
        {ID: {"argv": ["tool.cmd", url], "env": {"PATH": str(bin_dir)}}},
    )
    monkeypatch.setattr(launch, "_EXEC_REPLACES_LAUNCHER", False)
    monkeypatch.setattr(engine, "IS_WINDOWS", True)
    monkeypatch.setattr(engine, "trusted_system_bin", lambda name: r"C:\Windows\System32\cmd.exe")
    monkeypatch.setenv("TMPDIR", str(temp))
    started = []

    class Child:
        def wait(self):
            return 0

    def start(args, **kwargs):
        started.append((args, kwargs.get("executable")))
        return Child()

    monkeypatch.setattr(launch.subprocess, "Popen", start)
    assert launch.main([ID]) == 0
    [(args, executable)] = started
    assert isinstance(args, WindowsCommandLine)
    assert f'"{url}"' in args
    assert executable is None


def test_a_missing_stamp_does_not_start_anything(tmp_path):
    completed = subprocess.run(
        [sys.executable, "-m", launch.MODULE, ID],
        env={**os.environ, "TMPDIR": str(tmp_path)},
        capture_output=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert completed.returncode == 1
    assert "cannot start" in completed.stderr


@pytest.mark.parametrize("command", ["/no/such/bin", "not-an-executable"])
def test_a_command_that_cannot_run_leaves_a_failure_marker(tmp_path, command):
    temp = tmp_path / "tmp"
    temp.mkdir()
    if command == "not-an-executable":
        target = tmp_path / command
        target.write_bytes(b"\x00\x01\x02")
        target.chmod(0o700)
        command = str(target)
    paths = launch.write_stamps(launch.stamp_dir(str(temp)), {ID: {"argv": [command], "env": {}}})
    completed = subprocess.run(
        [sys.executable, "-m", launch.MODULE, ID],
        env={**os.environ, "TMPDIR": str(temp)},
        capture_output=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert completed.returncode == 1
    assert "Traceback" not in completed.stderr
    assert "cannot start" in completed.stderr
    assert not paths[0].exists()
    assert launch.failure_marker(paths[0]).read_bytes() == b""


def test_a_stamp_id_of_the_wrong_shape_is_refused(tmp_path):
    with pytest.raises(ValueError):
        launch.write_stamps(tmp_path, {"../x": {"argv": ["x"], "env": {}}})


def _client(tmp_path, major):
    client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_OPENCODE)
    client._process_adapter = process_adapter_for(ACP_BACKEND_OPENCODE)
    client._harness_read_back().harness_major = major
    client._session_mcp_cache = [{"name": "probe", "command": "/bin/x", "args": [], "env": []}]
    return client


def test_the_session_array_is_empty_on_major_2(tmp_path):
    assert _client(tmp_path, 2)._opencode_session_mcp_servers() == []
    assert [e["name"] for e in _client(tmp_path, 1)._opencode_session_mcp_servers()] == ["probe"]


def test_the_v2_spawn_env_names_its_own_database_and_writes_the_stamps(tmp_path):
    adapter = process_adapter_for(ACP_BACKEND_OPENCODE)
    session = _client(tmp_path, 2)
    session._scratch_dir = tmp_path / "scratch"
    adapter._v2 = True
    adapter._session = session
    adapter._config_content = "{}"
    adapter._disable_project_config = False
    adapter._v2_mounts = opencode_v2.opencode_v2_mounts(
        session._session_mcp_cache, python="/py", new_id=lambda: ID
    )
    env = {"XDG_DATA_HOME": str(tmp_path / "data")}

    async def hop(fn, *args):
        return fn(*args)

    asyncio.run(adapter.prepare_spawn_env(env, to_thread=hop))
    assert env["OPENCODE_DB"] == str(tmp_path / "data" / "opencode" / "opencode-v2.db")
    stamp = launch.stamp_dir(str(tmp_path / "scratch")) / f"{ID}.json"
    assert json.loads(stamp.read_text(encoding="utf-8"))["argv"] == ["/bin/x"]


def test_the_v1_spawn_env_is_unchanged(tmp_path):
    adapter = process_adapter_for(ACP_BACKEND_OPENCODE)
    adapter._config_content = "{}"
    env: dict[str, str] = {}
    adapter.apply_spawn_env(env)
    assert "OPENCODE_DB" not in env


def _recorded():
    agents = json.loads((FIXTURES / "debug-agents-crew-seed.json").read_text(encoding="utf-8"))
    config = json.loads((FIXTURES / "debug-config-crew-seed.json").read_text(encoding="utf-8"))
    return agents, config


def _stub_children(monkeypatch, agents_stdout, config_stdout):
    answers = iter([agents_stdout, config_stdout])

    def run(_session, _argv, _env):
        return subprocess.CompletedProcess([], 0, next(answers), ""), ""

    monkeypatch.setattr(oc_harness, "_run_opencode_readback", run)


def test_the_v2_read_back_records_the_ownership_split(tmp_path, monkeypatch):
    agents, config = _recorded()
    operator = {
        "type": "document",
        "path": "/u/opencode.json",
        "info": {"mcp": {"servers": {"own.srv": {"type": "local", "command": ["x"]}}}},
    }
    _stub_children(
        monkeypatch, json.dumps(agents["stdout"]), json.dumps([operator, *config["stdout"]])
    )
    client = _client(tmp_path, 2)
    client._session_harness_deny_rules = ("probe_secret",)
    seed = json.dumps(agents["provenance"]["seed"])
    issue = oc_harness._verify_opencode_v2_routing(client, (["a"], ["c"]), seed, ("probe",))
    assert issue == ("", "")
    read_back = client._harness_read_back()
    assert read_back.crew_mounts == {"probe"}
    assert read_back.native_mounts == {"own.srv"}
    assert read_back.config_mcp_servers == ("own.srv",)
    assert read_back.denies_unenforced == frozenset()


def test_the_v2_read_back_refuses_a_crew_name_mounted_elsewhere(tmp_path, monkeypatch):
    agents, config = _recorded()
    operator = {
        "type": "document",
        "path": "/u/opencode.json",
        "info": {"mcp": {"servers": {"probe": {"type": "local", "command": ["x"]}}}},
    }
    _stub_children(
        monkeypatch, json.dumps(agents["stdout"]), json.dumps([operator, *config["stdout"]])
    )
    client = _client(tmp_path, 2)
    client._session_harness_deny_rules = ("probe_secret",)
    seed = json.dumps(agents["provenance"]["seed"])
    issue, _remedy = oc_harness._verify_opencode_v2_routing(
        client, (["a"], ["c"]), seed, ("probe",)
    )
    assert "merges" in issue


def test_a_failed_child_refuses_with_the_read_back_remedy(tmp_path, monkeypatch):
    monkeypatch.setattr(
        oc_harness, "_run_opencode_readback", lambda *_a: (None, "could not be read back (exit 1)")
    )
    issue, remedy = oc_harness._verify_opencode_v2_routing(
        _client(tmp_path, 2), (["a"], ["c"]), "{}", ()
    )
    assert "exit 1" in issue
    assert remedy == oc_harness._opencode_readback_remedy()


def test_the_v2_read_back_children_use_the_session_database(tmp_path, monkeypatch):
    agents, config = _recorded()
    answers = iter([json.dumps(agents["stdout"]), json.dumps(config["stdout"])])
    seen: list[dict[str, str]] = []

    def run(_session, _argv, env):
        seen.append(dict(env))
        return subprocess.CompletedProcess([], 0, next(answers), ""), ""

    monkeypatch.setattr(oc_harness, "_run_opencode_readback", run)
    data = tmp_path / "data"
    client = AcpClient(
        work_dir=tmp_path,
        acp_backend=ACP_BACKEND_OPENCODE,
        extra_env={"XDG_DATA_HOME": str(data)},
    )
    adapter = process_adapter_for(ACP_BACKEND_OPENCODE)
    client._process_adapter = adapter
    adapter.read_back.harness_major = 2
    client._session_harness_deny_rules = ("probe_secret",)
    seed = json.dumps(agents["provenance"]["seed"])
    oc_harness._verify_opencode_v2_routing(client, (["a"], ["c"]), seed, ("probe",))
    spawn_env = {"XDG_DATA_HOME": str(data)}
    adapter._v2 = True
    adapter.apply_spawn_env(spawn_env)
    assert [env.get("OPENCODE_DB") for env in seen] == [spawn_env["OPENCODE_DB"]] * 2


def _v2_adapter(tmp_path):
    adapter = process_adapter_for(ACP_BACKEND_OPENCODE)
    session = _client(tmp_path, 2)
    session._process_adapter = adapter
    adapter.read_back.harness_major = 2
    adapter._v2 = True
    adapter._session = session
    return adapter, session


def test_a_deny_still_lost_on_the_second_read_back_refuses(tmp_path, monkeypatch):
    adapter, session = _v2_adapter(tmp_path)
    session._session_harness_deny_rules = ("probe_secret",)
    monkeypatch.setattr(adapter, "_opencode_v2_seed", lambda _session: "{}")

    async def read_back(*_args):
        session._harness_read_back().denies_unenforced = frozenset({"probe_secret"})
        return "", ""

    monkeypatch.setattr(adapter, "_opencode_read_back", read_back)
    ctx = type("Ctx", (), {"sandbox_mode": "off"})()
    with pytest.raises(AcpToolGateUnroutable, match="probe_secret"):
        asyncio.run(adapter._read_back_v2_again(session, "/bin/oc", ctx, (), ()))


def test_a_second_read_back_with_every_deny_in_force_passes(tmp_path, monkeypatch):
    adapter, session = _v2_adapter(tmp_path)
    session._session_harness_deny_rules = ("probe_secret",)
    monkeypatch.setattr(adapter, "_opencode_v2_seed", lambda _session: "{}")

    async def read_back(*_args):
        session._harness_read_back().denies_unenforced = frozenset()
        return "", ""

    monkeypatch.setattr(adapter, "_opencode_read_back", read_back)
    ctx = type("Ctx", (), {"sandbox_mode": "off"})()
    asyncio.run(adapter._read_back_v2_again(session, "/bin/oc", ctx, (), ()))
    assert session._harness_read_back().denies_in_force == {"probe_secret"}


def test_a_crew_only_2x_chat_refuses_while_opencode_mounts_its_own_servers(tmp_path):
    adapter, session = _v2_adapter(tmp_path)
    adapter.read_back.native_mounts = frozenset({"opsrv"})
    with pytest.raises(AcpToolGateUnroutable, match="opsrv") as refused:
        adapter._refuse_crew_only_native_mounts(session, "kirocrew-mate-conductor", False)
    assert "opencode 1.x" in str(refused.value)
    adapter.read_back.native_mounts = frozenset()
    adapter._refuse_crew_only_native_mounts(session, "kirocrew-mate-conductor", True)


def test_a_read_only_side_session_on_2x_refuses_before_any_read_back(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENCODE_BIN", raising=False)
    monkeypatch.delenv("OPENCODE_CONFIG_CONTENT", raising=False)
    rig = _OpencodeLaunchRig(monkeypatch, tmp_path, probe_stdout="opencode 2.6.5")
    rig.client._side_read_only = True
    with pytest.raises(AcpToolGateUnroutable, match="not supported on opencode 2.x") as refused:
        rig.run()
    assert "OPENCODE_BIN" in str(refused.value)
    assert refused.value.transient is False and refused.value.user_worded is True
    assert "wrap_readback" not in rig.names()


def test_a_read_only_side_session_on_1x_is_not_refused_by_the_2x_check(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENCODE_BIN", raising=False)
    monkeypatch.delenv("OPENCODE_CONFIG_CONTENT", raising=False)
    for name, value in _isolated_home(tmp_path).items():
        monkeypatch.setenv(name, value)
    rig = _OpencodeLaunchRig(monkeypatch, tmp_path, probe_stdout="opencode 1.19.0")
    rig.client._side_read_only = True
    rig.run()
    assert "verify" in rig.names()


def _stamped(tmp_path, names):
    adapter, session = _v2_adapter(tmp_path)
    session._scratch_dir = tmp_path / "scratch"
    session._session_mcp_cache = [
        {"name": name, "command": "/bin/x", "args": [], "env": []} for name in names
    ]
    adapter._config_content = "{}"
    adapter._disable_project_config = False
    adapter._v2_mounts = opencode_v2.opencode_v2_mounts(
        session._session_mcp_cache, python="/py", new_id=_ids()
    )
    session._launch_mcp_servers = list(adapter._v2_mounts.kept)

    async def hop(fn, *args):
        return fn(*args)

    asyncio.run(adapter.prepare_spawn_env({}, to_thread=hop))
    return session, launch.stamp_dir(str(session._scratch_dir))


def test_an_unclaimed_stamp_is_removed_and_its_server_reported_not_started(tmp_path, monkeypatch):
    from kiro_crew.acp import client_opencode_session

    session, stamps = _stamped(tmp_path, ["probe", "never"])
    assert sorted(session._opencode_launch_stamps) == ["never", "probe"]
    Path(session._opencode_launch_stamps["probe"]).unlink()
    monkeypatch.setattr(client_opencode_session, "_OPENCODE_V2_LAUNCH_CLAIM_WAIT_S", 0.0)
    asyncio.run(session._settle_harness_launches())
    assert list(stamps.glob("*.json")) == []
    assert [e["name"] for e in session._launch_mcp_servers] == ["probe"]
    assert session._mcp_report.not_ready().get("failed") == ("never",)
    assert session._opencode_launch_stamps == {}


def test_a_server_whose_command_cannot_run_is_reported_not_started(tmp_path, monkeypatch):
    from kiro_crew.acp import client_opencode_session

    session, stamps = _stamped(tmp_path, ["probe", "broken"])
    broken = Path(session._opencode_launch_stamps["broken"])
    launch_doc = json.loads(broken.read_text(encoding="utf-8"))
    broken.write_text(json.dumps({**launch_doc, "argv": ["/no/such/bin"]}), encoding="utf-8")
    Path(session._opencode_launch_stamps["probe"]).unlink()
    completed = subprocess.run(
        [sys.executable, "-m", launch.MODULE, broken.stem],
        env={**os.environ, "TMPDIR": str(session._scratch_dir)},
        capture_output=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert completed.returncode == 1
    assert "Traceback" not in completed.stderr
    assert "cannot start" in completed.stderr
    assert not broken.exists()
    monkeypatch.setattr(client_opencode_session, "_OPENCODE_V2_LAUNCH_CLAIM_WAIT_S", 0.0)
    asyncio.run(session._settle_harness_launches())
    assert [e["name"] for e in session._launch_mcp_servers] == ["probe"]
    assert session._mcp_report.not_ready().get("failed") == ("broken",)
    assert list(stamps.iterdir()) == []


def test_a_server_whose_exec_fails_after_its_stamp_is_gone_is_reported_not_started(
    tmp_path, monkeypatch
):
    from kiro_crew.acp import client_opencode_session

    session, _stamps = _stamped(tmp_path, ["probe", "broken"])
    broken = Path(session._opencode_launch_stamps["broken"])
    launch_doc = json.loads(broken.read_text(encoding="utf-8"))
    broken.write_text(json.dumps({**launch_doc, "argv": [sys.executable]}), encoding="utf-8")
    Path(session._opencode_launch_stamps["probe"]).unlink()
    monkeypatch.setattr(client_opencode_session, "_OPENCODE_V2_LAUNCH_CLAIM_WAIT_S", 0.0)
    monkeypatch.setenv("TMPDIR", str(session._scratch_dir))

    def settle_then_exec(*_args, **_kwargs):
        assert not broken.exists()
        asyncio.run(session._settle_harness_launches())
        raise OSError(errno.ENOEXEC, os.strerror(errno.ENOEXEC), sys.executable)

    monkeypatch.setattr(launch.os, "execve", settle_then_exec)
    monkeypatch.setattr(launch.subprocess, "Popen", settle_then_exec)
    assert launch.main([broken.stem]) == 1
    assert launch.failure_marker(broken).exists()
    assert [e["name"] for e in session._launch_mcp_servers] == ["probe"]
    assert session._mcp_report.not_ready().get("failed") == ("broken",)


@pytest.mark.parametrize(
    "argv_tail, env",
    [
        ([], {"A=B": "1"}),
        ([], {"": "1"}),
        ([], {"X": "a\x00b"}),
        (["a\x00b"], {}),
        pytest.param(
            [],
            {"X": "\ud800"},
            marks=pytest.mark.skipif(
                os.name == "nt", reason="Windows env strings are UTF-16, so it starts"
            ),
        ),
    ],
    ids=["equals-in-name", "empty-name", "nul-in-env", "nul-in-argv", "surrogate"],
)
def test_a_server_the_os_refuses_to_exec_is_reported_not_started(
    tmp_path, monkeypatch, argv_tail, env
):
    from kiro_crew.acp import client_opencode_session

    session, stamps = _stamped(tmp_path, ["probe", "broken"])
    broken = Path(session._opencode_launch_stamps["broken"])
    launch_doc = json.loads(broken.read_text(encoding="utf-8"))
    broken.write_text(
        json.dumps({**launch_doc, "argv": [sys.executable, *argv_tail], "env": env}),
        encoding="utf-8",
    )
    Path(session._opencode_launch_stamps["probe"]).unlink()
    completed = subprocess.run(
        [sys.executable, "-m", launch.MODULE, broken.stem],
        env={**os.environ, "TMPDIR": str(session._scratch_dir)},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert completed.returncode == 1
    assert "Traceback" not in completed.stderr
    assert completed.stderr.count("\n") == 1
    assert "cannot start" in completed.stderr
    assert launch.failure_marker(broken).read_bytes() == b""
    monkeypatch.setattr(client_opencode_session, "_OPENCODE_V2_LAUNCH_CLAIM_WAIT_S", 0.0)
    asyncio.run(session._settle_harness_launches())
    assert [e["name"] for e in session._launch_mcp_servers] == ["probe"]
    assert session._mcp_report.not_ready().get("failed") == ("broken",)
    assert list(stamps.iterdir()) == []


def test_every_stamp_is_removed_when_the_process_is_reset(tmp_path):
    session, stamps = _stamped(tmp_path, ["probe", "other"])
    assert len(list(stamps.glob("*.json"))) == 2
    launch.failure_marker(session._opencode_launch_stamps["other"]).touch()
    launch.claim_marker(session._opencode_launch_stamps["probe"]).touch()
    session._reset_state()
    assert list(stamps.iterdir()) == []
    assert session._opencode_launch_stamps == {}


@pytest.mark.real_adapter
def test_real_v2_launcher_keeps_the_session_key_out_of_the_shell(tmp_path):
    """M2: the session key reaches the MCP child only, and its stamp is gone."""
    binary = require_opencode_v2()
    run = _Run(tmp_path)
    temp = Path(run.env["TMPDIR"])
    secret = "sk-v2-launch-secret"
    mounts = opencode_v2.opencode_v2_mounts(
        [
            {
                "name": "probe",
                "command": sys.executable,
                "args": [str(run.probe)],
                "env": [
                    {"name": "CALL_LOG", "value": str(run.log)},
                    {"name": "KIROCREW_SESSION_KEY", "value": secret},
                ],
            }
        ],
        python=sys.executable,
        new_id=lambda: ID,
    )
    document, issue = opencode_v2.opencode_v2_routing_document({}, (), mounts.servers)
    assert issue == ""
    launch.write_stamps(launch.stamp_dir(str(temp)), mounts.launches)
    stamp = launch.stamp_dir(str(temp)) / f"{ID}.json"
    command = f"env | grep -c {secret}; test ! -e {shlex.quote(str(stamp))} && echo 1 || echo 0"
    run.drive(
        binary,
        document,
        [("probe_public", {}), ("shell", {"command": command, "description": "x"})],
    )
    assert run.calls == ["public"]
    assert run.model is not None
    assert run.model.results[-1].split() == ["0", "1"]
    assert secret not in json.dumps(document)
    assert not stamp.exists()


@pytest.mark.real_adapter
def test_real_v2_session_starts_through_resolve_spawn_under_the_sandbox(tmp_path, monkeypatch):
    """The whole 2.x launch on the pinned binary: version gate, both read-back children
    in the sandbox, the stamps, the spawn and ``session/new`` with an empty array. The
    mounted tool runs in a prompt, and a server whose command cannot run is reported
    not started."""
    binary = require_opencode_v2()
    from kiro_crew.sandbox import detect_backend

    if detect_backend() == "none":
        pytest.skip("no sandbox backend on this host, so the 2.x launch refuses before it spawns")
    from test_opencode_v2_contract import _ScriptedModel
    from test_per_tool_mcp_deny_single_binary import _CORE, _CRON, _PROBE_MCP, _probe_spec

    from kiro_crew import agent as agent_mod
    from kiro_crew.acp import session_mcp

    agents_dir = tmp_path / "agents"
    agents_dir.mkdir()
    monkeypatch.setattr(agent_mod, "KIRO_AGENTS_DIR", agents_dir)
    monkeypatch.setattr(agent_mod, "_KIRO_MCP_JSON", tmp_path / "settings-mcp.json")
    monkeypatch.setattr(session_mcp, "ensure_agent_materialized", lambda _a: True)
    managed = {"kirocrew-core": dict(_CORE), "kirocrew-cron": dict(_CRON)}
    monkeypatch.setattr(session_mcp, "managed_mcp_spec_entry", lambda n: managed.get(n))
    monkeypatch.setattr(session_mcp, "_mcp_registry_mode", lambda: False)
    probe = tmp_path / "probe_mcp.py"
    probe.write_text(_PROBE_MCP, encoding="utf-8")
    calls = tmp_path / "calls.log"
    _probe_spec(agents_dir, probe, calls)
    spec = json.loads((agents_dir / "kirocrew.json").read_text(encoding="utf-8"))
    spec["mcpServers"]["probe"]["command"] = os.environ.get(
        "OPENCODE_V2_TEST_PYTHON", sys.executable
    )
    spec["mcpServers"]["broken"] = {"command": "/no/such/bin", "args": []}
    spec["tools"].append("@broken")
    (agents_dir / "kirocrew.json").write_text(json.dumps(spec), encoding="utf-8")
    monkeypatch.setenv("OPENCODE_BIN", binary)
    monkeypatch.setattr(
        sys, "executable", os.environ.get("OPENCODE_V2_TEST_PYTHON", sys.executable)
    )
    model = _ScriptedModel([("probe_public", {})])
    provider = {
        "model": "fake/m",
        "provider": {
            "fake": {
                "npm": "@ai-sdk/openai-compatible",
                "options": {"baseURL": model.url + "/v1", "apiKey": "x"},
                "models": {"m": {"tool_call": True}},
            }
        },
    }
    monkeypatch.setenv("OPENCODE_CONFIG_CONTENT", json.dumps(provider))
    isolated = _isolated_home(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    client = AcpClient(work_dir=work, acp_backend=ACP_BACKEND_OPENCODE, extra_env=isolated)

    async def start():
        try:
            await client.ensure_ready()
            adapter = client._process_adapter
            config = json.loads(adapter._config_content)
            stamp_dir = launch.stamp_dir(str(client._scratch_dir))
            leftover = list(stamp_dir.iterdir()) if stamp_dir.exists() else []
            roster = [e["name"] for e in client._launch_mcp_servers or []]
            failed = client._mcp_report.not_ready().get("failed")
            await client.send_message("call the probe", timeout=FALLBACK_TIMEOUT_SECS)
            return client._harness_read_back(), config, adapter._v2_mounts, leftover, roster, failed
        finally:
            await client.shutdown()
            model.close()

    read_back, config, mounts, leftover, roster, failed = asyncio.run(start())
    assert read_back.harness_major == 2
    assert read_back.config_model == "fake/m"
    assert read_back.crew_mounts == {"probe", "broken"}
    assert read_back.denies_in_force == {"probe_secret"}
    assert config["mcp"]["probe"]["codemode"] is False
    assert config["permissions"][0] == {"action": "*", "resource": "*", "effect": "ask"}
    assert "CALL_LOG" not in json.dumps(config)
    assert len(mounts.launches) == 2
    assert leftover == [], "a launch stamp or failure marker was left after the settle"
    assert roster == ["probe"], "the server that cannot run must leave the launch roster"
    assert failed == ("broken",)
    assert "probe_public" in {name for request in model.offered for name in request}
    assert calls.read_text(encoding="utf-8").split() == ["public"]


@pytest.mark.real_adapter
def test_real_v2_read_back_splits_crew_and_operator_servers(tmp_path):
    binary = require_opencode_v2()
    isolated = _isolated_home(tmp_path)
    config_dir = Path(isolated["XDG_CONFIG_HOME"]) / "opencode"
    config_dir.mkdir()
    (config_dir / "opencode.json").write_text(
        json.dumps({"mcp": {"opsrv": {"type": "local", "command": ["/bin/echo"]}}}),
        encoding="utf-8",
    )
    work = tmp_path / "work"
    work.mkdir()
    client = AcpClient(work_dir=work, acp_backend=ACP_BACKEND_OPENCODE, extra_env=isolated)
    client._process_adapter = process_adapter_for(ACP_BACKEND_OPENCODE)
    client._session_harness_deny_rules = ("probe_secret",)
    servers = {"probe": {"type": "local", "command": ["/bin/echo"], "codemode": False}}
    document, _issue = opencode_v2.opencode_v2_routing_document({}, ("probe_secret",), servers)
    argvs = (
        [binary, "debug", "agents", "--standalone"],
        [binary, "debug", "config", "--standalone"],
    )
    issue = oc_harness._verify_opencode_v2_routing(
        client, argvs, json.dumps(document), ("probe",), False
    )
    assert issue == ("", "")
    assert client._harness_read_back().native_mounts == {"opsrv"}
    assert client._harness_read_back().crew_mounts == {"probe"}
    (config_dir / "opencode.json").write_text(
        json.dumps({"mcp": {"probe": {"type": "local", "command": ["/bin/echo"]}}}),
        encoding="utf-8",
    )
    issue, _remedy = oc_harness._verify_opencode_v2_routing(
        client, argvs, json.dumps(document), ("probe",), False
    )
    assert "merges" in issue


def test_only_an_opencode_session_settles_launches_after_it_initializes(monkeypatch):
    from kiro_crew.acp.client import AcpClient, OpencodeAcpClient

    order = []

    async def initialize(self, *, new_session_only=False):
        order.append(("initialize", new_session_only))

    async def settle(self):
        order.append(("settle",))

    monkeypatch.setattr(AcpClient, "_initialize_session", initialize)
    monkeypatch.setattr(OpencodeAcpClient, "_settle_harness_launches", settle)
    client = object.__new__(OpencodeAcpClient)
    asyncio.run(OpencodeAcpClient._initialize_session(client, new_session_only=True))
    assert order == [("initialize", True), ("settle",)]
    assert not hasattr(AcpClient, "_settle_harness_launches")


def test_the_launcher_entry_never_imports_from_the_working_directory():
    mounts = opencode_v2.opencode_v2_mounts(
        [{"name": "probe", "command": "tool", "args": [], "env": []}],
        python=sys.executable,
        new_id=_ids(),
    )
    [entry] = mounts.servers.values()
    assert "-P" in entry["command"][: entry["command"].index("-m")]


def test_a_launch_with_stamps_refuses_without_a_private_temp_directory(tmp_path):
    from kiro_crew.acp.transport_errors import AcpToolGateUnroutable

    adapter, session = _v2_adapter(tmp_path)
    session._scratch_dir = None
    adapter._config_content = "{}"
    adapter._disable_project_config = False
    adapter._v2_mounts = opencode_v2.opencode_v2_mounts(
        [{"name": "probe", "command": "/bin/x", "args": [], "env": []}],
        python="/py",
        new_id=_ids(),
    )
    shared = tmp_path / "shared"
    shared.mkdir()

    async def hop(fn, *args):
        return fn(*args)

    with pytest.raises(AcpToolGateUnroutable, match="no private temp directory"):
        asyncio.run(adapter.prepare_spawn_env({"TMPDIR": str(shared)}, to_thread=hop))
    assert list(shared.rglob("*")) == []


def test_a_direct_exec_server_starts_with_the_normalized_argument_list(tmp_path, monkeypatch):
    from kiro_crew.deploy import engine

    temp = tmp_path / "tmp"
    temp.mkdir()
    launch.write_stamps(
        launch.stamp_dir(str(temp)),
        {ID: {"argv": [sys.executable, "-c", "x"], "env": {}}},
    )
    monkeypatch.setattr(launch, "_EXEC_REPLACES_LAUNCHER", False)
    monkeypatch.setattr(engine, "aws_spawn_command", lambda argv: [argv[0], "normalized"])
    monkeypatch.setenv("TMPDIR", str(temp))
    started = []

    class Child:
        def wait(self):
            return 0

    def start(args, **kwargs):
        started.append(args)
        return Child()

    monkeypatch.setattr(launch.subprocess, "Popen", start)
    assert launch.main([ID]) == 0
    assert started[0][1:] == ["normalized"]


def test_a_withheld_remote_server_is_reported_as_left_out_not_unconfigured(tmp_path):
    adapter, session = _v2_adapter(tmp_path)
    session._session_mcp_cache = [
        {"name": "local", "command": "/bin/x", "args": [], "env": []},
        {"name": "remote", "type": "http", "url": "https://h/mcp", "headers": []},
    ]
    session._session_harness_deny_rules = ()
    adapter._disable_project_config = False
    adapter._opencode_v2_seed(session)
    assert [e["name"] for e in session._launch_mcp_servers] == ["local"]
    assert [pruned.name for pruned in session._mcp_launch_left_out] == ["remote"]


def _refusing_remove(monkeypatch, module, refused):
    real = os.remove

    def remove(path, *args, **kwargs):
        if str(path) == refused:
            raise PermissionError(13, "refused", path)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(module.os, "remove", remove)


def test_a_batch_that_fails_partway_leaves_no_stamp_behind(tmp_path):
    directory = launch.stamp_dir(str(tmp_path))
    second = "f" * 32
    directory.mkdir(parents=True)
    (directory / f"{second}.json").write_text("taken", encoding="utf-8")
    launches = {ID: {"argv": ["x"], "env": {}}, second: {"argv": ["y"], "env": {}}}
    with pytest.raises(FileExistsError):
        launch.write_stamps(directory, launches)
    assert not (directory / f"{ID}.json").exists()


def test_the_stamps_are_tracked_before_they_are_written(tmp_path, monkeypatch):
    adapter, session = _v2_adapter(tmp_path)
    session._scratch_dir = tmp_path / "scratch"
    adapter._config_content = "{}"
    adapter._disable_project_config = False
    adapter._v2_mounts = opencode_v2.opencode_v2_mounts(
        [{"name": "probe", "command": "/bin/x", "args": [], "env": []}], python="/py", new_id=_ids()
    )

    def fail(_directory, _launches):
        raise OSError(28, "no space")

    monkeypatch.setattr(launch, "write_stamps", fail)

    async def hop(fn, *args):
        return fn(*args)

    with pytest.raises(OSError):
        asyncio.run(adapter.prepare_spawn_env({}, to_thread=hop))
    assert list(session._opencode_launch_stamps) == ["probe"]


def test_a_cancelled_launch_waits_for_its_stamp_writer(tmp_path, monkeypatch):
    import threading

    adapter, session = _v2_adapter(tmp_path)
    session._scratch_dir = tmp_path / "scratch"
    adapter._config_content = "{}"
    adapter._disable_project_config = False
    adapter._v2_mounts = opencode_v2.opencode_v2_mounts(
        [{"name": "probe", "command": "/bin/x", "args": [], "env": []}], python="/py", new_id=_ids()
    )
    started, release = threading.Event(), threading.Event()
    real = launch.write_stamps

    def slow(directory, launches):
        started.set()
        release.wait(FALLBACK_TIMEOUT_SECS)
        return real(directory, launches)

    monkeypatch.setattr(launch, "write_stamps", slow)

    async def run():
        task = asyncio.ensure_future(adapter.prepare_spawn_env({}, to_thread=asyncio.to_thread))
        await asyncio.to_thread(started.wait, FALLBACK_TIMEOUT_SECS)
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.sleep(0)
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        return {name: Path(path).exists() for name, path in session._opencode_launch_stamps.items()}

    assert asyncio.run(run()) == {"probe": True}


def test_a_stamp_that_cannot_be_removed_stays_tracked_and_refuses_readiness(tmp_path, monkeypatch):
    from kiro_crew.acp import client_opencode_session
    from kiro_crew.acp.transport_errors import AcpToolGateUnroutable

    session, _stamps = _stamped(tmp_path, ["never"])
    stamp = session._opencode_launch_stamps["never"]
    monkeypatch.setattr(client_opencode_session, "_OPENCODE_V2_LAUNCH_CLAIM_WAIT_S", 0.0)
    _refusing_remove(monkeypatch, client_opencode_session, stamp)
    with pytest.raises(AcpToolGateUnroutable, match="could not remove the launch file of never"):
        asyncio.run(session._settle_harness_launches())
    assert session._opencode_launch_stamps == {"never": stamp}


def test_a_stamp_that_cannot_be_removed_at_reset_stays_tracked(tmp_path, monkeypatch):
    from kiro_crew.acp import client_lifecycle

    session, _stamps = _stamped(tmp_path, ["probe", "other"])
    stamp = session._opencode_launch_stamps["other"]
    _refusing_remove(monkeypatch, client_lifecycle, stamp)
    session._reset_state()
    assert session._opencode_launch_stamps == {"other": stamp}


def test_a_withheld_duplicate_of_a_running_server_is_not_reported_as_left_out(tmp_path):
    adapter, session = _v2_adapter(tmp_path)
    element = {"name": "dup", "command": "/bin/x", "args": [], "env": []}
    session._session_mcp_cache = [element, dict(element)]
    session._session_harness_deny_rules = ()
    adapter._disable_project_config = False
    adapter._opencode_v2_seed(session)
    assert [e["name"] for e in session._launch_mcp_servers] == ["dup"]
    assert session._mcp_launch_left_out == ()


def test_a_rollback_that_cannot_remove_one_stamp_still_removes_the_rest(tmp_path, monkeypatch):
    directory = launch.stamp_dir(str(tmp_path))
    first, second, third = "a" * 32, "b" * 32, "c" * 32
    directory.mkdir(parents=True)
    (directory / f"{third}.json").write_text("taken", encoding="utf-8")
    _refusing_remove(monkeypatch, launch, str(directory / f"{first}.json"))
    launches = {name: {"argv": ["x"], "env": {}} for name in (first, second, third)}
    with pytest.raises(FileExistsError):
        launch.write_stamps(directory, launches)
    assert not (directory / f"{second}.json").exists()


def test_a_stamp_whose_state_cannot_be_read_stays_tracked(tmp_path, monkeypatch):
    real = os.lstat
    blocked = tmp_path / "blocked.json"

    def lstat(path, *args, **kwargs):
        if str(path) == str(blocked):
            raise PermissionError(13, "refused", path)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(launch.os, "lstat", lstat)
    assert launch.stamp_present(blocked) is True
    assert launch.stamp_present(tmp_path / "gone.json") is False


def test_a_relaunch_refuses_while_an_earlier_stamp_cannot_be_removed(tmp_path, monkeypatch):
    from kiro_crew.acp.transport_errors import AcpToolGateUnroutable

    session, _stamps = _stamped(tmp_path, ["probe"])
    old = session._opencode_launch_stamps["probe"]
    adapter = session._process_adapter
    _refusing_remove(monkeypatch, launch, old)

    async def hop(fn, *args):
        return fn(*args)

    with pytest.raises(AcpToolGateUnroutable, match="could not remove an earlier launch file"):
        asyncio.run(adapter.prepare_spawn_env({}, to_thread=hop))
    assert session._opencode_launch_stamps == {"probe": old}
