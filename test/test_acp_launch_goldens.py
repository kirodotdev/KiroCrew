"""The launch of every known harness matches the committed golden.

For each id in ``ACP_BACKENDS_KNOWN``: argv, spawn and stderr log labels, and added env
vars (harness-parity H13 for kiro-cli). The ``PATH``, interpreter path and pi gate nonce
are placeholders: only their presence is pinned.

Read-only (AUTOSDE ``no-test-side-effects``). The writer is
``scripts/update_acp_launch_goldens.py``; the shared capture is ``test/acp_launch_capture.py``.
"""

from __future__ import annotations

import asyncio
import dataclasses
import inspect
import logging
import os
import re
import sys
import textwrap
from collections.abc import MutableMapping
from pathlib import Path
from types import SimpleNamespace

import acp_launch_capture as capture_mod
import pytest

from kiro_crew.acp import client as client_mod
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_CODEX,
    ACP_BACKEND_DEEPSEEK,
    ACP_BACKEND_GOOSE,
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    ACP_BACKEND_OPENCODE,
    ACP_BACKEND_PI,
    ACP_BACKENDS_ACP_RUNTIME,
    ACP_BACKENDS_KNOWN,
)
from kiro_crew.sandbox_rewrap import SandboxCommand


@pytest.mark.parametrize(
    "backend",
    sorted(ACP_BACKENDS_KNOWN),
    ids=lambda b: b or "kiro",
)
def test_the_launch_of_every_known_harness_matches_the_golden(backend, tmp_path) -> None:
    """One harness per case, so a failure names the harness that moved."""
    golden = capture_mod.read_golden()
    key = capture_mod.golden_key(backend)
    assert key in golden, (
        f"{key} is a known backend with no golden entry -- regenerate with "
        "python3 scripts/update_acp_launch_goldens.py"
    )
    assert capture_mod.capture(backend, tmp_path) == golden[key]


def test_a_capture_never_walks_or_signals_the_host_process_behind_its_fake_pid(
    tmp_path,
) -> None:
    """The stand-in child's pid may be a live host process; a capture leaves it alone.

    A completed spawn must not walk that pid's tree, and a spawn that fails after
    the factory returned must not signal it: the cleanup kill there would reach
    whatever host process holds the number, the worker's own group included.
    """
    from unittest.mock import patch

    from kiro_crew import platform_compat
    from kiro_crew.acp import runtime_process_tree

    walked: list[object] = []
    signalled: list[tuple[object, ...]] = []

    async def _record_kill(*args: object) -> None:
        signalled.append(args)

    host_probes = (
        patch.object(
            runtime_process_tree,
            "_get_child_pids",
            side_effect=lambda pid, _visited=None: walked.append(pid) or [],
        ),
        patch.object(platform_compat, "kill_process_tree_async", side_effect=_record_kill),
    )

    capture_mod.capture(ACP_BACKEND_KIRO, tmp_path / "ok", extra_patches=host_probes)
    assert walked == [], "a capture walked the descendants of a pid it does not own"

    with pytest.raises(OSError, match="stand-in resume failed"):
        capture_mod.capture(
            ACP_BACKEND_KIRO,
            tmp_path / "failed",
            extra_patches=(
                *host_probes,
                patch.object(
                    client_mod,
                    "finish_suspended_spawn",
                    side_effect=OSError("stand-in resume failed"),
                ),
            ),
        )
    assert signalled == [], f"a failed capture signalled a host pid: {signalled}"
    assert walked == [], "a failed capture walked the descendants of a pid it does not own"


#: Two operator defaults, at values no recording host carries.
_CHILD_ENV_DEFAULTS = {"TOKIO_WORKER_THREADS": "3", "RAYON_NUM_THREADS": "5"}


def _child_env_default_patches() -> tuple:
    """Run the env hop's own body, with its credential and ``/tmp`` reads answered
    here, and hand ``agent.child_env_defaults`` the two values above."""
    from unittest.mock import patch

    from kiro_crew.acp import child_env_defaults as child_env_mod

    return (
        patch.object(client_mod, "_resolve_spawn_env", new=client_mod._resolve_spawn_env),
        patch.object(client_mod, "_resolve_ssh_auth_sock", new=lambda env: None),
        patch.object(client_mod, "resolve_krb5_ccname", new=lambda env: None),
        patch("kiro_crew.config.loader.inject_kiro_cli_api_key", new=lambda env: None),
        patch("kiro_crew.config.loader.strip_kiro_cli_api_key", new=lambda env: None),
        patch.object(child_env_mod, "_configured_defaults", new=lambda: dict(_CHILD_ENV_DEFAULTS)),
    )


def _kiro_family_runtime_gate_patches(tmp_path: Path) -> tuple:
    """kiro-cli's own pre-spawn gates on the runtime path, answered the way the
    client capture answers them, so a kiro-family runtime launch reads and writes
    nothing outside *tmp_path*: its binary, agent materialization, governance and
    freshness checks, skill projection and voice workspace guards."""
    from unittest.mock import AsyncMock, patch

    from kiro_crew.acp import kas_bundle
    from kiro_crew.acp import runtime as runtime_mod
    from kiro_crew.acp.skill_projection import NativeSkillProjection
    from kiro_crew.agent_sdk.kas_bundle import pinned_version

    # A KAS launch runs Kiro Crew's own engine: one answered as installed, so the
    # launch neither installs it (a download, and an install metric) nor prewarms it.
    server = tmp_path / "acp-server.js"
    server.write_text("// golden engine\n", encoding="utf-8")
    engine = kas_bundle.InstalledKasBundle(
        version=pinned_version(),
        node_version="",
        root=tmp_path,
        node_bin=Path(capture_mod._KIRO_BIN),
        acp_server=server,
    )
    return (
        patch.object(
            client_mod,
            "_resolve_kiro_bin_for_spawn",
            new=AsyncMock(return_value=capture_mod._KIRO_BIN),
        ),
        patch.object(kas_bundle, "installed_bundle", return_value=engine),
        patch("kiro_crew.acp.harness.kas.ensure_engine_bundle_cache", return_value=None),
        patch("kiro_crew.agent.ensure_agent_materialized", return_value=None),
        patch.object(runtime_mod, "ensure_agent_materialized", return_value=None),
        patch("kiro_crew.agent.require_fork_governance", return_value=None),
        patch("kiro_crew.agent.require_fresh_derived_spec", return_value=None),
        patch("kiro_crew.sandbox.delegated_workspace_exposes_sealed_target", return_value=None),
        patch(
            "kiro_crew.acp.skill_projection.prepare_native_skill_projection",
            return_value=NativeSkillProjection({"kirocrew": "kirocrew-skill-view-golden"}),
        ),
        patch.object(
            runtime_mod, "assert_voice_runtime_outside_agent_workspace", return_value=None
        ),
        patch.object(
            runtime_mod,
            "bind_voice_safe_agent_workspace_async",
            new=AsyncMock(return_value=(str(tmp_path), None)),
        ),
    )


def _received_defaults(answers: dict) -> dict:
    return {key: answers["env_added"].get(key) for key in _CHILD_ENV_DEFAULTS}


@pytest.mark.parametrize(
    "backend",
    sorted(ACP_BACKENDS_KNOWN - capture_mod.RUNTIME_ONLY_BACKENDS),
    ids=lambda b: b or "kiro",
)
def test_the_client_launch_hands_child_env_defaults_to_kiro_cli_alone(backend, tmp_path) -> None:
    """``agent.child_env_defaults`` reaches a client-launched child only for kiro-cli.

    Through ``AcpClient``'s real launch, with the env hop's own body run rather than
    passed through: a launch that stopped handing that hop the kiro-cli answer drops
    the defaults, and a per-process host (or KAS, which the client starts as a plain
    kiro-cli fall-through) that started reaching it as kiro-cli gains them.
    """
    answers = capture_mod.capture(backend, tmp_path, extra_patches=_child_env_default_patches())
    expected = (
        _CHILD_ENV_DEFAULTS if backend == ACP_BACKEND_KIRO else dict.fromkeys(_CHILD_ENV_DEFAULTS)
    )
    assert _received_defaults(answers) == expected


@pytest.mark.parametrize(
    "backend",
    sorted(ACP_BACKENDS_ACP_RUNTIME),
    ids=lambda b: b or "kiro",
)
def test_the_runtime_launch_hands_child_env_defaults_to_the_kiro_family(backend, tmp_path) -> None:
    """Through ``AcpRuntime``'s real launch the kiro-family harnesses carry them, codex not."""
    answers = capture_mod._capture_runtime_served(
        backend,
        tmp_path,
        capture_mod.fixed_parent_env(),
        _child_env_default_patches() + _kiro_family_runtime_gate_patches(tmp_path),
    )
    expected = (
        _CHILD_ENV_DEFAULTS
        if backend in {ACP_BACKEND_KIRO, ACP_BACKEND_KAS}
        else dict.fromkeys(_CHILD_ENV_DEFAULTS)
    )
    assert _received_defaults(answers) == expected


def test_the_golden_covers_exactly_the_known_backends() -> None:
    """A harness added without a golden entry, or one left behind, is a gap."""
    golden = capture_mod.read_golden()
    expected = {capture_mod.golden_key(backend) for backend in ACP_BACKENDS_KNOWN}
    assert set(golden) == expected


def test_no_golden_entry_carries_a_host_path() -> None:
    """The snapshot is a property of the code, so the recording host must not show.

    Checked against the file rather than a fresh capture: a value that leaked once
    stays in the fixture until someone looks, and this is the look.
    """
    body = capture_mod.GOLDEN_PATH.read_text(encoding="utf-8")
    for marker in (str(Path.home()), os.environ.get("USER") or "\0", "/tmp/pytest"):
        assert marker not in body, f"the golden file carries {marker!r} from a host"


def test_the_fixture_is_written_in_the_shared_spelling() -> None:
    """A rewrite must show as a CONTENT diff, never as a reformatting one.

    The writer renders through ``capture_mod.render``; this pins that the committed
    file is what that function produces, so a hand-edit or a differently-indented
    rewrite is caught here rather than showing up as noise in an unrelated diff.
    """
    assert capture_mod.GOLDEN_PATH.read_text(encoding="utf-8") == capture_mod.render(
        capture_mod.read_golden()
    )


def test_a_capture_leaves_every_resolver_cache_as_it_found_it(tmp_path) -> None:
    """The capture must not leak its synthetic binaries into the worker.

    The resolvers cache in module globals, so a capture would write ``/opt/bin/...``
    into a suite-wide cache. The state is snapshotted, not assumed empty: an earlier
    test may have left a real resolution.
    """
    before = capture_mod.snapshot_bin_caches()

    capture_mod.capture(ACP_BACKEND_OPENCODE, tmp_path / "one")
    capture_mod.capture(ACP_BACKEND_KIRO, tmp_path / "two")

    assert capture_mod.snapshot_bin_caches() == before

    # Two guards so the equality above cannot pass vacuously. The adapter caches are
    # named, because those exist however the self-served resolution is spelled; and
    # the snapshot must carry MORE than them, which is what says the self-served
    # state is covered too without this test naming the shape that holds it.
    for name, module in capture_mod._ADAPTER_CACHES.items():
        assert getattr(module, name) is before[name], f"{name} was not restored"
    assert set(before) > set(capture_mod._ADAPTER_CACHE_NAMES), (
        "the snapshot covers only the adapter caches, so the self-served resolution "
        "is being left as the capture set it"
    )


@pytest.mark.parametrize(
    "backend", [ACP_BACKEND_KIRO, ACP_BACKEND_CODEX], ids=["client", "runtime"]
)
def test_the_default_home_stays_pinned_while_the_capture_environment_is_installed(
    backend, monkeypatch, tmp_path
) -> None:
    """No instant has the cleared environment installed and the real resolver live.

    The fixed parent has no ``KIROCREW_HOME``, so a leftover thread calling
    ``config_dir()`` in that gap would resolve the real ``~/.kiro/crew``. Both edges of
    the env patch are probed.
    """
    from unittest import mock

    from kiro_crew.config import paths as config_paths

    assert (backend in capture_mod.RUNTIME_ONLY_BACKENDS) == (backend == ACP_BACKEND_CODEX)
    real_resolver = config_paths._resolve_default_home
    exposed: list[str] = []

    def _probe(edge: str) -> None:
        if "KIROCREW_HOME" not in os.environ and (
            config_paths._resolve_default_home is real_resolver
        ):
            exposed.append(edge)

    original_patch = mock._patch_dict._patch_dict
    original_unpatch = mock._patch_dict._unpatch_dict

    def _patch(self):
        result = original_patch(self)
        if self.in_dict is os.environ:
            _probe("after the environment was installed")
        return result

    def _unpatch(self):
        if self.in_dict is os.environ:
            _probe("before the environment was restored")
        return original_unpatch(self)

    monkeypatch.setattr(mock._patch_dict, "_patch_dict", _patch)
    monkeypatch.setattr(mock._patch_dict, "_unpatch_dict", _unpatch)

    capture_mod.capture(backend, tmp_path)

    assert (
        exposed == []
    ), f"the real default-home resolver was live with KIROCREW_HOME absent: {exposed}"


def test_the_deepseek_capture_writes_its_scratch_windows_only_under_tmp_path(
    monkeypatch, tmp_path
) -> None:
    """Every filesystem write the DeepSeek arm makes lands under the test's temp dir.

    ``record_owner`` and the probe window's ``rmtree`` write from an executor thread, so
    a stub path outside ``tmp_path`` would hit the real disk. The owner write must be
    recorded: an absent directory answers ``"unwritable"``.
    """
    touched: list[Path] = []
    outcomes: list[str] = []
    real_record_owner = client_mod.agent_scratch.record_owner
    real_rmtree = client_mod.shutil.rmtree

    def _record_owner(path, pid):
        touched.append(Path(path))
        outcome = real_record_owner(path, pid)
        outcomes.append(outcome)
        return outcome

    def _rmtree(path, *args, **kwargs):
        touched.append(Path(path))
        return real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(client_mod.agent_scratch, "record_owner", _record_owner)
    monkeypatch.setattr(client_mod.shutil, "rmtree", _rmtree)

    capture_mod.capture(ACP_BACKEND_DEEPSEEK, tmp_path)

    assert len(touched) >= 2, (
        "the DeepSeek arm neither recorded a scratch owner nor removed its probe "
        f"window, so this test measured nothing: {touched}"
    )
    outside = [path for path in touched if not path.is_relative_to(tmp_path)]
    assert not outside, f"the capture wrote outside its own tmp_path: {outside}"
    assert outcomes == ["recorded"], outcomes


def test_the_env_delta_does_not_depend_on_the_recording_environment(monkeypatch, tmp_path) -> None:
    """The fixture must record what _spawn CONTRIBUTES, not what this host lacked.

    Against the ambient env, a host already exporting ``KIROCREW_SPAWNED`` (any agent)
    records no key. Run with the vars absent and present; only a pinned parent agrees.
    """
    marker_keys = {
        "KIROCREW_SPAWNED": "1",
        "KIROCREW_SESSION_KEY": "golden-session",
        "KIROCREW_RUNTIME_PYTHON": sys.executable,
    }

    for key in marker_keys:
        monkeypatch.delenv(key, raising=False)
    absent_ambient = capture_mod.capture(ACP_BACKEND_KIRO, tmp_path / "absent")

    for key, value in marker_keys.items():
        monkeypatch.setenv(key, value)
    present_ambient = capture_mod.capture(ACP_BACKEND_KIRO, tmp_path / "present")

    assert absent_ambient == present_ambient, (
        "the capture reads the ambient environment, so what it records depends on the "
        "machine that recorded it"
    )
    # And the key that caused the real failure is present in BOTH, rather than only in
    # the run where the ambient environment happened to lack it.
    for answer in (absent_ambient, present_ambient):
        assert answer["env_added"].get("KIROCREW_SPAWNED") == "1"


def test_the_fixed_parent_never_carries_a_variable_spawn_sets() -> None:
    """The pass-through allowlist must not be able to hide a contributed key.

    Some OS vars pass through for Windows home and temp resolution. The list must name
    nothing ``_spawn`` writes, or it masks a contribution.
    """
    contributed = {
        "KIROCREW_SPAWNED",
        "KIROCREW_SPAWN_INSTANCE",
        "KIROCREW_RUNTIME_AGENT",
        "KIROCREW_SESSION_KEY",
        "KIROCREW_CHANNEL_ID",
        "KIROCREW_RUNTIME_PYTHON",
        "PI_ACP_PI_COMMAND",
        "KIROCREW_PI_GATE_SESSION",
        "OPENCODE_CONFIG_CONTENT",
        "GOOSE_MODE",
        "DSH_PERMISSION_MODE",
        "CLAUDE_CODE_EXECUTABLE",
    }
    overlap = contributed & set(capture_mod._PASSTHROUGH_ENV_KEYS)
    assert not overlap, f"the pass-through list can mask a contributed key: {overlap}"


class _WindowsLikeEnviron(MutableMapping):
    """``os.environ`` as Windows presents it: variable names folded to upper case.

    Not a ``dict`` subclass: ``dict.update`` and ``{**d}`` skip ``__setitem__``, so the
    fold would not apply.
    """

    def __init__(self, data=None) -> None:
        self._data: dict[str, str] = {}
        for key, value in dict(data or {}).items():
            self[key] = value

    def __setitem__(self, key, value) -> None:
        self._data[key.upper()] = value

    def __getitem__(self, key):
        return self._data[key.upper()]

    def __delitem__(self, key) -> None:
        del self._data[key.upper()]

    def __iter__(self):
        return iter(self._data)

    def __len__(self) -> int:
        return len(self._data)

    def copy(self) -> "_WindowsLikeEnviron":
        return _WindowsLikeEnviron(self._data)


def test_a_windows_case_fold_reports_no_phantom_removal(monkeypatch, tmp_path) -> None:
    """A name the child inherits under a folded case is not recorded as removed.

    ``SystemRoot`` reaches the child as ``SYSTEMROOT``. Simulated with a folding
    ``os.environ``, not by flipping ``os.name``, which would make ``pathlib`` Windows.
    """
    folded = _WindowsLikeEnviron(os.environ)
    # The host variable whose mixed case ``fixed_parent_env`` reads back, and which the
    # fold then stores under a single name the child inherits.
    folded["SystemRoot"] = r"C:\Windows"
    monkeypatch.setattr(os, "environ", folded)

    answer = capture_mod.capture(ACP_BACKEND_CODEX, tmp_path)

    assert answer["env_removed"] == [], (
        "a name the child inherited under a folded case was reported as removed: "
        f"{answer['env_removed']}"
    )


def test_the_delta_still_reports_a_variable_the_launch_genuinely_dropped() -> None:
    """The fold fix must not blanket-suppress removals -- a dropped name still shows.

    Measuring against the inherited parent fixes the phantom Windows removal; it must
    not hide a real one. A name present in the parent and absent from the child is
    still reported, so the golden keeps catching a launch that strips the environment.
    """
    _env_delta = capture_mod._env_delta
    _added, removed = _env_delta({"KEEP": "1", "DROPPED": "2"}, {"KEEP": "1"})
    assert removed == ["DROPPED"]
    # And a case-sensitive POSIX difference is a real removal, not folded away.
    _added, removed = _env_delta({"Path": "x"}, {"PATH": "x"})
    assert removed == ["Path"]


def test_a_derived_stub_accepts_exactly_what_the_real_collaborator_accepts() -> None:
    """A stub's accepted arguments must track its target's, in BOTH directions.

    Narrower rejects a real call; wider (``**kwargs``) hides an argument that reaches
    only the real collaborator.
    """

    def target(env, *, flavour: bool = False):
        raise AssertionError("the capture must never run the real collaborator")

    stub = capture_mod._stub_for(target, lambda call: call["env"])

    assert stub({"A": "1"}, flavour=True) == {"A": "1"}
    with pytest.raises(TypeError):
        stub({"A": "1"}, nonesuch=True)


def test_every_passthrough_stub_answers_with_an_argument_its_target_has() -> None:
    """Each entry must name a parameter the live collaborator really declares.

    The derivation makes a stub follow its target's signature, which leaves one way to
    get the pairing wrong: answering with a name the target does not have. That stub
    accepts the call and then cannot answer it, so it is checked here against the live
    object rather than against a spelling in this file.
    """
    entries = {**capture_mod._PASSTHROUGH_STUBS, **capture_mod._ASYNC_PASSTHROUGH_STUBS}
    assert entries, "the registry is empty, so this test checks nothing"

    for name, answer in sorted(entries.items()):
        real = getattr(client_mod, name)
        call = {}
        for param in inspect.signature(real).parameters.values():
            if param.default is not inspect.Parameter.empty:
                continue
            if param.kind in (param.VAR_POSITIONAL, param.VAR_KEYWORD):
                continue
            # argv is answered by handing the list back, so it has to be a list; every
            # other required argument is only carried, and its value is never read.
            call[param.name] = ["/opt/bin/x"] if param.name == "argv" else {"A": "1"}
        try:
            capture_mod._stub_for(real, answer)(**call)
        except KeyError as exc:
            raise AssertionError(
                f"{name} is answered with {exc}, which it does not declare"
            ) from exc


# Referenced so the ids above are not the only use of the vocabulary this file
# reads; a rename of any one of them fails here rather than silently narrowing
# the parametrisation.
_KNOWN_IDS = (
    ACP_BACKEND_KIRO,
    ACP_BACKEND_KAS,
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_CODEX,
    ACP_BACKEND_OPENCODE,
    ACP_BACKEND_PI,
    ACP_BACKEND_GOOSE,
    ACP_BACKEND_DEEPSEEK,
)


# ── The launch tail, through its own interface ──
#
# ``launch()`` is the one tail both drivers hand their plan to, so it is tested here
# directly: a fake host carrying the driver state the tail writes, and fake tools in
# place of every OS-facing collaborator. Each test asserts what reaches the child (its
# argv, its environment, the sandbox wrap's arguments) or what the tail leaves on the
# host, never how the tail spells it.


#: Variables the tail itself writes on the child, cleared from the test's environment so
#: a host that already exported one (an agent's own shell does) cannot mask its write.
_TAIL_WRITTEN_ENV = (
    "KIROCREW_SPAWNED",
    "KIROCREW_RUNTIME_PYTHON",
    "KIROCREW_SCRATCH",
    "PYTEST_XDIST_AUTO_NUM_WORKERS",
    "AGENT_BROWSER_SESSION",
)


def _launch_env(monkeypatch, **values: str) -> None:
    """The gateway environment a tail test launches from, changed key by key.

    The conftest-pinned data home and the rest of the environment stay in place; only
    the keys a test reasons about are set, and the tail's own keys are cleared.
    """
    for key in _TAIL_WRITTEN_ENV:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("PATH", "/usr/bin")
    for key, value in values.items():
        monkeypatch.setenv(key, value)


class _FakeHost:
    """The driver state :func:`launch` writes, and the three driver helpers it calls."""

    def __init__(self, work_dir: Path) -> None:
        self._work_dir = work_dir
        self._scratch_dir: Path | None = None
        self._shared_scratch: Path | None = None
        self._sandbox_cleanup: str | None = None
        self._sandbox_wrapped_by_crew = False
        self._sandbox_command: SandboxCommand | None = None
        self._sandbox_hidden_dirs: tuple[str, ...] = ()
        self._spawn_write_dirs: tuple[str, ...] = ()
        self._child_env_names: frozenset[str] = frozenset()
        self._spawn_work_dir = str(work_dir)
        self._bound_workspace_fd: int | None = None
        self.guarded: list[str] = []
        self.workspace_discards = 0
        self.cleanup_discards = 0

    async def _discard_bound_workspace(self) -> None:
        self.workspace_discards += 1

    def _discard_sandbox_cleanup(self) -> None:
        self.cleanup_discards += 1

    async def _to_thread_guarding_sandbox(self, fn, /, *args, **kwargs):
        self.guarded.append(getattr(fn, "__name__", repr(fn)))
        return fn(*args, **kwargs)


class _Scratch:
    """``agent_scratch`` as the tail reads it: allocation, validation, and the env."""

    class ScratchBoundaryError(Exception):
        """The refusal the tail treats like an OSError at allocation."""

    def __init__(self, allocated: Path | None, *, fail: bool = False) -> None:
        self._allocated = allocated
        self._fail = fail
        self.allocated_labels: list[str] = []
        self.validated: list[Path] = []
        self.dropped_from: dict[str, str] = {}

    def allocate_scratch(self, label: str) -> Path | None:
        self.allocated_labels.append(label)
        if self._fail:
            raise OSError("no scratch root")
        return self._allocated

    def shared_scratch_window(self, path: Path) -> Path | None:
        self.validated.append(path)
        return path

    def scratch_env(self, path: Path, shared: Path | None = None) -> dict[str, str]:
        return {"KIROCREW_SCRATCH": str(path), "TMPDIR": str(path)}

    def drop_inherited_scratch_env(self, env: dict[str, str]) -> tuple[str, ...]:
        self.dropped_from = dict(env)
        return ()


class _Recording:
    """Every collaborator call the tail makes, in the order it made them."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.wrap_kwargs: dict = {}
        self.factory_argv: list[str] = []
        self.factory_kwargs: dict = {}
        self.forward_args: tuple | None = None
        self.pod_internal_sandbox: bool | None = None


def _launch_tools(
    rec: _Recording,
    *,
    scratch: _Scratch,
    delegate: bool = False,
    spawn_error: BaseException | None = None,
    retrying=None,
    scoped: bool = True,
    scope_props: tuple[str, ...] = (),
):
    from kiro_crew.acp.launch import LaunchTools

    platform = SimpleNamespace(
        IS_POSIX=True,
        CREATE_NEW_PROCESS_GROUP=0,
        _SUBPROCESS_NO_WINDOW=0,
        CREATE_SUSPENDED=0,
    )

    async def _owned_process(factory):
        rec.calls.append("create_windows_cleanup_owned_process")
        return await factory()

    platform.create_windows_cleanup_owned_process = _owned_process

    def _pod_bundle(argv, *, backend, internal_sandbox=None):
        rec.calls.append("apply_pod_bundle_spawn")
        rec.pod_internal_sandbox = internal_sandbox
        return list(argv), delegate

    def _forward(mode, hidden_dirs):
        rec.forward_args = (mode, hidden_dirs)
        return True

    async def _wrap_async(argv, **kwargs):
        rec.calls.append("wrap_argv_async")
        rec.wrap_kwargs = kwargs
        return ["sandbox", *argv], "/run/launcher.sh"

    def _scrub(env, *, forward_ssh_auth_sock=False):
        rec.calls.append("scrub_agent_subprocess_env")
        return {key: value for key, value in env.items() if key != "SECRET_TOKEN"}

    def _pod_remap(env, *, pod_home_remap):
        rec.calls.append(f"apply_pod_home_remap:{pod_home_remap}")
        return dict(env, POD_REMAP=str(pod_home_remap))

    def _xdist(env):
        rec.calls.append("inject_xdist_auto_cap")
        env["PYTEST_XDIST_AUTO_NUM_WORKERS"] = "2"

    async def _bind(work_dir):
        rec.calls.append("bind_voice_safe_agent_workspace_async")
        return str(work_dir), 7

    async def _create(*argv, **kwargs):
        rec.calls.append("create_subprocess_limited")
        rec.factory_argv = list(argv)
        rec.factory_kwargs = kwargs
        if spawn_error is not None:
            raise spawn_error
        return SimpleNamespace(pid=99_999_999_999)

    return LaunchTools(
        logger=logging.getLogger("kiro_crew.acp.client"),
        platform_compat=platform,
        agent_scratch=scratch,
        apply_pod_bundle_spawn=_pod_bundle,
        forward_ssh_auth_sock=_forward,
        wrap_argv_async=_wrap_async,
        wrap_argv=lambda *a, **k: None,
        wrapped_by_crew_sandbox=lambda argv: argv[:1] == ["sandbox"],
        cgroup_scope_argv=(
            (lambda argv: ["scope", *scope_props, *argv]) if scoped else (lambda argv: argv)
        ),
        augmented_path=lambda path: f"{path}:/augmented",
        scrub_agent_subprocess_env=_scrub,
        apply_pod_home_remap=_pod_remap,
        inject_xdist_auto_cap=_xdist,
        bind_voice_safe_agent_workspace_async=_bind,
        create_subprocess_limited=_create,
        retrying_spawn_factory=retrying,
        # The configured mode, as an ungoverned host applies it: no floor read.
        effective_sandbox_tier=lambda mode: mode,
    )


def _request(**overrides):
    from kiro_crew.acp.launch import LaunchRequest

    async def _before(env, spawned_binary):
        env["BEFORE_SCRUB"] = spawned_binary or ""
        return env

    fields = {
        "argv": ["/opt/bin/host", "acp"],
        "backend": "host",
        "sandbox_mode": "auto",
        "extra_env": {"EXTRA": "1"},
        "scratch_label": "session",
        "env_before_scrub": _before,
    }
    fields.update(overrides)
    return LaunchRequest(**fields)


def _run_launch(host, request, tools):
    from kiro_crew.acp.launch import launch

    return asyncio.run(launch(host, request, tools))


def test_the_tail_hands_the_plan_mask_and_the_scratch_window_to_the_sandbox(
    monkeypatch, tmp_path
) -> None:
    """The mask is APPLIED, not merely carried: it is what the wrap is called with.

    A plan whose mask never reached the wrap would spawn an enforced host unmasked and
    still look right in every adapter test; a scratch window the wrap never saw stays
    masked, and the child gets no temp of its own.
    """
    _launch_env(monkeypatch)
    host = _FakeHost(tmp_path)
    scratch = _Scratch(tmp_path / "scratch")
    rec = _Recording()

    launched = _run_launch(
        host,
        _request(extra_hidden_dirs=("/srv/creds/.aws",), extra_expose_files=("/srv/creds/.x",)),
        _launch_tools(rec, scratch=scratch, delegate=True),
    )

    assert rec.wrap_kwargs["extra_hidden_dirs"] == ("/srv/creds/.aws",)
    assert rec.wrap_kwargs["extra_expose_files"] == ("/srv/creds/.x",)
    assert rec.wrap_kwargs["extra_private_dirs"] == (str(tmp_path / "scratch"),)
    # The delegation verdict is the pod bundle step's, passed through unchanged.
    assert rec.wrap_kwargs["is_kiro_cli"] is True
    assert rec.wrap_kwargs["forward_ssh_auth_sock"] is True
    # The forward is decided from THIS spawn's tier and mask, the same two
    # inputs the wrap applies, so it cannot judge ~/.ssh by a different sandbox.
    assert rec.forward_args == ("auto", ("/srv/creds/.aws",))
    assert rec.wrap_kwargs["strip_python_env"] is True
    # What the host keeps from the wrap: the launcher to reclaim, the layer it got.
    assert host._sandbox_cleanup == "/run/launcher.sh"
    assert host._sandbox_wrapped_by_crew is True
    assert host._sandbox_hidden_dirs == ("/srv/creds/.aws",)
    # The folders the Windows mask labels writable at spawn: the
    # sub-agent placement reads them before it opens a session on this process.
    assert host._spawn_write_dirs == (str(tmp_path), str(tmp_path / "scratch"))
    # The verdict the child's env was built with, for the servers it starts later.
    assert host._ssh_auth_sock_forwarded is True
    # The cgroup scope is OUTERMOST, around the sandboxed command.
    assert rec.factory_argv == ["scope", "sandbox", "/opt/bin/host", "acp"]
    assert launched.scope_unit == ""


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no mask-capable backend")
def test_the_tail_applies_the_editions_masks_for_the_session_it_spawns_for(
    monkeypatch, tmp_path
) -> None:
    """Two spawns on one install, one per session: each wrap hides the state root and
    re-opens only that session's own folder, read-only, beside the harness's own mask.
    """
    from kiro_crew.platform import context as context_mod
    from kiro_crew.platform.interfaces import SessionMasks, SpawnIdentity

    state = str(tmp_path.resolve() / "edition-sessions")
    for session in ("alpha", "beta"):
        (Path(state) / session).mkdir(parents=True)
    harness_mask = str(tmp_path.resolve() / "creds/.aws")
    Path(harness_mask).mkdir(parents=True)

    class _Policy:
        def session_masks(self, identity):
            return SessionMasks(
                hidden_dirs=(state,), readonly_dirs=(f"{state}/{identity.session_key}",)
            )

    monkeypatch.setattr(context_mod, "current_context", lambda: SimpleNamespace(sandbox=_Policy()))
    monkeypatch.setattr("kiro_crew.sandbox.credential_mask_applies", lambda mode: True)
    _launch_env(monkeypatch)

    seen = {}
    for session in ("alpha", "beta"):
        host = _FakeHost(tmp_path)
        rec = _Recording()
        _run_launch(
            host,
            _request(
                extra_hidden_dirs=(harness_mask,),
                identity=SpawnIdentity(session_key=session),
            ),
            _launch_tools(rec, scratch=_Scratch(tmp_path / f"scratch-{session}")),
        )
        seen[session] = (rec, host)

    for session, other in (("alpha", "beta"), ("beta", "alpha")):
        rec, host = seen[session]
        assert rec.wrap_kwargs["extra_hidden_dirs"] == (harness_mask, state)
        assert rec.wrap_kwargs["extra_readonly_windows"] == (f"{state}/{session}",)
        assert f"{state}/{other}" not in rec.wrap_kwargs["extra_readonly_windows"]
        # One mask list for every reader: the SSH forward verdict and the recorded set a
        # sandbox-refusal diagnosis re-runs.
        assert rec.forward_args == ("auto", (harness_mask, state))
        assert host._sandbox_hidden_dirs == (harness_mask, state)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no mask-capable backend")
@pytest.mark.parametrize("internal_sandbox_enabled", [True, False], ids=["enabled", "disabled"])
def test_a_masked_macos_launch_refuses_nested_kiro_sandboxes(
    internal_sandbox_enabled, monkeypatch, tmp_path
) -> None:
    from kiro_crew.acp import launch as launch_mod
    from kiro_crew.platform import context as context_mod
    from kiro_crew.platform.interfaces import SessionMasks, SpawnIdentity

    state = tmp_path.resolve() / "edition-sessions"
    state.mkdir()
    policy = SimpleNamespace(session_masks=lambda identity: SessionMasks(hidden_dirs=(str(state),)))
    monkeypatch.setattr(context_mod, "current_context", lambda: SimpleNamespace(sandbox=policy))
    monkeypatch.setattr("kiro_crew.sandbox.credential_mask_applies", lambda mode: True)
    monkeypatch.setattr(
        launch_mod, "sys", SimpleNamespace(platform="darwin", executable=sys.executable)
    )
    monkeypatch.setattr(
        launch_mod, "kiro_internal_sandbox_enabled", lambda: internal_sandbox_enabled
    )
    _launch_env(monkeypatch)
    host = _FakeHost(tmp_path)
    scratch = _Scratch(tmp_path / "scratch")
    rec = _Recording()
    tools = _launch_tools(rec, scratch=scratch, delegate=True)
    request = _request(identity=SpawnIdentity("alpha"))

    if internal_sandbox_enabled:
        with pytest.raises(launch_mod.SessionMaskRefused, match="two cannot nest"):
            _run_launch(host, request, tools)
        assert scratch.allocated_labels == []
        assert rec.wrap_kwargs == {}
        assert rec.calls == ["apply_pod_bundle_spawn"]
    else:
        _run_launch(host, request, tools)
        assert rec.wrap_kwargs["extra_hidden_dirs"] == (str(state),)
        assert rec.wrap_kwargs["is_kiro_cli"] is True
        assert "create_subprocess_limited" in rec.calls


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no mask-capable backend")
def test_a_session_window_inside_the_harness_mask_is_dropped(monkeypatch, tmp_path) -> None:
    """Merged, the two masks are one caller list, so the tail drops a session window
    that would re-open the harness's credential mask before it merges them."""
    from kiro_crew.platform import context as context_mod
    from kiro_crew.platform.interfaces import SessionMasks, SpawnIdentity

    harness_mask = str(tmp_path.resolve() / "creds/.aws")
    own = str(Path(harness_mask) / "sso")
    Path(own).mkdir(parents=True)

    class _Policy:
        def session_masks(self, identity):
            return SessionMasks(hidden_dirs=(harness_mask,), readonly_dirs=(own,))

    monkeypatch.setattr(context_mod, "current_context", lambda: SimpleNamespace(sandbox=_Policy()))
    monkeypatch.setattr("kiro_crew.sandbox.credential_mask_applies", lambda mode: True)
    _launch_env(monkeypatch)
    rec = _Recording()
    _run_launch(
        _FakeHost(tmp_path),
        _request(extra_hidden_dirs=(harness_mask,), identity=SpawnIdentity("alpha")),
        _launch_tools(rec, scratch=_Scratch(tmp_path / "scratch")),
    )
    assert rec.wrap_kwargs["extra_hidden_dirs"] == (harness_mask,)
    assert rec.wrap_kwargs["extra_readonly_windows"] == ()


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no mask-capable backend")
def test_a_session_mask_refuses_an_unwrapped_launch_and_reclaims_the_launcher(
    monkeypatch, tmp_path
) -> None:
    from kiro_crew.acp.client_lifecycle import _discard_sandbox_cleanup
    from kiro_crew.acp.launch import SessionMaskRefused
    from kiro_crew.platform import context as context_mod
    from kiro_crew.platform.interfaces import SessionMasks, SpawnIdentity

    state = tmp_path.resolve() / "edition-sessions"
    state.mkdir()
    policy = SimpleNamespace(session_masks=lambda identity: SessionMasks(hidden_dirs=(str(state),)))
    monkeypatch.setattr(context_mod, "current_context", lambda: SimpleNamespace(sandbox=policy))
    monkeypatch.setattr("kiro_crew.sandbox.credential_mask_applies", lambda mode: True)
    _launch_env(monkeypatch)
    host = _FakeHost(tmp_path)
    rec = _Recording()
    cleanup = tmp_path / "launcher.sh"

    async def _unwrapped(argv, **kwargs):
        rec.calls.append("wrap_argv_async")
        rec.wrap_kwargs = kwargs
        cleanup.write_text("launcher", encoding="utf-8")
        return list(argv), str(cleanup)

    def _discard():
        host.cleanup_discards += 1
        _discard_sandbox_cleanup(host)

    monkeypatch.setattr(host, "_discard_sandbox_cleanup", _discard)
    tools = dataclasses.replace(
        _launch_tools(rec, scratch=_Scratch(tmp_path / "scratch")),
        wrap_argv_async=_unwrapped,
        wrapped_by_crew_sandbox=lambda argv: False,
    )
    with pytest.raises(SessionMaskRefused):
        _run_launch(host, _request(identity=SpawnIdentity("alpha")), tools)

    assert rec.wrap_kwargs["extra_hidden_dirs"] == (str(state),)
    assert "create_windows_cleanup_owned_process" not in rec.calls
    assert "create_subprocess_limited" not in rec.calls
    assert host._sandbox_wrapped_by_crew is False
    assert host.cleanup_discards == 1
    assert host._sandbox_cleanup is None
    assert not cleanup.exists()


@pytest.mark.parametrize(
    "hard, scoped, refused",
    [(True, False, True), (True, True, False), (False, False, False)],
    ids=["hard-unscoped", "hard-scoped", "off-unscoped"],
)
def test_hard_mode_refuses_a_launch_whose_argv_has_no_scope(
    monkeypatch, tmp_path, hard: bool, scoped: bool, refused: bool
) -> None:
    """Every start, the first one and any retry, is checked on the argv it would run.

    The user manager can go away after admission or after a retry's own check, and then
    ``cgroup_scope_argv`` returns the argv unwrapped; in Shared Crew hard mode that start
    must be refused with nothing spawned, not run without its ceilings.
    """
    from kiro_crew.acp import launch as launch_mod
    from kiro_crew.shared_crew.containment import ContainmentUnavailable

    _launch_env(monkeypatch)
    monkeypatch.setattr(launch_mod, "_hard_limits_on", lambda: hard, raising=False)
    host = _FakeHost(tmp_path)
    rec = _Recording()
    discards: list[int] = []
    monkeypatch.setattr(host, "_discard_sandbox_cleanup", lambda: discards.append(1))
    tools = _launch_tools(rec, scratch=_Scratch(tmp_path / "scratch"), scoped=scoped)

    if refused:
        with pytest.raises(ContainmentUnavailable, match="without a cgroup scope"):
            _run_launch(host, _request(), tools)
        assert "create_subprocess_limited" not in rec.calls, "nothing starts unscoped"
        assert discards == [1], "the launcher file the wrap made is reclaimed"
    else:
        _run_launch(host, _request(), tools)
        assert "create_subprocess_limited" in rec.calls


def test_a_forward_the_wrap_dropped_is_the_one_the_tail_records_and_scrubs_with(
    monkeypatch, tmp_path
) -> None:
    """The wrap re-judges the forward on the tier it applies; its verdict wins.

    The tail judged the forward on (``_forward`` answers True), then the wrap
    dropped it (a floor raised between the two reads). A record of the tail's own
    verdict would let a server the engine starts later be handed the socket the
    engine's wrap took away, and the parent-side scrub would keep it for a
    passthrough wrap that relies on that scrub.
    """
    _launch_env(monkeypatch)
    # The withheld-socket notice is not under test; with no socket it never runs.
    monkeypatch.delenv("SSH_AUTH_SOCK", raising=False)
    host = _FakeHost(tmp_path)
    rec = _Recording()
    scrubbed_with: list[bool] = []

    async def _dropping_wrap(argv, **kwargs):
        # Reports the drop to a caller that hands it a list, as ``wrap_argv`` does.
        kwargs.get("forward_ssh_auth_sock_out", []).append(False)
        return ["sandbox", *argv], None

    def _scrub(env, *, forward_ssh_auth_sock=False):
        scrubbed_with.append(forward_ssh_auth_sock)
        return env

    tools = dataclasses.replace(
        _launch_tools(rec, scratch=_Scratch(None)),
        wrap_argv_async=_dropping_wrap,
        scrub_agent_subprocess_env=_scrub,
    )
    _run_launch(host, _request(), tools)

    assert host._ssh_auth_sock_forwarded is False
    assert scrubbed_with == [False]


def test_the_child_environment_is_built_in_one_fixed_order(monkeypatch, tmp_path) -> None:
    """Each driver step sees exactly what the tail has built before it, and no more.

    The order is the contract: the scrub runs AFTER the driver's credential repair so
    no resolver reintroduces a denied variable, the interpreter is pinned after the
    scrub and after ``extra_env`` so configuration cannot redirect it, and the driver
    marks its child after the orphan-sweep marker it is paired with.
    """
    _launch_env(monkeypatch, SECRET_TOKEN="x")
    seen: dict[str, dict[str, str]] = {}

    async def _before(env, spawned_binary):
        seen["before_scrub"] = dict(env)
        env["REPAIRED"] = spawned_binary or ""
        return env

    def _step(name):
        def _record(env):
            seen[name] = dict(env)

        return _record

    host = _FakeHost(tmp_path)
    rec = _Recording()
    _run_launch(
        host,
        _request(
            env_before_scrub=_before,
            env_after_scrub=_step("after_scrub"),
            env_after_marker=_step("after_marker"),
            env_after_scratch=_step("after_scratch"),
            pod_home_remap=True,
        ),
        _launch_tools(rec, scratch=_Scratch(tmp_path / "scratch")),
    )

    before = seen["before_scrub"]
    assert before["PATH"] == "/usr/bin:/augmented" and before["EXTRA"] == "1"
    assert before["SECRET_TOKEN"] == "x", "the driver step runs before the scrub"
    after_scrub = seen["after_scrub"]
    assert "SECRET_TOKEN" not in after_scrub and after_scrub["REPAIRED"] == "/opt/bin/host"
    assert after_scrub["KIROCREW_RUNTIME_PYTHON"] == sys.executable
    assert "POD_REMAP" not in after_scrub and "KIROCREW_SPAWNED" not in after_scrub
    after_marker = seen["after_marker"]
    assert after_marker["POD_REMAP"] == "True" and after_marker["KIROCREW_SPAWNED"] == "1"
    after_scratch = seen["after_scratch"]
    assert after_scratch["KIROCREW_SCRATCH"] == str(tmp_path / "scratch")
    assert "PYTEST_XDIST_AUTO_NUM_WORKERS" not in after_scratch
    child = rec.factory_kwargs["env"]
    assert child["PYTEST_XDIST_AUTO_NUM_WORKERS"] == "2"
    assert host._child_env_names == frozenset(child), "the names the child got, no more"
    assert rec.calls.index("scrub_agent_subprocess_env") < rec.calls.index(
        "apply_pod_home_remap:True"
    )


def test_a_failed_spawn_releases_the_workspace_and_the_sandbox_launcher(
    monkeypatch, tmp_path
) -> None:
    """The process never existed, so nothing else will reclaim what the tail built."""
    _launch_env(monkeypatch)
    for error in (OSError("exec failed"), asyncio.CancelledError()):
        host = _FakeHost(tmp_path)
        with pytest.raises(type(error)):
            _run_launch(
                host,
                _request(),
                _launch_tools(_Recording(), scratch=_Scratch(None), spawn_error=error),
            )
        # One discard before the bind, one for the failure.
        assert host.workspace_discards == 2
        assert host.cleanup_discards == 1


def test_the_spawn_hands_the_recorder_the_wraps_own_argv_and_script(monkeypatch, tmp_path) -> None:
    """The confinement check trusts a launcher only from this record.

    The recorder gets the argv the wrap returned (before the cgroup scope) and the
    launcher script the wrap generated, so it can tell a real launcher spawn from a
    command that only looks like one.
    """
    _launch_env(monkeypatch)
    recorded: list[tuple] = []
    tools = dataclasses.replace(
        _launch_tools(_Recording(), scratch=_Scratch(None)),
        remember_namespace_launcher=lambda *args: recorded.append(args),
    )
    _run_launch(_FakeHost(tmp_path), _request(), tools)
    assert recorded == [(99_999_999_999, ("sandbox", "/opt/bin/host", "acp"), "/run/launcher.sh")]


@pytest.mark.parametrize("wrapped", [True, False])
def test_the_spawn_keeps_its_own_wrap_for_another_command(wrapped, monkeypatch, tmp_path) -> None:
    """Same masks, and the tier and SSH forward the spawn got, not the ones it asked for."""
    _launch_env(monkeypatch)
    calls: list[tuple[list[str], dict]] = []

    async def _wrap(argv, **kwargs):
        calls.append((argv, kwargs))
        kwargs.get("forward_ssh_auth_sock_out", []).append(False)
        kwargs.get("applied_tier_out", []).append("strict" if wrapped else "off")
        return [*(["KIROCREW_SANDBOX_ACTIVE=1"] if wrapped else []), *argv], None

    host = _FakeHost(tmp_path)
    tools = dataclasses.replace(
        _launch_tools(_Recording(), scratch=_Scratch(None)),
        wrap_argv_async=_wrap,
        effective_sandbox_tier=lambda _mode: "standard",
        wrapped_by_crew_sandbox=lambda _argv: wrapped,
    )
    _run_launch(host, _request(), tools)
    kept = host._sandbox_command
    assert kept is not None and (kept.wrap is not None) is wrapped
    if kept.wrap is None:
        return
    asyncio.run(kept.around(["server"]))
    (_engine, asked), (command, again) = calls
    assert command == ["server"]
    assert (again.pop("mode"), again.pop("forward_ssh_auth_sock")) == ("strict", False)
    # A server's own Python settings stay; the engine adds them after its scrub.
    assert (asked.pop("strip_python_env"), again.pop("strip_python_env")) == (True, False)
    # What the spawn alone asks for or reads back.
    asked = {k: v for k, v in asked.items() if k != "is_kiro_cli" and not k.endswith("_out")}
    del asked["mode"], asked["forward_ssh_auth_sock"]
    assert again == asked


def test_a_respawn_joins_the_tree_its_previous_process_staged(monkeypatch, tmp_path) -> None:
    """A respawn exposes the previous process's directory instead of hiding its work."""
    _launch_env(monkeypatch)
    previous = tmp_path / "previous"
    host = _FakeHost(tmp_path)
    host._scratch_dir = previous
    scratch = _Scratch(tmp_path / "fresh")
    rec = _Recording()
    _run_launch(host, _request(), _launch_tools(rec, scratch=scratch))

    assert host._shared_scratch == previous and scratch.validated == [previous]
    assert host._scratch_dir == tmp_path / "fresh"
    assert rec.wrap_kwargs["extra_private_dirs"] == (str(tmp_path / "fresh"), str(previous))


def test_a_scratch_that_cannot_be_allocated_spawns_with_the_inherited_temp(
    monkeypatch, tmp_path, caplog
) -> None:
    _launch_env(monkeypatch)
    host = _FakeHost(tmp_path)
    rec = _Recording()
    with caplog.at_level(logging.WARNING, logger="kiro_crew.acp.client"):
        _run_launch(host, _request(), _launch_tools(rec, scratch=_Scratch(None, fail=True)))
    assert host._scratch_dir is None
    assert rec.wrap_kwargs["extra_private_dirs"] == ()
    assert "KIROCREW_SCRATCH" not in rec.factory_kwargs["env"]
    assert any("could not allocate" in r.getMessage() for r in caplog.records)


def test_the_inherited_scratch_exports_are_judged_before_any_configured_layer(
    monkeypatch, tmp_path
) -> None:
    """The drop sees the gateway's own environment, not ``agent.env`` or ``extra_env``."""
    _launch_env(monkeypatch, TMPDIR="/gateway/inherited")
    scratch = _Scratch(None, fail=True)
    tools = dataclasses.replace(
        _launch_tools(_Recording(), scratch=scratch),
        agent_env_overlay=lambda: {"TMPDIR": "/operator/agent-env"},
    )
    _run_launch(_FakeHost(tmp_path), _request(extra_env={"TMPDIR": "/driver/extra"}), tools)
    assert scratch.dropped_from["TMPDIR"] == "/gateway/inherited"


def test_only_the_guarding_driver_allocates_scratch_through_its_guarded_hop(
    monkeypatch, tmp_path
) -> None:
    """The runtime has always allocated through its guarded hop; the client never has."""
    _launch_env(monkeypatch)
    for guarded in (False, True):
        host = _FakeHost(tmp_path)
        scratch = _Scratch(tmp_path / "s")
        _run_launch(
            host,
            _request(guard_scratch_hops=guarded, scratch_label="runtime"),
            _launch_tools(_Recording(), scratch=scratch),
        )
        assert ("allocate_scratch" in host.guarded) is guarded
        assert scratch.allocated_labels == ["runtime"]


def test_a_host_with_its_own_sandbox_enters_a_verified_workspace(monkeypatch, tmp_path) -> None:
    _launch_env(monkeypatch)
    for internal in (False, True):
        rec = _Recording()
        _run_launch(
            _FakeHost(tmp_path),
            _request(internal_sandbox=internal),
            _launch_tools(rec, scratch=_Scratch(None)),
        )
        assert ("bind_voice_safe_agent_workspace_async" in rec.calls) is internal
        assert rec.factory_kwargs["chdir_fd"] == (7 if internal else None)
        # The pod step receives the driver's verdict instead of re-deriving it
        # from the backend, so a per-route answer reaches the sandbox wrap.
        assert rec.pod_internal_sandbox is internal


def test_the_driver_names_the_scope_and_the_launch_reports_it(monkeypatch, tmp_path) -> None:
    _launch_env(monkeypatch)
    rec = _Recording()
    launched = _run_launch(
        _FakeHost(tmp_path),
        _request(scope_argv=lambda argv: (["named", *argv], "kirocrew-x.scope")),
        _launch_tools(rec, scratch=_Scratch(None)),
    )
    assert rec.factory_argv[:2] == ["named", "scope"]
    assert launched.scope_unit == "kirocrew-x.scope"


def test_only_a_session_host_without_a_cgroup_scope_is_an_oom_target(monkeypatch, tmp_path) -> None:
    """No scope means no memory.max over the tree, so the host OOM killer must
    prefer it to the gateway; a scoped tree keeps the unbiased profile. A scope
    with no CPUWeight gets its own profile, which lowers the tree by nice."""
    from kiro_crew import sandbox
    from kiro_crew.sandbox import (
        RLIMIT_PROFILE_SESSION_HOST,
        RLIMIT_PROFILE_UNBOUNDED_SESSION_HOST,
    )

    _launch_env(monkeypatch)
    profiles = {}
    for case, scoped, props in (
        ("weighted scope", True, ("-p", "CPUWeight=100")),
        ("unweighted scope", True, ("-p", "TasksMax=512")),
        ("no scope", False, ()),
    ):
        rec = _Recording()
        _run_launch(
            _FakeHost(tmp_path),
            _request(),
            _launch_tools(rec, scratch=_Scratch(None), scoped=scoped, scope_props=props),
        )
        profiles[case] = rec.factory_kwargs["profile"]
    assert profiles["weighted scope"] == RLIMIT_PROFILE_SESSION_HOST
    assert profiles["no scope"] == RLIMIT_PROFILE_UNBOUNDED_SESSION_HOST
    assert profiles["unweighted scope"] not in (
        RLIMIT_PROFILE_SESSION_HOST,
        RLIMIT_PROFILE_UNBOUNDED_SESSION_HOST,
    )
    assert profiles["unweighted scope"] == sandbox.RLIMIT_PROFILE_UNWEIGHTED_SESSION_HOST


def test_only_a_driver_that_brings_a_retry_retries_the_spawn(monkeypatch, tmp_path) -> None:
    _launch_env(monkeypatch)
    attempts: list[str] = []

    async def _retrying(factory):
        attempts.append("retry-wrapper")
        return await factory()

    rec = _Recording()
    _run_launch(
        _FakeHost(tmp_path),
        _request(),
        _launch_tools(rec, scratch=_Scratch(None), retrying=_retrying),
    )
    assert attempts == ["retry-wrapper"] and rec.calls.count("create_subprocess_limited") == 1


def _per_process_hosts() -> frozenset[str]:
    """The backend ids the client launches through an adapter, read off the sets."""
    from kiro_crew.agent_sdk.backends import ACP_BACKENDS_ACP_RUNTIME

    return frozenset(ACP_BACKENDS_KNOWN - ACP_BACKENDS_ACP_RUNTIME)


def _host_name_re(hosts: frozenset[str]) -> re.Pattern[str]:
    """An identifier that names one of *hosts*: the bare id (its adapter module),
    its identity test, its backend constant, a host-prefixed helper or field, an
    alias of its adapter module, its adapter class, or a host's vault plumbing."""
    ids = "|".join(sorted(hosts))
    classes = "|".join(sorted(host.capitalize() for host in hosts))
    return re.compile(
        r"^(?:(?:%s)|_?is_(?:%s)|ACP_BACKEND_(?:%s)|_(?:%s)_\w+|(?:%s)_(?:mod|harness|launch)"
        r"|(?:%s)Launch|_vault_secret\w*)$" % (ids, ids, ids.upper(), ids, ids, classes)
    )


def _host_tokens(source: str, hosts: frozenset[str]) -> list[str]:
    """Every CODE token of *source* that names one of *hosts*.

    Via ``tokenize``, so comments never count. Identifiers match :func:`_host_name_re`;
    a literal counts only when its value is a host id (``"deepseek"``, ``f"{x}deepseek"``).
    """
    import ast
    import io
    import tokenize

    names = _host_name_re(hosts)
    found: list[str] = []
    for token in tokenize.generate_tokens(io.StringIO(textwrap.dedent(source)).readline):
        if token.type == tokenize.NAME and names.match(token.string):
            found.append(token.string)
        elif token.type == tokenize.FSTRING_MIDDLE and token.string in hosts:
            found.append(token.string)
        elif token.type == tokenize.STRING:
            try:
                value = ast.literal_eval(token.string)
            except (ValueError, SyntaxError):
                continue
            if isinstance(value, str) and value in hosts:
                found.append(token.string)
    return found


def test_the_shared_launch_code_names_no_per_process_host() -> None:
    """harness-parity H13: the code every host shares carries no host's conditional.

    A source read: ``if self.backend == "deepseek":`` is inert on kiro, so the golden
    stays green. Host needs belong in ``acp/harness/<host>.py``.
    """
    from kiro_crew.acp import launch as launch_mod
    from kiro_crew.acp import runtime as runtime_mod

    shared = {
        "launch.launch": launch_mod.launch,
        "AcpClient._spawn": client_mod.AcpClient._spawn,
        "acp.client._launch_tools": client_mod._launch_tools,
        "AcpRuntime._spawn_admitted": runtime_mod.AcpRuntime._spawn_admitted,
        "acp.runtime._launch_tools": runtime_mod._launch_tools,
    }
    hosts = _per_process_hosts()
    assert {"claude", "opencode", "goose", "pi", "deepseek"} <= hosts
    named = {
        where: sorted(set(_host_tokens(inspect.getsource(fn), hosts)))
        for where, fn in shared.items()
    }
    assert named == {where: [] for where in shared}


def test_the_host_token_scan_can_fail() -> None:
    hosts = _per_process_hosts()
    for spelling in (
        "if self._is_deepseek:\n    pass\n",
        "if self._deepseek_gate_nonce:\n    pass\n",
        "ok = backend == ACP_BACKEND_PI\n",
        "keys = self._vault_secret_env_keys\n",
        'if self.backend == "deepseek":\n    pass\n',
        "deepseek_mod.after_spawn(self)\n",
        "x = 'opencode'\n",
        "if self.is_deepseek:\n    pass\n",
        "ok = plan.is_pi\n",
        "from kiro_crew.acp.harness import deepseek\n",
        "adapter = deepseek.DeepseekLaunch()\n",
        "adapter = OpencodeLaunch()\n",
        'if self.backend == f"deepseek":\n    pass\n',
        'name = f"{prefix}opencode"\n',
        'name = f"{opencode_mod.x}"\n',
    ):
        assert _host_tokens(spelling, hosts), spelling
    for spelling in (
        "ok = self._is_kiro\n",
        "ok = self.is_kiro_cli\n",
        "ok = backend == ACP_BACKEND_KIRO\n",
        "label = spawn_label\n",
        "pipe = 1  # deepseek and pi need no step here\n",
        'def f():\n    """The deepseek host is launched elsewhere."""\n',
        'name = "kiro"\n',
        "pid = self._process.pid\n",
        "stdin = asyncio.subprocess.PIPE\n",
        'msg = f"{binary} not found (deepseek-free)"\n',
        "adapter = KiroHarness()\n",
    ):
        assert not _host_tokens(spelling, hosts), spelling


def test_the_post_spawn_stop_gets_the_spawns_own_instance_token(monkeypatch, tmp_path) -> None:
    """The token the spawn stamps on the child's environment is the one the post-spawn
    stop vouches a reaped leader's group with."""
    from unittest.mock import AsyncMock

    from kiro_crew.acp import launch as launch_mod
    from kiro_crew.constants import KIROCREW_SPAWN_INSTANCE_ENV

    _launch_env(monkeypatch)
    stop = AsyncMock()
    monkeypatch.setattr(launch_mod, "_stop_a_child_that_mounted_a_refused_tree", stop)

    def _stamp(env):
        env[KIROCREW_SPAWN_INSTANCE_ENV] = "instance-0123"

    _run_launch(
        _FakeHost(tmp_path),
        _request(env_after_marker=_stamp),
        _launch_tools(_Recording(), scratch=_Scratch(None)),
    )
    assert stop.await_args.args[-1] == "instance-0123"
