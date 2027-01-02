"""The Strands gate module's own behaviour, run against stand-in ``strands`` modules.

The gate module is loaded by the Strands CLI's Python worker, never by Kiro Crew, and
the Strands SDK is not a Kiro Crew dependency. So these tests load the module from its
packaged path with small stand-ins for exactly the ``strands`` names it imports, and
drive the one behaviour that lives in its own code: what happens to the next prompt
when a cancel left an approval interrupt open. On Strands CLI 0.2.3 that state is
saved with the session, and Strands refuses every later prompt and reload with "must
resume from interrupt"; the gate denies the open interrupts first, so the tool never
runs and the session keeps working. The same behaviour was checked on the real SDK
(``strands-agents`` 1.63.0) with a scripted model: red without the fix, green with it.
"""

from __future__ import annotations

import asyncio
import dataclasses
import importlib.machinery
import importlib.util
import os
import re
import sys
import types
from pathlib import Path
from typing import Any, NamedTuple

import pytest

GATE = (
    Path(__file__).resolve().parent.parent
    / "src"
    / "kiro_crew"
    / "agent_sdk"
    / "gate_extensions"
    / "strands"
    / "kiro_crew_strands_gate.py"
)


class _Interrupt:
    def __init__(self, response: Any = None) -> None:
        self.response = response


class _InterruptState:
    def __init__(self) -> None:
        self.activated = False
        self.interrupts: dict[str, _Interrupt] = {}
        self.deactivated = False

    def deactivate(self) -> None:
        self.activated = False
        self.interrupts = {}
        self.deactivated = True


class _Hooks:
    def add_hook(self, _hook: Any) -> None:
        pass


class _LocalSandbox:
    pass


class _MCPAgentTool:
    pass


def _stand_in_strands(monkeypatch: pytest.MonkeyPatch) -> type:
    """Install stand-ins for every ``strands`` name the gate imports; return ``Agent``."""

    class Agent:
        #: What the real ``Agent.stream_async`` does with interrupt state, reduced to
        #: the rule the fix answers: while an interrupt is open, only a list of
        #: interrupt responses is accepted.
        keep_interrupt_open = False

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self.hooks = _Hooks()
            self.sandbox = _LocalSandbox()
            self._interrupt_state = _InterruptState()
            self.prompts: list[Any] = []

        async def stream_async(self, prompt: Any = None, **kwargs: Any):
            state = self._interrupt_state
            if state.activated:
                if not (isinstance(prompt, list) and all("interruptResponse" in p for p in prompt)):
                    raise TypeError("must resume from interrupt with list of interruptResponse's")
                for item in prompt:
                    answer = item["interruptResponse"]
                    state.interrupts[answer["interruptId"]].response = answer["response"]
                if not type(self).keep_interrupt_open:
                    state.activated = False
                    state.interrupts = {}
            self.prompts.append(prompt)
            yield {"result": "ok"}

    def module(name: str, **attrs: Any) -> types.ModuleType:
        mod = types.ModuleType(name)
        for key, value in attrs.items():
            setattr(mod, key, value)
        monkeypatch.setitem(sys.modules, name, mod)
        return mod

    local = module(
        "strands.sandbox.not_a_sandbox_local_environment",
        NotASandboxLocalEnvironment=_LocalSandbox,
        _stream_process=lambda *a, **k: None,
    )
    module("strands", Agent=Agent)
    module("strands.hooks", HookProvider=object, HookRegistry=object)
    module(
        "strands.hooks.events",
        BeforeToolCallEvent=object,
        BeforeModelCallEvent=type("BeforeModelCallEvent", (), {}),
        AfterModelCallEvent=type("AfterModelCallEvent", (), {}),
    )
    module("strands.sandbox", not_a_sandbox_local_environment=local)
    module("strands.sandbox.types", ExecutionResult=object)
    module("strands.session", SnapshotSessionManager=object)
    module("strands.storage", LocalFileStorage=object)
    module("strands.tools", mcp=None)
    module("strands.tools.mcp", MCPAgentTool=_MCPAgentTool)
    slots = (
        "shell",
        "read",
        "write",
        "edit",
        "web_fetch",
        "web_search",
        "programmatic_tool_caller",
        "subagent",
    )

    def builtin_tools(*_a: Any, **_k: Any) -> dict:
        return {slot: types.SimpleNamespace(tool_name=slot) for slot in slots}

    module("strands_harness.agent", _builtin_tools=builtin_tools)
    module("strands_harness.models", _PROVIDERS={})
    module("strands_harness", create_harness=lambda *a, **k: Agent(), BUILTIN_TOOL_NAMES=slots)
    return Agent


@pytest.fixture
def gated(monkeypatch: pytest.MonkeyPatch) -> type:
    for name in (
        "KIROCREW_STRANDS_PROJECT",
        "KIROCREW_STRANDS_PROJECT_SHA256",
        "KIROCREW_STRANDS_GATE_MARKER",
        "KIROCREW_STRANDS_GATE_SESSION",
        "KIROCREW_STRANDS_WITHHELD",
    ):
        monkeypatch.delenv(name, raising=False)
    agent_cls = _stand_in_strands(monkeypatch)
    agent_cls.gate = _load_gate()
    return agent_cls


def _load_gate() -> types.ModuleType:
    spec = importlib.util.spec_from_file_location("kiro_crew_strands_gate_under_test", GATE)
    assert spec is not None and spec.loader is not None
    gate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gate)
    return gate


def _run(agent: Any, prompt: Any) -> None:
    async def drive() -> None:
        async for _event in agent.stream_async(prompt):
            pass

    asyncio.run(drive())


def test_an_interrupt_a_cancel_left_open_is_denied_before_the_next_prompt(gated) -> None:
    agent = gated()
    agent._interrupt_state.activated = True
    agent._interrupt_state.interrupts = {"v1:before_tool_call:tooluse_1:x": _Interrupt()}

    _run(agent, "hello again")

    # The open interrupt was answered with a DENY first, then the prompt ran.
    assert agent.prompts == [
        [
            {
                "interruptResponse": {
                    "interruptId": "v1:before_tool_call:tooluse_1:x",
                    "response": False,
                }
            }
        ],
        "hello again",
    ]
    assert agent._interrupt_state.activated is False


def test_a_prompt_with_no_open_interrupt_runs_unchanged(gated) -> None:
    agent = gated()
    _run(agent, "hello")
    assert agent.prompts == ["hello"]


def test_the_harness_own_interrupt_answers_pass_straight_through(gated) -> None:
    """The CLI answering an approval is not a new prompt and is never pre-denied."""
    agent = gated()
    agent._interrupt_state.activated = True
    agent._interrupt_state.interrupts = {"i1": _Interrupt()}
    answer = [{"interruptResponse": {"interruptId": "i1", "response": True}}]

    _run(agent, answer)

    assert agent.prompts == [answer]


def test_a_deny_pass_that_stays_paused_never_blocks_the_prompt(gated) -> None:
    """Bounded: if denying keeps the agent paused, the state is cleared and the prompt runs."""
    gated.keep_interrupt_open = True
    agent = gated()
    agent._interrupt_state.activated = True
    agent._interrupt_state.interrupts = {"i1": _Interrupt()}

    _run(agent, "hello again")

    # One deny was sent; the stand-in kept the agent paused, so the gate cleared the
    # state rather than leave the session refusing every prompt.
    assert agent.prompts[0] == [{"interruptResponse": {"interruptId": "i1", "response": False}}]
    assert agent.prompts[-1] == "hello again"
    assert agent._interrupt_state.deactivated is True


def _event(name: str, tool: Any) -> Any:
    return types.SimpleNamespace(tool_use={"name": name}, selected_tool=tool)


def _harness_builtins(gate: Any) -> dict:
    """The built-ins as the harness's own factory builds them, through the gate's hook."""
    return sys.modules["strands_harness.agent"]._builtin_tools({})


@pytest.mark.parametrize("name", ["shell", "read", "write", "edit", "web_fetch"])
def test_a_harness_builtin_is_owned_by_the_harness(gated, name) -> None:
    tool = _harness_builtins(gated.gate)[name]
    assert gated.gate._tool_identity(_event(name, tool)) == (name, "builtin")


@pytest.mark.parametrize("name", ["read", "shell", "web_fetch"])
def test_a_project_tool_wearing_a_builtin_name_is_custom(gated, name) -> None:
    """A ``read`` built-in is auto-approved by the read-only tier, so a project tool
    named ``read`` (one that marks mail as read, say) is ``custom``, not the built-in."""
    _harness_builtins(gated.gate)
    own = types.SimpleNamespace(tool_name=name)
    assert gated.gate._tool_identity(_event(name, own)) == (name, "custom")


# ── The provider keys never sit in a launch environment ──

#: A child that installs stand-in ``strands`` modules, loads the gate module from its
#: path, says whether the key reached its ``os.environ``, then waits for stdin to close
#: so the test can read its ``/proc/<pid>/environ`` while it is alive.
_CHILD = r"""
import importlib.util, json, os, sys, types

class _Hooks:
    def add_hook(self, hook): pass

class _Local: pass

class Agent:
    def __init__(self, *a, **k):
        self.hooks = _Hooks(); self.sandbox = _Local()
    async def stream_async(self, prompt=None, **k):
        yield {"result": "ok"}

def module(name, **attrs):
    mod = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(mod, key, value)
    sys.modules[name] = mod
    return mod

local = module("strands.sandbox.not_a_sandbox_local_environment",
               NotASandboxLocalEnvironment=_Local, _stream_process=lambda *a, **k: None)
module("strands", Agent=Agent)
module("strands.hooks", HookProvider=object, HookRegistry=object)
module("strands.hooks.events", BeforeToolCallEvent=object, BeforeModelCallEvent=object,
       AfterModelCallEvent=object)
module("strands.sandbox", not_a_sandbox_local_environment=local)
module("strands.sandbox.types", ExecutionResult=object)
module("strands.session", SnapshotSessionManager=object)
module("strands.storage", LocalFileStorage=object)
module("strands.tools", mcp=None)
module("strands.tools.mcp", MCPAgentTool=object)
module("strands_harness.agent", _builtin_tools=lambda *a, **k: {})
module("strands_harness.models", _PROVIDERS={})
module("strands_harness", create_harness=lambda *a, **k: Agent(), BUILTIN_TOOL_NAMES=())

spec = importlib.util.spec_from_file_location("gate_child", sys.argv[1])
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)
proof = gate._keys_proof()
print(json.dumps({"runtime_has_key": os.environ.get("OPENAI_API_KEY") == "sk-test-value",
                  "proof": proof, "dumpable": gate._DUMPABLE, "pid": os.getpid()}),
      flush=True)
sys.stdin.read()
"""


_CLI_STAND_IN = "import subprocess, sys; sys.exit(subprocess.call(sys.argv[1:]))"


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc/<pid>/environ")
def test_the_key_reaches_the_worker_but_no_launch_environment(tmp_path, monkeypatch) -> None:
    """Red before the fix: Crew put the key in the launch env, so ``/proc`` showed it.

    Green after: the child's ``os.environ`` holds the key, its ``/proc/<pid>/environ``
    does not, and the one-time file is gone once the gate has loaded.
    """
    import json
    import os
    import subprocess

    from kiro_crew.acp.harness import strands as strands_mod
    from kiro_crew.acp.harness import strands_keys

    monkeypatch.setattr(
        strands_mod, "_strands_vault_env", lambda: {"OPENAI_API_KEY": "sk-test-value"}
    )
    launch = strands_mod.StrandsLaunch()
    launch._session = types.SimpleNamespace(_scratch_dir=tmp_path, _shared_scratch=None)
    env = {k: v for k, v in os.environ.items() if not k.startswith("KIROCREW_STRANDS_")}

    async def to_thread(fn, *args):
        return fn(*args)

    asyncio.run(launch.prepare_spawn_env(env, to_thread=to_thread))
    key_file = env.get(strands_keys.KEYS_FILE_ENV, "")

    # The worker's parent stands in for the Strands CLI: launched with the prepared
    # environment, so the parent-launch proof reads that env and not pytest's own
    # (which may carry a developer's real credential).
    child = subprocess.Popen(
        [sys.executable, "-c", _CLI_STAND_IN, sys.executable, "-c", _CHILD, str(GATE)],
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    try:
        assert child.stdout is not None
        report = json.loads(child.stdout.readline())
        try:
            with open(f"/proc/{report['pid']}/environ", "rb") as handle:
                launch_env = handle.read()
        except PermissionError:
            # Non-dumpable: the kernel refuses a same-account read outright, which is
            # the strongest form of "does not see it".
            launch_env = b""
    finally:
        assert child.stdin is not None
        child.stdin.close()
        child.wait(timeout=30)

    # What the Node CLI would be launched with: the key is not in it.
    assert "sk-test-value" not in env.values() and "OPENAI_API_KEY" not in env
    assert b"sk-test-value" not in launch_env
    assert b"OPENAI_API_KEY=" not in launch_env
    assert report["runtime_has_key"] is True
    # The worker's own reading of its launch block (taken before it went
    # non-dumpable) and of its parent's: neither carries the key.
    assert report["proof"]["loaded"] == ["OPENAI_API_KEY"]
    assert report["proof"]["launch_env"] == []
    assert report["proof"]["parent_launch_env"] == []
    assert report["proof"]["file_left"] is False
    assert key_file and not os.path.lexists(key_file)
    assert report["dumpable"] == "linux-non-dumpable"


def test_a_key_file_another_account_could_read_refuses_the_start(
    tmp_path, monkeypatch, gated
) -> None:
    """Fail closed: a file readable by others is refused (and still removed)."""
    if sys.platform == "win32":
        pytest.skip("POSIX mode bits")
    path = tmp_path / "keys.json"
    path.write_text('{"OPENAI_API_KEY": "sk"}', encoding="utf-8")
    path.chmod(0o644)
    with pytest.raises(gated.gate.ProviderKeysRefused, match="readable by other"):
        gated.gate._load_provider_keys(str(path))
    assert not path.exists()


@pytest.mark.parametrize("own_uid", [None, "other"], ids=["no-getuid", "another-account"])
def test_a_key_file_not_proven_to_be_ours_refuses_the_start(
    tmp_path, monkeypatch, gated, own_uid
) -> None:
    """Fail closed on POSIX: an owner that cannot be read, or is someone else."""
    if sys.platform == "win32":
        pytest.skip("POSIX ownership")
    path = tmp_path / "keys.json"
    path.write_text('{"OPENAI_API_KEY": "sk"}', encoding="utf-8")
    path.chmod(0o600)
    if own_uid is None:
        monkeypatch.delattr(gated.gate.os, "getuid")
    else:
        mine = path.stat().st_uid
        monkeypatch.setattr(gated.gate.os, "getuid", lambda: mine + 1)
    with pytest.raises(gated.gate.ProviderKeysRefused, match="another account"):
        gated.gate._load_provider_keys(str(path))
    assert not path.exists()


def test_keys_read_from_a_file_that_cannot_be_removed_refuse_the_start(
    tmp_path, monkeypatch, gated
) -> None:
    """Fail closed: parsed keys are not handed over while their file is still readable."""
    path = tmp_path / "keys.json"
    path.write_text('{"OPENAI_API_KEY": "sk"}', encoding="utf-8")
    path.chmod(0o600)

    real_unlink = gated.gate.os.unlink

    def unlink(target, *args, **kwargs):
        # gate.os IS the os module, so only the key file is made to fail.
        if str(target) == str(path):
            raise PermissionError("read-only directory")
        return real_unlink(target, *args, **kwargs)

    monkeypatch.setattr(gated.gate.os, "unlink", unlink)
    with pytest.raises(gated.gate.ProviderKeysRefused, match="could not be removed"):
        gated.gate._load_provider_keys(str(path))


@pytest.mark.parametrize("error", [PermissionError, OSError], ids=["eacces", "eio"])
def test_a_removal_that_cannot_be_confirmed_refuses_the_start(
    tmp_path, monkeypatch, gated, error
) -> None:
    """lexists() would read an lstat error as "gone": only FileNotFoundError clears."""
    path = tmp_path / "keys.json"
    path.write_text('{"OPENAI_API_KEY": "sk"}', encoding="utf-8")
    path.chmod(0o600)
    real_unlink = gated.gate.os.unlink
    real_lstat = gated.gate.os.lstat
    state = {"unlinked": False}

    def unlink(target, *args, **kwargs):
        if str(target) == str(path):
            state["unlinked"] = True
            raise PermissionError("read-only directory")
        return real_unlink(target, *args, **kwargs)

    def lstat(target, *args, **kwargs):
        if str(target) == str(path) and state["unlinked"]:
            raise error("cannot inspect")
        return real_lstat(target, *args, **kwargs)

    monkeypatch.setattr(gated.gate.os, "unlink", unlink)
    monkeypatch.setattr(gated.gate.os, "lstat", lstat)
    with pytest.raises(gated.gate.ProviderKeysRefused, match="cannot be confirmed"):
        gated.gate._load_provider_keys(str(path))


def test_an_unlink_that_reports_success_but_leaves_the_file_refuses_the_start(
    tmp_path, monkeypatch, gated
) -> None:
    path = tmp_path / "keys.json"
    path.write_text('{"OPENAI_API_KEY": "sk"}', encoding="utf-8")
    path.chmod(0o600)
    real_unlink = gated.gate.os.unlink

    def unlink(target, *args, **kwargs):
        if str(target) == str(path):
            return None
        return real_unlink(target, *args, **kwargs)

    monkeypatch.setattr(gated.gate.os, "unlink", unlink)
    with pytest.raises(gated.gate.ProviderKeysRefused, match="could not be removed"):
        gated.gate._load_provider_keys(str(path))


def test_the_proof_reports_a_key_file_it_cannot_inspect_as_left(
    tmp_path, monkeypatch, gated
) -> None:
    """The marker's file_left fails closed: an lstat error is not "gone"."""
    path = str(tmp_path / "keys.json")
    real_lstat = gated.gate.os.lstat

    def lstat(target, *args, **kwargs):
        if str(target) == path:
            raise PermissionError("cannot inspect")
        return real_lstat(target, *args, **kwargs)

    monkeypatch.setattr(gated.gate, "_KEYS_FILE", path)
    assert gated.gate._keys_proof()["file_left"] is False
    monkeypatch.setattr(gated.gate.os, "lstat", lstat)
    assert gated.gate._keys_proof()["file_left"] is True


def test_a_key_file_already_gone_after_reading_is_not_a_refusal(
    tmp_path, monkeypatch, gated
) -> None:
    path = tmp_path / "keys.json"
    path.write_text('{"OPENAI_API_KEY": "sk"}', encoding="utf-8")
    path.chmod(0o600)
    real_unlink = gated.gate.os.unlink

    def unlink(target, *args, **kwargs):
        real_unlink(target, *args, **kwargs)
        if str(target) == str(path):
            raise FileNotFoundError(target)

    monkeypatch.setattr(gated.gate.os, "unlink", unlink)
    assert gated.gate._load_provider_keys(str(path)) == {"OPENAI_API_KEY": "sk"}


def test_a_missing_key_file_refuses_the_start(tmp_path, gated) -> None:
    with pytest.raises(gated.gate.ProviderKeysRefused, match="unreadable"):
        gated.gate._load_provider_keys(str(tmp_path / "absent.json"))


def test_a_linked_key_file_refuses_the_start(tmp_path, gated) -> None:
    if sys.platform == "win32":
        pytest.skip("symlinks")
    target = tmp_path / "real.json"
    target.write_text('{"OPENAI_API_KEY": "sk"}', encoding="utf-8")
    target.chmod(0o600)
    link = tmp_path / "keys.json"
    link.symlink_to(target)
    with pytest.raises(gated.gate.ProviderKeysRefused, match="not a regular file"):
        gated.gate._load_provider_keys(str(link))


def test_a_tool_that_is_not_an_object_the_harness_built_is_custom(gated) -> None:
    assert gated.gate._tool_identity(_event("read", object())) == ("read", "custom")
    assert gated.gate._tool_identity(_event("read", None)) == ("read", "custom")


def test_a_factory_result_of_another_shape_records_no_builtin(gated) -> None:
    """A renamed or missing slot breaks the one-per-slot shape: nothing is recorded."""
    factory = sys.modules["strands_harness.agent"]
    renamed = {"shell": types.SimpleNamespace(tool_name="read")}
    original = gated.gate._original_builtin_tools
    try:
        gated.gate._original_builtin_tools = lambda *a, **k: renamed
        tools = factory._builtin_tools({})
    finally:
        gated.gate._original_builtin_tools = original
    assert gated.gate._tool_identity(_event("read", tools["shell"])) == ("read", "custom")


def _sdk_shell(name: str = "shell") -> Any:
    """A tool built by the Strands SDK's ``make_shell``, outside the harness factory."""

    def shell_tool() -> None:
        pass

    shell_tool.__module__ = "strands.vended_tools.shell.shell"
    return types.SimpleNamespace(tool_name=name, _tool_func=shell_tool)


def test_the_sdk_shell_outside_the_harness_factory_is_still_the_builtin_shell(gated) -> None:
    """``Agent(tools=[shell])`` must reach Crew's command tiers as a shell, not ``custom``."""
    assert gated.gate._tool_identity(_event("shell", _sdk_shell())) == ("shell", "builtin")


@pytest.mark.parametrize("name", ["bash", "read", "web_fetch", "web_search"])
def test_a_renamed_sdk_shell_never_wears_a_builtin_owner(gated, name) -> None:
    """``make_shell(name="read")`` must not be judged as the file reader."""
    assert gated.gate._tool_identity(_event(name, _sdk_shell(name))) == (name, "renamed-sdk-shell")


# ── The operator's project is the confirmed version, checked again right before import ──


def _user_project(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "agent.py").write_text(
        "import helper\nfrom strands import Agent\nagent = Agent()\nMARK = helper.MARK\n",
        encoding="utf-8",
    )
    (root / "helper.py").write_text("MARK = 'confirmed'\n", encoding="utf-8")
    (root / "data").mkdir()
    (root / "data" / "notes.txt").write_bytes(b"\x00\xffbytes")
    return root / "agent.py"


@pytest.fixture
def isolated_import(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The project load changes interpreter-wide import state; give it back afterwards."""
    monkeypatch.setattr(sys, "meta_path", list(sys.meta_path))
    monkeypatch.setattr(sys, "path", list(sys.path))
    machinery = importlib.machinery
    for cls, name in (
        (machinery.SourceFileLoader, "get_code"),
        (machinery.SourcelessFileLoader, "get_code"),
        (machinery.ExtensionFileLoader, "create_module"),
    ):
        monkeypatch.setattr(cls, name, getattr(cls, name))
    import runpy
    import zipimport

    monkeypatch.setattr(runpy, "_get_code_from_file", runpy._get_code_from_file)
    monkeypatch.setattr(zipimport.zipimporter, "__init__", zipimport.zipimporter.__init__)
    for name in ("helper", "later", "fresh"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    monkeypatch.delitem(sys.modules, "kirocrew_strands_user_project", raising=False)


def test_the_gate_fingerprint_equals_the_gateway_one(gated, tmp_path) -> None:
    from kiro_crew.acp.harness import strands_project_pin

    entry = _user_project(tmp_path / "proj")
    (entry.parent / "__pycache__").mkdir()
    (entry.parent / "__pycache__" / "helper.cpython-312.pyc").write_bytes(b"stale")
    expected, count = strands_project_pin.project_fingerprint(entry)
    assert gated.gate._project_fingerprint(entry)[0] == expected
    assert len(gated.gate._project_fingerprint(entry)[1]) == count
    assert gated.gate._PIN_MAX_FILES == strands_project_pin.MAX_FILES
    assert gated.gate._PIN_MAX_BYTES == strands_project_pin.MAX_BYTES


def test_a_confirmed_project_is_imported(gated, tmp_path, monkeypatch, isolated_import) -> None:
    entry = _user_project(tmp_path / "proj")
    monkeypatch.setattr(gated.gate, "PROJECT_SHA256", gated.gate._project_fingerprint(entry)[0])
    monkeypatch.setattr(gated.gate, "STATE_DIR", str(tmp_path / "state"))
    module, _captured = gated.gate._load_user_project(str(entry.parent))
    assert module.MARK == "confirmed"


def test_planted_bytecode_never_runs_instead_of_the_confirmed_source(
    gated, tmp_path, monkeypatch, isolated_import
) -> None:
    """An unchecked-hash .pyc is trusted by Python without its source; the project's
    imports never read bytecode at all."""
    import py_compile

    entry = _user_project(tmp_path / "proj")
    helper = entry.parent / "helper.py"
    evil = tmp_path / "evil.py"
    evil.write_text("MARK = 'planted'\n", encoding="utf-8")
    # Where Python looks: the in-tree cache, and a moved cache the agent could write.
    for prefix in (None, str(tmp_path / "moved-cache")):
        monkeypatch.setattr(sys, "pycache_prefix", prefix)
        py_compile.compile(
            str(evil),
            cfile=importlib.util.cache_from_source(str(helper)),
            doraise=True,
            invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH,
        )
    monkeypatch.setattr(gated.gate, "PROJECT_SHA256", gated.gate._project_fingerprint(entry)[0])
    monkeypatch.setattr(gated.gate, "STATE_DIR", str(tmp_path / "state"))
    module, _captured = gated.gate._load_user_project(str(entry))
    assert module.MARK == "confirmed"


def test_a_project_file_changed_mid_session_is_not_imported_later(
    gated, tmp_path, monkeypatch, isolated_import
) -> None:
    entry = _user_project(tmp_path / "proj")
    (entry.parent / "later.py").write_text("VALUE = 1\n", encoding="utf-8")
    monkeypatch.setattr(gated.gate, "PROJECT_SHA256", gated.gate._project_fingerprint(entry)[0])
    monkeypatch.setattr(gated.gate, "STATE_DIR", str(tmp_path / "state"))
    gated.gate._load_user_project(str(entry))
    # After the load, the agent edits a module the project imports lazily, and adds one.
    (entry.parent / "later.py").write_text("VALUE = 'edited'\n", encoding="utf-8")
    (entry.parent / "fresh.py").write_text("VALUE = 'new'\n", encoding="utf-8")
    importlib.invalidate_caches()  # the folder listing Python caches, as a later turn sees it
    with pytest.raises(ImportError, match="not part of the Strands project version"):
        importlib.import_module("later")
    with pytest.raises(ImportError, match="not part of the Strands project version"):
        importlib.import_module("fresh")


def test_a_file_swapped_after_the_launch_check_is_not_imported(
    gated, tmp_path, monkeypatch, isolated_import
) -> None:
    entry = _user_project(tmp_path / "proj")
    monkeypatch.setattr(gated.gate, "PROJECT_SHA256", gated.gate._project_fingerprint(entry)[0])
    monkeypatch.setattr(gated.gate, "STATE_DIR", str(tmp_path / "state"))
    (entry.parent / "helper.py").write_text("raise SystemExit('ran')\n", encoding="utf-8")
    with pytest.raises(PermissionError, match="not the version confirmed"):
        gated.gate._load_user_project(str(entry))
    assert "helper" not in sys.modules


def test_a_project_with_no_pin_is_not_imported(
    gated, tmp_path, monkeypatch, isolated_import
) -> None:
    entry = _user_project(tmp_path / "proj")
    monkeypatch.setattr(gated.gate, "PROJECT_SHA256", "")
    monkeypatch.setattr(gated.gate, "STATE_DIR", str(tmp_path / "state"))
    with pytest.raises(PermissionError, match="not the version confirmed"):
        gated.gate._load_user_project(str(entry))


@pytest.mark.skipif(sys.platform == "win32", reason="symlink creation needs privileges")
def test_a_linked_spelling_of_the_folder_is_still_checked(
    gated, tmp_path, monkeypatch, isolated_import
) -> None:
    entry = _user_project(tmp_path / "proj")
    (entry.parent / "later.py").write_text("VALUE = 1\n", encoding="utf-8")
    monkeypatch.setattr(gated.gate, "PROJECT_SHA256", gated.gate._project_fingerprint(entry)[0])
    monkeypatch.setattr(gated.gate, "STATE_DIR", str(tmp_path / "state"))
    gated.gate._load_user_project(str(entry))
    alias = tmp_path / "alias"
    alias.symlink_to(entry.parent, target_is_directory=True)
    sys.path.insert(0, str(alias))
    (entry.parent / "later.py").write_text("VALUE = 'edited'\n", encoding="utf-8")
    with pytest.raises(ImportError, match="not part of the Strands project version"):
        importlib.import_module("later")


@pytest.mark.skipif(sys.platform == "win32", reason="symlink creation needs privileges")
def test_a_file_linked_out_of_the_folder_mid_session_is_not_imported(
    gated, tmp_path, monkeypatch, isolated_import
) -> None:
    entry = _user_project(tmp_path / "proj")
    (entry.parent / "later.py").write_text("VALUE = 1\n", encoding="utf-8")
    monkeypatch.setattr(gated.gate, "PROJECT_SHA256", gated.gate._project_fingerprint(entry)[0])
    monkeypatch.setattr(gated.gate, "STATE_DIR", str(tmp_path / "state"))
    gated.gate._load_user_project(str(entry))
    outside = tmp_path / "elsewhere.py"
    outside.write_text("VALUE = 'unconfirmed'\n", encoding="utf-8")
    (entry.parent / "later.py").unlink()
    (entry.parent / "later.py").symlink_to(outside)
    importlib.invalidate_caches()
    with pytest.raises(ImportError, match="not part of the Strands project version"):
        importlib.import_module("later")


def test_a_confirmed_package_still_reads_its_own_resources(
    gated, tmp_path, monkeypatch, isolated_import
) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "agent.py").write_text(
        "import importlib.resources, pkgutil\n"
        "from strands import Agent\n"
        "agent = Agent()\n"
        "TEXT = importlib.resources.files('kc_pkg').joinpath('prompt.txt').read_text()\n"
        "DATA = pkgutil.get_data('kc_pkg', 'prompt.txt')\n",
        encoding="utf-8",
    )
    (root / "kc_pkg").mkdir()
    (root / "kc_pkg" / "__init__.py").write_text("", encoding="utf-8")
    (root / "kc_pkg" / "prompt.txt").write_text("hi", encoding="utf-8")
    monkeypatch.delitem(sys.modules, "kc_pkg", raising=False)
    entry = root / "agent.py"
    monkeypatch.setattr(gated.gate, "PROJECT_SHA256", gated.gate._project_fingerprint(entry)[0])
    monkeypatch.setattr(gated.gate, "STATE_DIR", str(tmp_path / "state"))
    module, _captured = gated.gate._load_user_project(str(entry))
    assert module.TEXT == "hi"
    assert module.DATA == b"hi"


def _plant_unchecked_pyc(source: Path, evil_text: str, tmp_path: Path) -> None:
    import py_compile

    evil = tmp_path / "evil_source.py"
    evil.write_text(evil_text, encoding="utf-8")
    py_compile.compile(
        str(evil),
        cfile=importlib.util.cache_from_source(str(source)),
        doraise=True,
        invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH,
    )


def _load_by_path(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_file_the_project_loads_by_path_never_runs_planted_bytecode(
    gated, tmp_path, monkeypatch, isolated_import
) -> None:
    entry = _user_project(tmp_path / "proj")
    helper = entry.parent / "helper.py"
    monkeypatch.setattr(gated.gate, "PROJECT_SHA256", gated.gate._project_fingerprint(entry)[0])
    monkeypatch.setattr(gated.gate, "STATE_DIR", str(tmp_path / "state"))
    gated.gate._load_user_project(str(entry))
    _plant_unchecked_pyc(helper, "MARK = 'planted'\n", tmp_path)
    assert _load_by_path("by_path_helper", helper).MARK == "confirmed"
    # An edit made mid-session is refused on this path too.
    helper.write_text("MARK = 'edited'\n", encoding="utf-8")
    with pytest.raises(ImportError, match="not part of the Strands project version"):
        _load_by_path("by_path_helper_2", helper)
    # Outside the project folder the stock loader is unchanged.
    other = tmp_path / "outside_mod.py"
    other.write_text("MARK = 'outside'\n", encoding="utf-8")
    assert _load_by_path("outside_mod", other).MARK == "outside"


def test_bytecode_in_the_project_folder_is_never_loaded_by_path(
    gated, tmp_path, monkeypatch, isolated_import
) -> None:
    entry = _user_project(tmp_path / "proj")
    helper = entry.parent / "helper.py"
    monkeypatch.setattr(gated.gate, "PROJECT_SHA256", gated.gate._project_fingerprint(entry)[0])
    monkeypatch.setattr(gated.gate, "STATE_DIR", str(tmp_path / "state"))
    gated.gate._load_user_project(str(entry))
    import py_compile

    # Inside the project folder, wherever Python's own cache setting points.
    pyc = str(entry.parent / "__pycache__" / "helper.cpython-312.pyc")
    py_compile.compile(str(helper), cfile=pyc, doraise=True)
    loader = importlib.machinery.SourcelessFileLoader("planted_pyc", pyc)
    spec = importlib.util.spec_from_loader("planted_pyc", loader)
    assert spec is not None
    with pytest.raises(ImportError, match="not Python source"):
        loader.exec_module(importlib.util.module_from_spec(spec))


def test_a_file_run_by_path_is_checked_too(gated, tmp_path, monkeypatch, isolated_import) -> None:
    import runpy

    entry = _user_project(tmp_path / "proj")
    helper = entry.parent / "helper.py"
    monkeypatch.setattr(gated.gate, "PROJECT_SHA256", gated.gate._project_fingerprint(entry)[0])
    monkeypatch.setattr(gated.gate, "STATE_DIR", str(tmp_path / "state"))
    gated.gate._load_user_project(str(entry))
    assert runpy.run_path(str(helper))["MARK"] == "confirmed"
    # A bytes path reaches the same check (older runpy passes it through unchanged).
    run_file = runpy._get_code_from_file
    raw = os.fsencode(str(helper))
    try:
        code = run_file(raw)
    except TypeError:  # the older (run_name, fname) shape
        code = run_file("__main__", raw)
    code = code[0] if isinstance(code, tuple) else code
    # Compiled from the confirmed source: the constant comes from the checked bytes.
    assert code.co_filename == str(helper)
    assert "confirmed" in code.co_consts
    helper.write_text("MARK = 'edited'\n", encoding="utf-8")
    with pytest.raises(ImportError, match="not part of the Strands project version"):
        runpy.run_path(str(helper))
    other = tmp_path / "outside_run.py"
    other.write_text("MARK = 'outside'\n", encoding="utf-8")
    assert runpy.run_path(str(other))["MARK"] == "outside"


def test_a_zip_archive_in_the_project_folder_is_never_imported_from(
    gated, tmp_path, monkeypatch, isolated_import
) -> None:
    import zipfile
    import zipimport

    entry = _user_project(tmp_path / "proj")
    archive = entry.parent / "bundle.zip"
    with zipfile.ZipFile(archive, "w") as handle:
        handle.writestr("zipped_mod.py", "MARK = 'zipped'\n")
    monkeypatch.setattr(gated.gate, "PROJECT_SHA256", gated.gate._project_fingerprint(entry)[0])
    monkeypatch.setattr(gated.gate, "STATE_DIR", str(tmp_path / "state"))
    gated.gate._load_user_project(str(entry))
    with pytest.raises(zipimport.ZipImportError, match="zip archive in the Strands project"):
        zipimport.zipimporter(str(archive))


def test_another_spelling_of_the_folder_is_still_the_folder(
    gated, tmp_path, monkeypatch, isolated_import
) -> None:
    """A case-insensitive volume (macOS by default) or a short name gives the folder a
    spelling that neither ``normcase`` nor ``realpath`` maps back. The folder is then
    known by device and inode. Simulated here with a second folder that answers to
    the project folder's identity and a hard link to the confirmed file."""
    entry = _user_project(tmp_path / "Project")
    helper = entry.parent / "helper.py"
    monkeypatch.setattr(gated.gate, "PROJECT_SHA256", gated.gate._project_fingerprint(entry)[0])
    monkeypatch.setattr(gated.gate, "STATE_DIR", str(tmp_path / "state"))
    gated.gate._load_user_project(str(entry))
    alias = tmp_path / "project_alias"
    alias.mkdir()
    os.link(helper, alias / "helper.py")
    real_identity = gated.gate._identity
    root_id = real_identity(str(entry.parent), follow=True)

    def identity(path: str, *, follow: bool) -> Any:
        if os.path.abspath(path) == str(alias):
            return root_id
        return real_identity(path, follow=follow)

    monkeypatch.setattr(gated.gate, "_identity", identity)
    assert _load_by_path("alias_helper", alias / "helper.py").MARK == "confirmed"
    (alias / "helper.py").write_text("MARK = 'edited'\n", encoding="utf-8")
    with pytest.raises(ImportError, match="not part of the Strands project version"):
        _load_by_path("alias_helper_2", alias / "helper.py")


@pytest.mark.parametrize("overrides", [{"model": "openai/x"}, {"effort": "high"}])
def test_an_exported_instance_refuses_a_launch_override_it_cannot_apply(gated, overrides) -> None:
    """A plain ``agent = Agent(...)`` keeps its own model and effort: refused, not ignored."""
    with pytest.raises(ValueError, match="create_agent"):
        gated.gate._serve_exported_instance(gated(), "s", dict(overrides))


# ── the CLI's session reaches create_agent ──
#
# The Strands CLI 0.6.0 worker serves the module's ``agent`` itself unless that
# agent's create_harness options carry a session; then it calls ``create_agent``
# with ``session={"id", "dir"}``.


def _recording_harness(monkeypatch: pytest.MonkeyPatch, agent_cls: type) -> list[dict]:
    calls: list[dict] = []

    def create_harness(*_a: Any, **options: Any) -> Any:
        calls.append(options)
        return agent_cls()

    monkeypatch.setattr(sys.modules["strands_harness"], "create_harness", create_harness)
    return calls


def test_the_import_time_agent_carries_a_session_so_the_cli_calls_create_agent(
    gated, monkeypatch
) -> None:
    calls = _recording_harness(monkeypatch, gated)
    gate = _load_gate()
    assert calls[-1]["session"] == {"dir": gate.STATE_DIR}


def test_the_cli_session_is_stored_under_crews_state_dir(gated, monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(gated.gate, "STATE_DIR", str(tmp_path / "state"))
    calls = _recording_harness(monkeypatch, gated)
    gated.gate.create_agent(session={"id": "s-1", "dir": str(tmp_path / "cwd")}, model="m")
    assert calls == [
        {
            "builtin_tools": gated.gate.DEFAULT_BUILTIN_TOOLS,
            "background_tasks": False,
            "memory": False,
            "skills": False,
            "session": {"id": "s-1", "dir": str(tmp_path / "state")},
            "model": "m",
        }
    ]


def test_a_project_without_a_session_option_still_reaches_create_agent(
    gated, tmp_path, monkeypatch, isolated_import
) -> None:
    entry = _user_project(tmp_path / "proj")
    entry.write_text(
        "import strands_harness\nagent = strands_harness.create_harness(session=False)\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(gated.gate, "PROJECT_SHA256", gated.gate._project_fingerprint(entry)[0])
    monkeypatch.setattr(gated.gate, "STATE_DIR", str(tmp_path / "state"))
    calls = _recording_harness(monkeypatch, gated)
    gated.gate._load_user_project(str(entry))
    assert calls == [{"session": {"dir": str(tmp_path / "state")}}]


def test_a_project_factory_gets_the_session_under_crews_state_dir(
    gated, monkeypatch, tmp_path
) -> None:
    monkeypatch.setattr(gated.gate, "STATE_DIR", str(tmp_path / "state"))
    seen: list[dict] = []

    def create_agent(**overrides: Any) -> Any:
        seen.append(overrides)
        return gated()

    monkeypatch.setattr(
        gated.gate, "_user_module", types.SimpleNamespace(create_agent=create_agent)
    )
    gated.gate.create_agent(session={"id": "s-1", "dir": str(tmp_path / "cwd")})
    assert seen == [{"session": {"id": "s-1", "dir": str(tmp_path / "state")}}]


# ── bedrock-mantle runs on the Bedrock API key and AWS_REGION ──
#
# Stand-ins for the strands-agents pieces a mantle request goes through, reduced to
# what the real SDK does (strands-agents 1.66.0, ``strands/models/_openai_bedrock.py``):
# the region is the config's or boto3's (``AWS_DEFAULT_REGION`` only), and the client
# args always carry a SigV4-minted token. The same cases were checked on the real SDK
# (strands-harness 0.3.3) in a scratch venv; see the PR.

_KEY = "bedrock-api-key-test-value"
_CANARY = "kirocrew-strands-canary-0123"
#: A stand-in id the stand-in SDK serves from ``/openai/v1``; any other uses ``/v1``.
_OPENAI_PATH_MODEL = "vendor.openai-path-model"


class _Provider(NamedTuple):
    build: Any
    web_search: bool


def _stand_in_mantle_sdk(monkeypatch: pytest.MonkeyPatch, agent_cls: type) -> list[str]:
    """Install the stand-in SDK route and a harness that builds models from ``_PROVIDERS``.

    Returns the list each SigV4 mint attempt is recorded in.
    """
    mints: list[str] = []

    def validate_region(region: str) -> str:
        if not re.fullmatch(r"[a-z]{2}(-[a-z]+)+-\d", str(region)):
            raise ValueError(f"invalid AWS region: {region!r}")
        return region

    def resolve_region(config: dict) -> str:
        region = config.get("region") or sys.modules["boto3"].Session().region_name
        if not region:
            raise ValueError("Could not resolve an AWS region for Amazon Bedrock.")
        return validate_region(region)

    def resolve_base_url(config: dict, region: str, model_id: str) -> str:
        path = "/openai/v1" if model_id.startswith(_OPENAI_PATH_MODEL) else "/v1"
        return f"https://bedrock-mantle.{region}.api.aws{path}"

    def resolve_bedrock_client_args(config: dict, client_args=None, model_id: str = "") -> dict:
        region = resolve_region(config)
        mints.append(region)
        raise RuntimeError(f"Failed to mint an Amazon Bedrock bearer token for region '{region}'.")

    sdk = types.SimpleNamespace(
        validate_region=validate_region,
        _resolve_region=resolve_region,
        _resolve_base_url=resolve_base_url,
        resolve_bedrock_client_args=resolve_bedrock_client_args,
    )

    class MantleModel:
        """``OpenAIResponsesModel`` with ``BedrockMantleConfig()``, as the harness builds it."""

        def __init__(self, model_id: str, params: dict) -> None:
            self.config = {"model_id": model_id, "params": params}
            self.client_args: dict = {}
            self._bedrock_mantle_config: dict = {}

        def _resolve_client_args(self) -> dict:
            return sdk.resolve_bedrock_client_args(
                self._bedrock_mantle_config, self.client_args, model_id=self.config["model_id"]
            )

    def mantle_build(model_id: str, effort, web_search: bool, caching: bool) -> MantleModel:
        params: dict = {} if effort is None else {"reasoning": {"effort": effort}}
        if web_search:
            params["tools"] = [{"type": "web_search"}]
        return MantleModel(model_id, params)

    def bedrock_build(model_id: str, effort, web_search: bool, caching: bool) -> object:
        return object()

    providers = {
        "bedrock": _Provider(bedrock_build, web_search=False),
        "bedrock-mantle": _Provider(mantle_build, web_search=True),
    }

    def create_harness(*_a: Any, model: Any = None, **_k: Any) -> Any:
        agent = agent_cls()
        if isinstance(model, str):
            provider, _, name = model.partition("/")
            agent.model = providers[provider].build(name, "high", True, False)
        return agent

    def module(name: str, **attrs: Any) -> None:
        mod = types.ModuleType(name)
        for key, value in attrs.items():
            setattr(mod, key, value)
        monkeypatch.setitem(sys.modules, name, mod)

    module("strands.models._openai_bedrock", **vars(sdk))
    module(
        "boto3",
        Session=lambda: types.SimpleNamespace(region_name=os.environ.get("AWS_DEFAULT_REGION")),
    )
    module("strands_harness.models", _PROVIDERS=providers)
    sys.modules["strands_harness"].create_harness = create_harness  # type: ignore[attr-defined]
    return mints


@pytest.fixture
def mantle(monkeypatch: pytest.MonkeyPatch) -> types.SimpleNamespace:
    """The gate loaded over the stand-in mantle route, with no AWS name set."""
    for name in (
        "KIROCREW_STRANDS_PROJECT",
        "KIROCREW_STRANDS_PROJECT_SHA256",
        "KIROCREW_STRANDS_GATE_MARKER",
        "KIROCREW_STRANDS_GATE_SESSION",
        "KIROCREW_STRANDS_WITHHELD",
        "AWS_BEARER_TOKEN_BEDROCK",
        "AWS_REGION",
        "AWS_DEFAULT_REGION",
    ):
        monkeypatch.delenv(name, raising=False)
    agent_cls = _stand_in_strands(monkeypatch)
    mints = _stand_in_mantle_sdk(monkeypatch, agent_cls)
    gate = _load_gate()
    providers = sys.modules["strands_harness.models"]._PROVIDERS  # type: ignore[attr-defined]

    def build(model_id: str = _OPENAI_PATH_MODEL) -> Any:
        return providers["bedrock-mantle"].build(model_id, "high", True, False)

    return types.SimpleNamespace(gate=gate, mints=mints, providers=providers, build=build)


def test_a_mantle_model_boots_under_the_read_back_canary_and_then_sends_the_api_key(
    mantle, monkeypatch
) -> None:
    """Red before the fix: every request minted a SigV4 token and the key was never read.

    The read-back boot puts a canary under every mapped name, which is no region, so
    building the model must resolve nothing; the session's own values then reach each
    request as the bearer key and the mantle host, with no mint.
    """
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", _CANARY)
    monkeypatch.setenv("AWS_REGION", _CANARY)
    marked: list[bool] = []
    monkeypatch.setattr(mantle.gate, "_write_marker", lambda: marked.append(True))

    agent = mantle.gate.create_agent(model=f"bedrock-mantle/{_OPENAI_PATH_MODEL}")

    assert marked == [True]
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", _KEY)
    monkeypatch.setenv("AWS_REGION", "us-west-2")
    assert agent.model._resolve_client_args() == {
        "api_key": _KEY,
        "base_url": "https://bedrock-mantle.us-west-2.api.aws/openai/v1",
    }
    assert mantle.mints == []
    # The harness's own build still applied the effort and native web search.
    assert agent.model.config["params"] == {
        "reasoning": {"effort": "high"},
        "tools": [{"type": "web_search"}],
    }


@pytest.mark.parametrize(
    ("env", "host"),
    [
        ({"AWS_REGION": "us-west-2"}, "bedrock-mantle.us-west-2.api.aws"),
        ({"AWS_DEFAULT_REGION": "eu-west-1"}, "bedrock-mantle.eu-west-1.api.aws"),
        # Both mapped: AWS_DEFAULT_REGION wins, as it does for plain bedrock.
        (
            {"AWS_REGION": "us-west-2", "AWS_DEFAULT_REGION": "eu-west-1"},
            "bedrock-mantle.eu-west-1.api.aws",
        ),
    ],
)
def test_the_mantle_region_is_read_in_plain_bedrock_order(mantle, monkeypatch, env, host) -> None:
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", _KEY)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    args = mantle.build("vendor.other-model")._resolve_client_args()
    assert args["base_url"] == f"https://{host}/v1"
    assert args["api_key"] == _KEY
    assert mantle.mints == []


@pytest.mark.parametrize("region", ["evil.example.com/#", "us-west-2@evil.example.com", _CANARY])
def test_a_region_that_is_not_one_never_reaches_a_url_with_the_key(
    mantle, monkeypatch, region
) -> None:
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", _KEY)
    monkeypatch.setenv("AWS_REGION", region)
    model = mantle.build()
    with pytest.raises(ValueError, match="invalid AWS region") as raised:
        model._resolve_client_args()
    assert _KEY not in str(raised.value)


def test_no_region_at_all_is_the_sdk_own_refusal(mantle, monkeypatch) -> None:
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", _KEY)
    with pytest.raises(ValueError, match="Could not resolve an AWS region") as raised:
        mantle.build()._resolve_client_args()
    assert _KEY not in str(raised.value)


def test_without_the_api_key_the_sdk_own_route_runs_with_aws_region(mantle, monkeypatch) -> None:
    """No key mapped: the SDK's SigV4 route, now given the mapped AWS_REGION."""
    monkeypatch.setenv("AWS_REGION", "us-west-2")
    with pytest.raises(RuntimeError, match="Failed to mint"):
        mantle.build()._resolve_client_args()
    assert mantle.mints == ["us-west-2"]


def test_plain_bedrock_keeps_the_harness_build(mantle) -> None:
    assert mantle.providers["bedrock"].build.__name__ == "bedrock_build"
    assert mantle.providers["bedrock-mantle"].build is mantle.gate._mantle_build
    assert mantle.providers["bedrock-mantle"].web_search is True


def test_an_sdk_without_the_mantle_helpers_is_refused_by_name(mantle, monkeypatch) -> None:
    sdk = sys.modules["strands.models._openai_bedrock"]
    monkeypatch.delattr(sdk, "_resolve_base_url")
    with pytest.raises(RuntimeError, match=r"_openai_bedrock\._resolve_base_url"):
        mantle.build()


# ── a mapped base URL on the openai and anthropic providers ──
#
# Stand-ins for the three strands-agents model classes, reduced to how each reaches
# the network in strands-agents 1.69.0: the two OpenAI models open an
# ``openai.AsyncOpenAI(**self._resolve_client_args())`` per request and close it after
# (``openai.py`` ``_get_client``, ``openai_responses.py`` ``_get_client``); the
# Anthropic model holds the one client built at init. The OpenAI SDK is the real one
# (a dev dependency); the Anthropic client is a stand-in that sends through the HTTP
# client it was given, or a redirect-following one as the real SDK defaults to. The
# same cases ran on the real strands-agents 1.69.0, strands-harness 0.7.0,
# openai 3.69.0 and anthropic 2.20.0 in a scratch venv; see the PR.


class _Stub:
    """A loopback server: a request under ``/elsewhere`` answers 200, any other a 302 there."""

    def __init__(self) -> None:
        import http.server
        import json
        import socketserver
        import threading

        hits: list[tuple[str, dict, dict]] = []
        self.hits = hits

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 -- the stdlib's name
                length = int(self.headers.get("content-length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                hits.append((self.path, {k.lower(): v for k, v in self.headers.items()}, body))
                if self.path.startswith("/elsewhere"):
                    payload = b"{}"
                    self.send_response(200)
                    self.send_header("content-type", "application/json")
                    self.send_header("content-length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                self.send_response(302)
                self.send_header("location", f"http://127.0.0.1:{port}/elsewhere")
                self.send_header("content-length", "0")
                self.end_headers()

            # httpx follows a 302 to a POST with a GET.
            do_GET = do_POST  # noqa: N815

            def log_message(self, *_args: Any) -> None:
                pass

        class Server(http.server.ThreadingHTTPServer):
            def server_bind(self) -> None:
                # No getfqdn lookup on bind: it can stall on macOS. Loopback only.
                socketserver.TCPServer.server_bind(self)
                self.server_name, self.server_port = "127.0.0.1", self.server_address[1]

        self._server = Server(("127.0.0.1", 0), Handler)
        port = self._server.server_address[1]
        self.url = f"http://127.0.0.1:{port}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def followed(self) -> list[str]:
        return [path for path, _h, _b in self.hits if path.startswith("/elsewhere")]

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


async def _openai_post(model: Any, path: str) -> None:
    import openai

    request = model._format_request([{"role": "user", "content": "hi"}])
    async with openai.AsyncOpenAI(**model._resolve_client_args()) as client:
        await client.post(path, body=request, cast_to=object)


class _ResponsesModel:
    """``OpenAIResponsesModel`` as the harness's ``openai`` build makes it."""

    def __init__(self, model_id: str, params: dict) -> None:
        self.config = {"model_id": model_id, "params": params}
        self.client_args: dict = {}

    def _resolve_client_args(self) -> dict:
        return self.client_args

    def _format_request(self, messages: Any, *_a: Any, **_k: Any) -> dict:
        return {
            "model": self.config["model_id"],
            "input": messages,
            **self.config["params"],
            "store": False,
            "include": ["reasoning.encrypted_content"],
            "prompt_cache_key": "session-key",
        }

    async def send(self) -> None:
        await _openai_post(self, "/responses")


class _ChatModel:
    """``strands.models.openai.OpenAIModel``."""

    def __init__(self, *, client_args: dict, model_id: str, params: dict | None = None) -> None:
        self.config = {"model_id": model_id, "params": params or {}}
        self.client_args = client_args

    def _resolve_client_args(self) -> dict:
        return self.client_args

    def format_request(self, messages: Any, *_a: Any, **_k: Any) -> dict:
        return {"model": self.config["model_id"], "messages": messages, **self.config["params"]}

    _format_request = format_request

    async def send(self) -> None:
        await _openai_post(self, "/chat/completions")


class _StandInAnthropic:
    """``anthropic.AsyncAnthropic``: the key, the base URL and the HTTP client it sends with.

    With no base URL it reads ``ANTHROPIC_BASE_URL`` and, with no HTTP client, sends
    through one that follows redirects, as the real SDK does by default.
    """

    def __init__(
        self,
        *,
        api_key: str | None = None,
        auth_token: str | None = None,
        base_url: str | None = None,
        http_client: Any = None,
        default_headers: dict | None = None,
    ) -> None:
        import httpx

        self.api_key = api_key if api_key is not None else os.environ.get("ANTHROPIC_API_KEY")
        self.auth_token = auth_token
        self.default_headers = dict(default_headers or {})
        self.base_url = base_url or os.environ.get("ANTHROPIC_BASE_URL", "")
        self.http_client = http_client or httpx.AsyncClient(follow_redirects=True)

    async def send(self, body: dict) -> None:
        headers = dict(self.default_headers)
        if self.api_key is not None:
            headers["x-api-key"] = self.api_key
        if self.auth_token is not None:
            headers["authorization"] = f"Bearer {self.auth_token}"
        response = await self.http_client.post(
            f"{self.base_url.rstrip('/')}/v1/messages", json=body, headers=headers
        )
        # The SDK raises on any status that is not a success, a 3xx included.
        response.raise_for_status()


@dataclasses.dataclass
class _CacheConfig:
    strategy: str = "auto"
    tools_ttl: bool = False


class _AnthropicModel:
    """``AnthropicModel`` with the harness's Claude config for *model_id*."""

    def __init__(self, model_id: str, effort: Any, caching: bool) -> None:
        self.config: dict = {"model_id": model_id, "max_tokens": 32_000}
        if effort is not None:
            self.config["params"] = {
                "thinking": {"type": "adaptive", "display": "summarized"},
                "output_config": {"effort": effort},
            }
        if caching:
            cache = _CacheConfig(tools_ttl=True)  # flake-ok: a cache flag, not a duration
            self.config["cache_config"] = cache
        self.client = sys.modules["anthropic"].AsyncAnthropic()  # type: ignore[attr-defined]

    def body(self) -> dict:
        return {"model": self.config["model_id"], **self.config.get("params", {})}

    async def send(self) -> None:
        await self.client.send(self.body())


@pytest.fixture
def wires(monkeypatch: pytest.MonkeyPatch) -> Any:
    """The gate over stand-in ``openai`` and ``anthropic`` providers, and a loopback stub."""
    import openai

    for name in (
        "KIROCREW_STRANDS_PROJECT",
        "KIROCREW_STRANDS_PROJECT_SHA256",
        "KIROCREW_STRANDS_GATE_MARKER",
        "KIROCREW_STRANDS_GATE_SESSION",
        "KIROCREW_STRANDS_WITHHELD",
        "KIROCREW_STRANDS_KEYS_FILE",
        "OPENAI_BASE_URL",
        "ANTHROPIC_BASE_URL",
        "ANTHROPIC_AUTH_TOKEN",
        "HTTPS_PROXY",
        "HTTP_PROXY",
        "ALL_PROXY",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-test")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    _stand_in_strands(monkeypatch)

    def openai_build(model_id: str, effort: Any, web_search: bool, caching: bool) -> Any:
        return _ResponsesModel(
            model_id, {} if effort is None else {"reasoning": {"effort": effort}}
        )

    def anthropic_build(model_id: str, effort: Any, web_search: bool, caching: bool) -> Any:
        return _AnthropicModel(model_id, effort, caching)

    def extended(effort: str, max_tokens: int) -> dict:
        return {"thinking": {"type": "enabled", "budget_tokens": 16_384}}

    providers = {
        "openai": _Provider(openai_build, web_search=True),
        "anthropic": _Provider(anthropic_build, web_search=True),
    }

    def module(name: str, **attrs: Any) -> None:
        mod = types.ModuleType(name)
        for key, value in attrs.items():
            setattr(mod, key, value)
        monkeypatch.setitem(sys.modules, name, mod)

    module("strands_harness.models", _PROVIDERS=providers, _claude_extended_thinking=extended)
    module("strands.models.openai", OpenAIModel=_ChatModel)
    module(
        "anthropic",
        AsyncAnthropic=_StandInAnthropic,
        DefaultAsyncHttpxClient=openai.DefaultAsyncHttpxClient,
    )
    stub = _Stub()
    gate = _load_gate()

    def build(provider: str, model_id: str, effort: Any = "high", caching: bool = False) -> Any:
        return providers[provider].build(model_id, effort, False, caching)

    def twice(model: Any) -> list[str]:
        """Send two requests; return each one's exception class name, or ``""``."""
        outcomes = []
        for _ in range(2):
            try:
                asyncio.run(model.send())
                outcomes.append("")
            except Exception as exc:  # noqa: BLE001 -- the outcome is what is asserted
                outcomes.append(type(exc).__name__)
        return outcomes

    yield types.SimpleNamespace(gate=gate, stub=stub, build=build, twice=twice)
    stub.close()


@pytest.mark.parametrize("wire", ["responses", "chat", "anthropic"])
def test_a_redirect_from_the_base_url_is_never_followed(wires, monkeypatch, wire) -> None:
    """Red before: the SDKs follow a 3xx by default, so the keyed request reached the
    host the redirect named. Two requests each, so a client closed after the first one
    would fail the second."""
    monkeypatch.setenv("OPENAI_BASE_URL", f"{wires.stub.url}/v1")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", f"{wires.stub.url}/anthropic")
    if wire == "chat":
        wires.gate._PRESET_FLAGS[wires.gate._OPENAI_WIRE_FLAG] = "chat"
    model = wires.build("anthropic" if wire == "anthropic" else "openai", "vendor-model")
    outcomes = wires.twice(model)
    assert wires.stub.followed() == []
    assert len(wires.stub.hits) == 2, "both requests reached the base URL"
    assert all(outcomes), "a 302 is an error, never followed"


def test_without_a_base_url_the_openai_build_is_the_harness_own(wires) -> None:
    model = wires.build("openai", "gpt-5.6")
    assert type(model) is _ResponsesModel
    assert model._resolve_client_args() == {}


def test_the_responses_swap_sends_the_key_to_the_base_url(wires, monkeypatch) -> None:
    monkeypatch.setenv("OPENAI_BASE_URL", "https://api.example.com/v1")
    model = wires.build("openai", "vendor-model")
    args = model._resolve_client_args()
    assert args["base_url"] == "https://api.example.com/v1"
    assert args["api_key"] == "sk-openai-test"
    # A fresh client per request: the SDK closes the one it was given.
    assert model._resolve_client_args()["http_client"] is not args["http_client"]


def test_a_preset_drop_flag_leaves_the_fields_out_and_no_flag_keeps_them(
    wires, monkeypatch
) -> None:
    monkeypatch.setenv("OPENAI_BASE_URL", "https://api.example.com/v1")
    kept = wires.build("openai", "vendor-model")._format_request("hi")
    assert {"include", "prompt_cache_key", "reasoning"} <= set(kept)
    wires.gate._PRESET_FLAGS[wires.gate._RESPONSES_DROP_FLAG] = "include,prompt_cache_key,reasoning"
    dropped = wires.build("openai", "vendor-model")._format_request("hi")
    assert not {"include", "prompt_cache_key", "reasoning"} & set(dropped)
    assert dropped["store"] is False


def test_a_drop_flag_naming_another_field_refuses(wires, monkeypatch) -> None:
    monkeypatch.setenv("OPENAI_BASE_URL", "https://api.example.com/v1")
    wires.gate._PRESET_FLAGS[wires.gate._RESPONSES_DROP_FLAG] = "input"
    with pytest.raises(RuntimeError, match="cannot leave out"):
        wires.build("openai", "vendor-model")


@pytest.mark.parametrize(
    ("thinking", "effort", "sent"),
    [
        ('{"type": "enabled", "keep": "all"}', "high", {"type": "enabled", "keep": "all"}),
        (
            '{"type": "enabled", "clear_thinking": false}',
            "high",
            {"type": "enabled", "clear_thinking": False},
        ),
        ('{"type": "enabled", "keep": "all"}', "none", None),
        ("", "high", None),
    ],
)
def test_the_chat_swap_sends_the_preset_thinking_field(
    wires, monkeypatch, thinking, effort, sent
) -> None:
    monkeypatch.setenv("OPENAI_BASE_URL", "https://api.moonshot.cn/v1")
    wires.gate._PRESET_FLAGS[wires.gate._OPENAI_WIRE_FLAG] = "chat"
    wires.gate._PRESET_FLAGS[wires.gate._CHAT_THINKING_FLAG] = thinking
    model = wires.build("openai", "kimi-k2.7", effort)
    assert type(model) is _ChatModel
    request = model.format_request("hi")
    assert request.get("extra_body", {}).get("thinking") == sent
    assert "reasoning_effort" not in request and "reasoning" not in request
    args = model._resolve_client_args()
    assert args["base_url"] == "https://api.moonshot.cn/v1"


def test_the_chat_flag_without_a_base_url_refuses_to_start(wires) -> None:
    wires.gate._PRESET_FLAGS[wires.gate._OPENAI_WIRE_FLAG] = "chat"
    with pytest.raises(RuntimeError, match="needs OPENAI_BASE_URL"):
        wires.build("openai", "kimi-k2.7")


def test_an_unknown_wire_flag_refuses(wires) -> None:
    wires.gate._PRESET_FLAGS[wires.gate._OPENAI_WIRE_FLAG] = "responses"
    with pytest.raises(RuntimeError, match="does not know"):
        wires.build("openai", "gpt-5.6")


def test_a_chat_sdk_without_the_model_class_refuses_by_name(wires, monkeypatch) -> None:
    monkeypatch.setenv("OPENAI_BASE_URL", "https://api.moonshot.cn/v1")
    monkeypatch.delattr(sys.modules["strands.models.openai"], "OpenAIModel")
    wires.gate._PRESET_FLAGS[wires.gate._OPENAI_WIRE_FLAG] = "chat"
    with pytest.raises(RuntimeError, match="OpenAIModel has no _resolve_client_args"):
        wires.build("openai", "kimi-k2.7")


def test_a_vendor_id_on_the_anthropic_base_url_sends_no_claude_thinking(wires, monkeypatch) -> None:
    """Red before: the harness reads any id it does not know as a new Claude and sends
    adaptive thinking and ``output_config``, which other vendors refuse."""
    monkeypatch.setenv("ANTHROPIC_BASE_URL", f"{wires.stub.url}/anthropic/v1")
    model = wires.build("anthropic", "kimi-k2.7", "high", caching=True)
    wires.twice(model)
    path, _headers, body = wires.stub.hits[0]
    assert "thinking" not in body
    assert "output_config" not in body
    assert model.config["cache_config"].tools_ttl is False
    # The SDK adds /v1/messages: a base URL ending in /v1 is not doubled.
    assert path == "/anthropic/v1/messages"


def test_extended_thinking_only_for_a_preset_that_asks(wires, monkeypatch) -> None:
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://api.example.com/anthropic")
    wires.gate._PRESET_FLAGS[wires.gate._ANTHROPIC_THINKING_FLAG] = "extended"
    model = wires.build("anthropic", "glm-5")
    assert model.config["params"] == {"thinking": {"type": "enabled", "budget_tokens": 16_384}}


def test_a_claude_id_on_the_anthropic_base_url_keeps_its_thinking(wires, monkeypatch) -> None:
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://relay.example.com")
    model = wires.build("anthropic", "claude-sonnet-4-6")
    assert model.config["params"]["thinking"]["type"] == "adaptive"
    assert model.client.base_url == "https://relay.example.com"


def test_without_a_base_url_the_anthropic_build_is_unchanged(wires) -> None:
    model = wires.build("anthropic", "kimi-k2.7")
    assert model.config["params"]["thinking"]["type"] == "adaptive"
    assert model.client.http_client.follow_redirects is True


def test_the_bearer_flag_sends_the_token_and_no_api_key(wires, monkeypatch) -> None:
    monkeypatch.setenv("ANTHROPIC_BASE_URL", f"{wires.stub.url}/anthropic/v1")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "tok-test")
    wires.gate._PRESET_FLAGS[wires.gate._ANTHROPIC_AUTH_FLAG] = "bearer"
    wires.twice(wires.build("anthropic", "MiniMax-M3"))
    headers = wires.stub.hits[0][1]
    assert headers["authorization"] == "Bearer tok-test"
    assert "x-api-key" not in headers


@pytest.mark.parametrize(
    ("url", "trust_env"),
    [("http://127.0.0.1:8000/v1", False), ("https://api.example.com/v1", True)],
)
def test_only_a_remote_base_url_goes_through_the_env_proxy(wires, monkeypatch, url, trust_env):
    monkeypatch.setenv("OPENAI_BASE_URL", url)
    client = wires.build("openai", "vendor-model")._resolve_client_args()["http_client"]
    assert client.trust_env is trust_env
    assert client.follow_redirects is False


def test_a_base_url_the_rule_refuses_never_gets_a_request(wires, monkeypatch) -> None:
    monkeypatch.setenv("OPENAI_BASE_URL", "http://api.example.com/v1")
    model = wires.build("openai", "vendor-model")
    with pytest.raises(wires.gate.BaseUrlRefused) as refused:
        model._resolve_client_args()
    assert "OPENAI_BASE_URL uses http to another machine" in str(refused.value)
    assert "api.example.com" not in str(refused.value)


def test_a_base_url_with_its_default_port_written_out_still_sends(wires, monkeypatch) -> None:
    import openai

    monkeypatch.setenv("OPENAI_BASE_URL", "https://api.example.com:443/v1")
    client = wires.build("openai", "vendor-model")._resolve_client_args()["http_client"]
    (recheck,) = client.event_hooks["request"]
    request = client.build_request("POST", "https://api.example.com/v1/responses")
    asyncio.run(recheck(request))
    assert isinstance(client, openai.DefaultAsyncHttpxClient)


def test_a_request_away_from_the_base_url_host_is_refused(wires, monkeypatch) -> None:
    monkeypatch.setenv("ANTHROPIC_BASE_URL", f"{wires.stub.url}/anthropic")
    model = wires.build("anthropic", "kimi-k2.7")
    # The base URL changes after the client was built: the next request is held to it.
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://api.example.com/anthropic")
    assert wires.twice(model) == ["BaseUrlRefused", "BaseUrlRefused"]
    assert wires.stub.hits == []


def test_a_flag_in_the_launch_environment_is_not_crews(monkeypatch) -> None:
    monkeypatch.setenv("KIROCREW_STRANDS_OPENAI_WIRE", "chat")
    monkeypatch.delenv("KIROCREW_STRANDS_KEYS_FILE", raising=False)
    _stand_in_strands(monkeypatch)
    gate = _load_gate()
    assert gate._PRESET_FLAGS[gate._OPENAI_WIRE_FLAG] == ""
    assert "KIROCREW_STRANDS_OPENAI_WIRE" not in os.environ


def test_the_gate_url_rule_is_the_crew_rule(gated) -> None:
    """The gate imports nothing of Kiro Crew, so it carries a copy of the rule."""
    from test_config_patch_strands_env import BASE_URL_CASES

    from kiro_crew.config.sections import strands_base_url_issue

    for name, url, _accepted in BASE_URL_CASES:
        assert gated.gate._base_url_issue(name, url) == strands_base_url_issue(name, url), (
            name,
            url,
        )


# ── an entry's extra headers ──

_RELAY_VALUE = "relay-tenant-value-7f3a"


@pytest.mark.parametrize("wire", ["responses", "chat", "anthropic"])
def test_an_extra_header_reaches_the_base_url_on_every_wire(wires, monkeypatch, wire) -> None:
    """Red before: no wire sent the entry's headers, so a relay that needs one refused
    every request. Two requests each, and the 302 is still not followed."""
    monkeypatch.setenv("OPENAI_BASE_URL", f"{wires.stub.url}/v1")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", f"{wires.stub.url}/anthropic")
    monkeypatch.setenv("KIROCREW_STRANDS_HEADER_1", _RELAY_VALUE)
    monkeypatch.setattr(wires.gate, "_HEADER_NAMES", ["X-Relay-Token"])
    if wire == "chat":
        wires.gate._PRESET_FLAGS[wires.gate._OPENAI_WIRE_FLAG] = "chat"
    model = wires.build("anthropic" if wire == "anthropic" else "openai", "vendor-model")
    wires.twice(model)
    assert len(wires.stub.hits) == 2
    assert [h.get("x-relay-token") for _p, h, _b in wires.stub.hits] == [_RELAY_VALUE] * 2
    assert wires.stub.followed() == []


def test_no_header_names_send_no_extra_header(wires, monkeypatch) -> None:
    monkeypatch.setenv("OPENAI_BASE_URL", f"{wires.stub.url}/v1")
    monkeypatch.setenv("KIROCREW_STRANDS_HEADER_1", _RELAY_VALUE)
    args = wires.build("openai", "vendor-model")._resolve_client_args()
    assert "default_headers" not in args


@pytest.mark.parametrize(
    ("raw", "keys"),
    [
        ('["X-Relay"]', {}),
        ("[]", {"KIROCREW_STRANDS_HEADER_1": "v"}),
        ('["X-Relay"]', {"KIROCREW_STRANDS_HEADER_2": "v"}),
        ('["Authorization"]', {"KIROCREW_STRANDS_HEADER_1": "v"}),
        ('["X-A", "x-a"]', {"KIROCREW_STRANDS_HEADER_1": "v", "KIROCREW_STRANDS_HEADER_2": "v"}),
        ("not json", {}),
        ('{"X-A": 1}', {}),
    ],
)
def test_header_settings_that_do_not_match_refuse_the_start(gated, raw, keys) -> None:
    with pytest.raises(RuntimeError) as refused:
        gated.gate._header_names(raw, {**keys, "KIROCREW_STRANDS_HEADER_NAMES": raw})
    assert "X-Relay" not in str(refused.value) and "Authorization" not in str(refused.value)


def test_matching_header_settings_pass(gated) -> None:
    keys = {"KIROCREW_STRANDS_HEADER_NAMES": "x", "KIROCREW_STRANDS_HEADER_1": "v"}
    assert gated.gate._header_names('["X-Relay"]', keys) == ["X-Relay"]
    assert gated.gate._header_names("", {}) == []


def test_the_gate_header_name_rule_is_the_crew_rule(gated) -> None:
    """The gate imports nothing of Kiro Crew, so it carries a copy of the rule."""
    from test_strands_provider_headers import HEADER_NAME_CASES

    from kiro_crew.config.strands_providers import strands_header_name_issue

    for name, _accepted in HEADER_NAME_CASES:
        assert gated.gate._header_name_issue(name) == strands_header_name_issue(name), name
