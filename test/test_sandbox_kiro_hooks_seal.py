"""The user's hooks directory (``~/.kiro/hooks``) is read-only to every agent.

kiro-cli loads its ``*.json`` hooks and Crew fires them on its permission path, so an
agent that could delete or rewrite one would turn the person's own ``PreToolUse`` gate
off. The agent's file tools are refused there and both launchers seal it read-only,
beside the agents tree; an absent directory is created so the seal has one to bind.
Reads stay open.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from pathlib import Path

import pytest
from hook_root_helpers import admitted_tmp_path_fixture, hook_plant_root_fixture  # noqa: F401

from kiro_crew import agent, sandbox, sandbox_plan, sandbox_seatbelt, security
from kiro_crew.config import config_path
from kiro_crew.hooks import TOOL_DENY, HookManager, HooksConfig
from kiro_crew.llm_helpers_parts.tool_input_denials import _edit_target_denial
from kiro_crew.sandbox_plan import (
    BACKEND_NAMESPACE,
    BACKEND_SEATBELT,
    SandboxRequest,
    plan_confinement,
)
from kiro_crew.security import is_sensitive_path, is_sensitive_write_path
from kiro_crew.security import paths as security_paths
from kiro_crew.subprocess_pool import SubprocessPoolTimeout

_POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="POSIX paths only")


@pytest.fixture
def hooks_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home with a data home and a ``~/.kiro``, read where the sandbox reads them."""
    home = tmp_path / "home"
    crew = home / ".kiro" / "crew"
    crew.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("KIRO_HOME", raising=False)
    monkeypatch.setattr(sandbox, "config_dir", lambda: crew)
    monkeypatch.setattr(sandbox, "kiro_agents_dir", lambda: home / ".kiro" / "agents")
    monkeypatch.setattr(agent, "_DEFAULT_KIRO_HOOKS_DIR", home / ".kiro" / "hooks")
    return home


@_POSIX_ONLY
@pytest.mark.parametrize("backend", [BACKEND_NAMESPACE, BACKEND_SEATBELT])
def test_the_hooks_directory_is_sealed_beside_the_agents_tree(
    hooks_home: Path, backend: str
) -> None:
    hooks = str(hooks_home / ".kiro" / "hooks")
    request = SandboxRequest(tier="standard", backend=backend)
    plan = plan_confinement(request, sandbox._live_plan_host(request))
    assert hooks in plan.readonly
    assert str(hooks_home / ".kiro" / "agents") in plan.readonly
    if backend == BACKEND_SEATBELT:
        profile = sandbox_seatbelt.render_seatbelt_profile(plan)
        assert f'(deny file-write* (subpath "{hooks}"))' in profile


@_POSIX_ONLY
def test_an_absent_hooks_directory_is_created_once_for_the_seal(hooks_home: Path) -> None:
    hooks = hooks_home / ".kiro" / "hooks"
    assert sandbox._materialize_kiro_hooks_dirs() == [str(hooks)]
    assert hooks.is_dir()
    assert (hooks.stat().st_mode & 0o777) == 0o700
    assert sandbox._materialize_kiro_hooks_dirs() == []


@_POSIX_ONLY
@pytest.mark.parametrize("suffix", ["", "/"], ids=["plain-link", "trailing-slash-link"])
def test_a_dangling_hooks_link_gets_its_referent_created_for_the_seal(
    hooks_home: Path, suffix: str
) -> None:
    hooks = hooks_home / ".kiro" / "hooks"
    (hooks_home / "dotfiles").mkdir()
    referent = hooks_home / "dotfiles" / "hooks"
    link_value = str(referent) + suffix
    os.symlink(link_value, hooks)  # a Path would drop the trailing slash
    assert sandbox._materialize_kiro_hooks_dirs() == [str(referent)]
    assert referent.is_dir() and not referent.is_symlink()
    assert (referent.stat().st_mode & 0o777) == 0o700
    assert hooks.is_symlink()
    assert os.readlink(hooks) == link_value
    assert str(referent) in sandbox._resolved_kiro_hooks_targets()
    assert sandbox._materialize_kiro_hooks_dirs() == []


def test_the_file_tools_may_read_but_not_write_a_hook() -> None:
    hook = str(Path.home() / ".kiro" / "hooks" / "guard.json")
    assert is_sensitive_write_path(hook)
    assert is_sensitive_write_path("~/.kiro/hooks/guard.json")
    assert not is_sensitive_path(hook)


def _configure_hooks_dir(value: str) -> None:
    """Write ``agent.kiro_hooks_dir`` where Crew's hooks readers read it."""
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"agent": {"kiro_hooks_dir": value}}), encoding="utf-8")


@_POSIX_ONLY
@pytest.mark.parametrize("backend", [BACKEND_NAMESPACE, BACKEND_SEATBELT])
def test_the_configured_hooks_directory_is_sealed_like_the_default(
    hooks_home: Path, backend: str
) -> None:
    configured = hooks_home / "my" / "hooks"
    configured.mkdir(parents=True)
    _configure_hooks_dir("~/my/hooks")
    assert agent.resolved_kiro_hooks_dir() == configured.resolve()  # Crew reads it
    request = SandboxRequest(tier="standard", backend=backend)
    plan = plan_confinement(request, sandbox._live_plan_host(request))
    assert str(configured) in plan.readonly
    assert str(hooks_home / ".kiro" / "hooks") in plan.readonly
    if backend == BACKEND_SEATBELT:
        profile = sandbox_seatbelt.render_seatbelt_profile(plan)
        assert f'(deny file-write* (subpath "{configured}"))' in profile


@pytest.mark.skipif(sys.platform != "linux", reason="hard-link refusal is Linux-only")
def test_a_hard_linked_hook_in_the_configured_folder_refuses_the_spawn(hooks_home: Path) -> None:
    configured = hooks_home / "my" / "hooks"
    configured.mkdir(parents=True)
    hook = configured / "gate.sh"
    hook.write_text("#!/bin/sh\n", encoding="utf-8")
    _configure_hooks_dir("~/my/hooks")
    request = SandboxRequest(tier="standard", backend=BACKEND_NAMESPACE)
    assert str(configured) in plan_confinement(request, sandbox._live_plan_host(request)).readonly
    os.link(hook, hooks_home / "second-gate.sh")

    with pytest.raises(sandbox.SandboxCeilingUnsealable) as raised:
        plan_confinement(request, sandbox._live_plan_host(request))

    assert str(hook) in str(raised.value)
    assert str(raised.value).endswith("Refusing the spawn.")


@pytest.mark.skipif(sys.platform != "linux", reason="hard-link refusal is Linux-only")
def test_a_link_in_the_configured_folder_is_not_followed_by_the_hard_link_check(
    hooks_home: Path,
) -> None:
    configured = hooks_home / "my" / "hooks"
    configured.mkdir(parents=True)
    outside = hooks_home / "elsewhere" / "gate.sh"
    outside.parent.mkdir()
    outside.write_text("#!/bin/sh\n", encoding="utf-8")
    os.link(outside, hooks_home / "second-gate.sh")
    (configured / "gate.sh").symlink_to(outside)
    _configure_hooks_dir("~/my/hooks")
    request = SandboxRequest(tier="standard", backend=BACKEND_NAMESPACE)

    plan = plan_confinement(request, sandbox._live_plan_host(request))

    assert str(configured) in plan.readonly
    assert str(outside) not in plan.readonly


@_POSIX_ONLY
@pytest.mark.parametrize("form", ["folder", "link", "missing", "later-folder", "later-link"])
def test_a_dotdot_setting_is_never_honoured(
    hooks_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    form: str,
) -> None:
    from kiro_crew.agent_materialization import kiro_hooks

    default = hooks_home / ".kiro" / "hooks"
    default.mkdir()
    configured = hooks_home / "hooks"
    configured.mkdir()
    x = hooks_home / "x"
    evil = hooks_home / "evil" / "sub"
    if form == "folder":
        x.mkdir()
    elif form == "link":
        evil.mkdir(parents=True)
        x.symlink_to(evil)
    _configure_hooks_dir("~/x/../hooks")
    monkeypatch.setattr(kiro_hooks, "_WARNED_REJECTED_KIRO_HOOKS_DIR", None)

    with caplog.at_level(logging.WARNING):
        assert agent.resolved_kiro_hooks_dir() == default
        assert sandbox._configured_kiro_hooks_dirs() == []
        assert security_paths._configured_kiro_hooks_targets() == []
        if form == "later-folder":
            x.mkdir()
        elif form == "later-link":
            evil.mkdir(parents=True)
            x.symlink_to(evil)
        if form.startswith("later-"):
            assert agent.resolved_kiro_hooks_dir() == default
            assert sandbox._configured_kiro_hooks_dirs() == []
            assert security_paths._configured_kiro_hooks_targets() == []
    warnings = [
        record.getMessage()
        for record in caplog.records
        if record.name == agent.logger.name and "agent.kiro_hooks_dir" in record.getMessage()
    ]
    assert len(warnings) == 1, warnings
    assert "write the path without '..'" in warnings[0]


def test_hooks_dir_parent_segment_predicate_accepts_both_separators() -> None:
    from kiro_crew.config.paths import kiro_hooks_dir_has_parent_segment

    assert kiro_hooks_dir_has_parent_segment("a/../b")
    assert kiro_hooks_dir_has_parent_segment(r"a\..\b")
    assert not kiro_hooks_dir_has_parent_segment("a/.../b")
    assert not kiro_hooks_dir_has_parent_segment("a/..b/b")


def test_only_the_hooks_directory_consumers_read_the_config_key() -> None:
    root = Path(__file__).resolve().parents[1] / "src" / "kiro_crew"
    allowed = {
        "agent_materialization/kiro_hooks.py": "the shared reader validates the setting",
        "kiro_hooks_dir_report.py": "names a rejected setting to a person",
        "config/resolution.py": "lists the key as one config set does not change",
        "sandbox_seals.py": "the launch seal snapshots the accepted folder",
        "sandbox_roots_answer.py": "the spawn probe asks the folder as written, before any walk",
        "security/paths.py": "the file-tool fence snapshots the accepted folder",
    }
    found: set[str] = set()
    for path in root.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if '"kiro_hooks_dir"' in text or "'kiro_hooks_dir'" in text:
            found.add(path.relative_to(root).as_posix())
    assert found == set(allowed)


def _case_variant(hooks_home: Path, monkeypatch: pytest.MonkeyPatch, folder: str) -> Path:
    if folder == "state":
        return hooks_home / ".KIRO"
    monkeypatch.setenv("KIROCREW_HOME", str(hooks_home / ".kiro" / "crew"))
    return hooks_home / ".kiro" / "crew" / "SCRATCH"


@_POSIX_ONLY
@pytest.mark.parametrize("folder", ["state", "scratch"])
def test_a_case_variant_of_a_state_folder_is_rejected_where_the_volume_ignores_case(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch, folder: str
) -> None:
    from kiro_crew.config import paths as config_paths

    configured = _case_variant(hooks_home, monkeypatch, folder)
    configured.mkdir(parents=True, exist_ok=True)
    _configure_hooks_dir(str(configured))
    # On a case-insensitive volume the two spellings name one folder.
    monkeypatch.setattr(config_paths, "_same_folder", lambda _first, _second, **_: True)

    assert agent.resolved_kiro_hooks_dir() == hooks_home / ".kiro" / "hooks"
    assert security_paths._configured_kiro_hooks_targets() == []


@_POSIX_ONLY
@pytest.mark.parametrize("folder", ["state", "scratch"])
def test_a_case_variant_of_a_state_folder_is_another_folder_on_a_case_sensitive_volume(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch, folder: str
) -> None:
    configured = _case_variant(hooks_home, monkeypatch, folder)
    (configured.parent / configured.name.lower()).mkdir(parents=True, exist_ok=True)
    try:
        configured.mkdir()
    except FileExistsError:
        pytest.skip("this volume ignores case")
    _configure_hooks_dir(str(configured))

    assert agent.resolved_kiro_hooks_dir() == configured
    assert security_paths._configured_kiro_hooks_targets() == [str(configured)]


_COMPOSED, _DECOMPOSED = "Caf\u00e9", "Cafe\u0301"


@_POSIX_ONLY
def test_a_unicode_variant_holding_the_data_home_is_rejected_where_the_volume_ignores_it(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.config import paths as config_paths

    monkeypatch.setenv("KIROCREW_HOME", str(hooks_home / _DECOMPOSED / "crew"))
    configured = hooks_home / _COMPOSED
    configured.mkdir()
    _configure_hooks_dir(str(configured))
    # On a normalization-insensitive volume the two spellings name one folder.
    monkeypatch.setattr(config_paths, "_same_folder", lambda _first, _second, **_: True)

    assert agent.resolved_kiro_hooks_dir() == hooks_home / ".kiro" / "hooks"
    assert security_paths._configured_kiro_hooks_targets() == []


@_POSIX_ONLY
def test_a_unicode_variant_of_the_data_home_folder_is_another_folder_where_the_volume_keeps_it(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (hooks_home / _DECOMPOSED / "crew").mkdir(parents=True)
    monkeypatch.setenv("KIROCREW_HOME", str(hooks_home / _DECOMPOSED / "crew"))
    configured = hooks_home / _COMPOSED
    try:
        configured.mkdir()
    except FileExistsError:
        pytest.skip("this volume does not keep Unicode forms apart")
    _configure_hooks_dir(str(configured))

    assert agent.resolved_kiro_hooks_dir() == configured
    assert security_paths._configured_kiro_hooks_targets() == [str(configured)]


@_POSIX_ONLY
def test_a_folder_differing_from_the_setting_only_in_case_is_not_fenced(hooks_home: Path) -> None:
    project = hooks_home / "project"
    (project / "Hooks").mkdir(parents=True)
    try:
        (project / "hooks").mkdir()
    except FileExistsError:
        pytest.skip("this volume ignores case")
    _configure_hooks_dir(str(project / "Hooks"))

    assert is_sensitive_write_path(str(project / "Hooks" / "guard.json"))
    assert not is_sensitive_write_path(str(project / "hooks" / "notes.txt"))


@_POSIX_ONLY
def test_a_case_only_sibling_of_an_absent_setting_is_not_fenced(hooks_home: Path) -> None:
    (hooks_home / "Work").mkdir()
    try:
        (hooks_home / "work").mkdir()
    except FileExistsError:
        pytest.skip("this volume ignores case")
    _configure_hooks_dir(str(hooks_home / "Work" / "hooks"))

    assert is_sensitive_write_path(str(hooks_home / "Work" / "hooks" / "guard.json"))
    assert not is_sensitive_write_path(str(hooks_home / "work" / "hooks"))
    assert not is_sensitive_write_path(str(hooks_home / "work" / "hooks" / "notes.txt"))


@_POSIX_ONLY
def test_case_variants_that_meet_in_one_absent_parent_still_count_as_one(tmp_path: Path) -> None:
    from kiro_crew.config import paths as config_paths

    assert config_paths.at_or_under(
        str(tmp_path / "work" / "hooks"), str(tmp_path / "Work" / "hooks"), candidate=True
    )


@_POSIX_ONLY
@pytest.mark.parametrize(
    ("configured_name", "written_name"),
    [(_COMPOSED, _DECOMPOSED), (_DECOMPOSED, _COMPOSED)],
    ids=["nfd-write-into-nfc-folder", "nfc-write-into-nfd-folder"],
)
def test_a_write_in_another_unicode_form_is_fenced_where_the_volume_ignores_it(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch, configured_name: str, written_name: str
) -> None:
    from kiro_crew.security import _child_realpath

    configured = hooks_home / configured_name / "hooks"
    configured.mkdir(parents=True)
    _configure_hooks_dir(str(configured))
    # APFS looks a name up in either form: both spellings open the folder made above.
    real_stat = os.stat
    monkeypatch.setattr(
        os,
        "stat",
        lambda path, *a, **kw: real_stat(str(path).replace(written_name, configured_name)),
    )
    # The resolver child compares the folders and has its own ``os.stat``: run its lookup here.
    monkeypatch.setattr(
        security_paths,
        "_same_folder_on_disk",
        lambda first, second, *, candidate: _child_realpath.same_folder(first, second),
    )
    assert os.path.samefile(hooks_home / written_name / "hooks", configured)

    assert is_sensitive_write_path(str(hooks_home / written_name / "hooks" / "guard.json"))


@_POSIX_ONLY
@pytest.mark.parametrize(
    ("home_name", "asked_name"),
    [
        pytest.param(_COMPOSED, _DECOMPOSED, id="one-form-each"),
        # Each name mixes the forms, so neither is wholly composed or decomposed.
        pytest.param("Caf\u00e9Noe\u0308l", "Cafe\u0301No\u00ebl", id="mixed-forms"),
    ],
)
def test_a_home_spelled_in_another_unicode_form_still_holds_its_sensitive_folders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, home_name: str, asked_name: str
) -> None:
    """macOS opens a home named ``Cafe\u0301`` as ``Caf\u00e9``: the fence matches both forms."""
    from kiro_crew.security import paths_targets

    if sys.platform != "darwin":
        # As on macOS, where the real switch is tested unpatched. ``raising=False`` lets the
        # test fail by its assertions where the switch is absent.
        monkeypatch.setattr(
            paths_targets, "_NAMES_OPEN_IN_EITHER_UNICODE_FORM", True, raising=False
        )
    home = tmp_path / home_name
    (home / ".ssh").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("KIRO_HOME", raising=False)
    security._home_targets_cache.clear()
    asked = str(tmp_path / asked_name / ".ssh" / "id_rsa")
    try:
        assert is_sensitive_path(asked)
        assert is_sensitive_write_path(asked)
    finally:
        security._home_targets_cache.clear()


@_POSIX_ONLY
def test_a_folder_differing_from_the_setting_only_in_unicode_form_is_not_fenced_where_kept_apart(
    hooks_home: Path,
) -> None:
    (hooks_home / _COMPOSED / "hooks").mkdir(parents=True)
    try:
        (hooks_home / _DECOMPOSED / "hooks").mkdir(parents=True)
    except FileExistsError:
        pytest.skip("this volume does not keep Unicode forms apart")
    _configure_hooks_dir(str(hooks_home / _COMPOSED / "hooks"))

    assert is_sensitive_write_path(str(hooks_home / _COMPOSED / "hooks" / "guard.json"))
    assert not is_sensitive_write_path(str(hooks_home / _DECOMPOSED / "hooks" / "notes.txt"))


@pytest.mark.parametrize(
    ("first", "second", "same"),
    [("a", "a", True), ("a", "b", False), ("a", "missing", False), ("missing", "gone", True)],
)
def test_two_spellings_are_one_folder_only_as_the_disk_says(
    tmp_path: Path, first: str, second: str, same: bool
) -> None:
    from kiro_crew.config import paths as config_paths

    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    asked = config_paths._same_folder(str(tmp_path / first), str(tmp_path / second), candidate=True)
    assert asked is same


@_POSIX_ONLY
def test_a_share_that_does_not_answer_is_refused_within_the_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The two lookups run in the resolver child under the gate's deadline, so a wedged
    share costs that child, not the check: the gateway never looks it up itself, the
    comparison is refused rather than answered, and no thread is left behind."""
    import threading

    from kiro_crew.config import paths as config_paths

    monkeypatch.setattr(security_paths, "_path_resolve_degraded", {})
    monkeypatch.setattr(security_paths, "_path_resolve_load_probes", {})
    monkeypatch.setattr(security_paths, "_path_resolve_thread_waits", {})
    share = tmp_path / "Share"
    share.mkdir()
    real_stat = os.stat
    looked_up_here: list[str] = []

    def wedged_stat(path, *args, **kwargs):  # type: ignore[no-untyped-def]
        if os.fspath(path).startswith(str(share)):
            looked_up_here.append(os.fspath(path))  # a hung share, looked up in the gateway
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", wedged_stat)
    syscall = min(security_paths._FS_BLOCKING_SYSCALLS or {6})
    deadlines: list[float | None] = []

    class _WedgedChild:
        def call_op(self, op: int, payload: bytes, timeout: float | None = None) -> bytes:
            deadlines.append(timeout)  # the child stays in stat until this deadline kills it
            raise SubprocessPoolTimeout("stub child wedged", child_syscall=str(syscall).encode())

    monkeypatch.setattr(security_paths, "path_resolve_executor", lambda: _WedgedChild())
    threads_before = set(threading.enumerate())

    with pytest.raises(security_paths.PathResolutionStalled):
        config_paths._same_folder(str(share), str(tmp_path / "share"), candidate=False)

    assert looked_up_here == []
    budget = security_paths._PATH_RESOLVE_TIMEOUT_SECS
    ceiling = budget + min(
        budget * security_paths._PATH_RESOLVE_GRACE_FACTOR,
        security_paths._PATH_RESOLVE_GRACE_MAX_SECS,
    )
    assert len(deadlines) == 1 and deadlines[0] is not None and 0 < deadlines[0] <= ceiling
    assert set(threading.enumerate()) <= threads_before


@_POSIX_ONLY
def test_a_refused_folder_comparison_keeps_the_hooks_folder_fenced(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hooks folder spelled like KIRO_HOME but for case is still fenced when the
    resolver pool is too busy to compare the two: the write is refused, never let through."""
    from kiro_crew import executors, subprocess_pool

    monkeypatch.setattr(security_paths, "_path_resolve_degraded", {})
    monkeypatch.setattr(security_paths, "_path_resolve_load_probes", {})
    monkeypatch.setattr(security_paths, "_path_resolve_thread_waits", {})
    (hooks_home / "kirohome").mkdir()
    configured = hooks_home / "KiroHome"
    configured.mkdir(exist_ok=True)  # one folder on a case-insensitive volume
    monkeypatch.setenv("KIRO_HOME", str(hooks_home / "kirohome"))
    _configure_hooks_dir(str(configured))
    real = executors.path_resolve_executor()
    same_folder_op = getattr(subprocess_pool, "OP_SAME_FOLDER", None)

    class _BusyForComparisons:
        def call_op(self, op: int, payload: bytes, timeout: float | None = None) -> bytes:
            if op == same_folder_op:
                raise TimeoutError("every resolver child is leased")
            return real.call_op(op, payload, timeout)

        def __getattr__(self, name: str) -> object:
            return getattr(real, name)

    monkeypatch.setattr(security_paths, "path_resolve_executor", lambda: _BusyForComparisons())
    security._home_targets_cache.clear()
    try:
        refused = is_sensitive_write_path(str(configured / "guard.json"))
    finally:
        security._home_targets_cache.clear()

    assert refused


@_POSIX_ONLY
def test_a_hooks_setting_whose_comparison_is_refused_is_rejected(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.agent_materialization import kiro_hooks

    def refused(first: str, second: str, *, candidate: bool) -> bool:
        raise security_paths.PathResolutionStalled(first, first)

    monkeypatch.setattr(security_paths, "_same_folder_on_disk", refused)
    (hooks_home / "kirohome").mkdir()
    configured = hooks_home / "KiroHome"
    monkeypatch.setenv("KIRO_HOME", str(hooks_home / "kirohome"))

    resolved, failure = kiro_hooks._kiro_hooks_dir_path_rules(configured)

    assert resolved == configured.resolve()
    assert failure == "it could not be checked in time"


@_POSIX_ONLY
def test_a_file_whose_comparison_is_refused_is_still_no_hooks_folder(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A refused comparison skips no other rule, so the seal never takes a plain file."""
    from kiro_crew.agent_materialization import kiro_hooks

    def refused(first: str, second: str, *, candidate: bool) -> bool:
        raise security_paths.PathResolutionStalled(first, first)

    monkeypatch.setattr(security_paths, "_same_folder_on_disk", refused)
    configured = hooks_home / "KiroHome.json"
    configured.write_text("{}")
    monkeypatch.setenv("KIRO_HOME", str(hooks_home / "kirohome.json"))

    _, failure = kiro_hooks._kiro_hooks_dir_path_rules(configured)

    assert failure == "it is not a folder"
    assert agent.kiro_hooks_dir_within_path_rules(configured) is None


@_POSIX_ONLY
def test_a_hooks_folder_whose_comparison_stalled_is_not_looked_up_again(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stalled comparison may mean a hung share, so no rule stats the folder after it."""
    from kiro_crew.agent_materialization import kiro_hooks

    configured = hooks_home / "KiroHome"
    configured.mkdir()
    stalled: list[bool] = []
    looked_up_after: list[str] = []
    real_stat = os.stat

    def refused(first: str, second: str, *, candidate: bool) -> bool:
        stalled.append(True)
        raise security_paths.PathResolutionStalled(first, first)

    def watching_stat(path, *args, **kwargs):  # type: ignore[no-untyped-def]
        if stalled and os.fspath(path).startswith(str(configured)):
            looked_up_after.append(os.fspath(path))
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(security_paths, "_same_folder_on_disk", refused)
    monkeypatch.setenv("KIRO_HOME", str(hooks_home / "kirohome"))
    monkeypatch.setattr(os, "stat", watching_stat)

    _, failure = kiro_hooks._kiro_hooks_dir_path_rules(configured)

    assert failure == "it could not be checked in time"
    assert looked_up_after == []


@_POSIX_ONLY
def test_a_resolver_child_that_dies_on_a_comparison_is_recorded_as_a_child_fault(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.config import paths as config_paths
    from kiro_crew.subprocess_pool import SubprocessPoolUnavailable

    monkeypatch.setattr(security_paths, "_path_resolve_degraded", {})
    monkeypatch.setattr(security_paths, "_path_resolve_load_probes", {})
    monkeypatch.setattr(security_paths, "_path_resolve_thread_waits", {})
    monkeypatch.setattr(security_paths, "_child_fault_streak", 0)

    class _DyingChild:
        def call_op(self, op: int, payload: bytes, timeout: float | None = None) -> bytes:
            raise SubprocessPoolUnavailable("stub child exited")

    monkeypatch.setattr(security_paths, "path_resolve_executor", lambda: _DyingChild())

    with pytest.raises(security_paths.PathResolutionStalled) as stalled:
        config_paths._same_folder(str(tmp_path / "Share"), str(tmp_path / "share"), candidate=True)

    assert stalled.value.cause == security_paths.StallCause.CHILD_FAULT


class _PoolWedgedOn:
    """The real resolver pool, except that an *ops* request naming *folder* wedges in
    ``stat`` until its deadline; each such deadline is kept in ``deadlines``."""

    def __init__(self, folder: Path, ops: set[int]) -> None:
        from kiro_crew import executors

        self._real = executors.path_resolve_executor()
        self._folder = os.fsencode(str(folder))
        self._ops = ops
        self.deadlines: list[float | None] = []

    def call_op(self, op: int, payload: bytes, timeout: float | None = None) -> bytes:
        if op in self._ops and self._folder in payload:
            self.deadlines.append(timeout)
            syscall = min(security_paths._FS_BLOCKING_SYSCALLS or {6})
            raise SubprocessPoolTimeout("stub child wedged", child_syscall=str(syscall).encode())
        return self._real.call_op(op, payload, timeout)

    def note_filesystem_stall(self) -> None:
        """Kept off the real pool, whose last-child hold would outlive the test."""

    def __getattr__(self, name: str) -> object:
        return getattr(self._real, name)


def _write_refusal_in_a_judgment(
    monkeypatch: pytest.MonkeyPatch, pool: _PoolWedgedOn, home: Path, path: Path
) -> security_paths.UnverifiablePathRefusal:
    """The file-write refusal for *path* inside a tool-gate judgment whose shared budget is
    one lookup's bound, below the bound plus grace a single wait may be entitled to. The
    warm-up writes directly in *home*, which no configured folder can spell on a
    case-insensitive volume."""
    from kiro_crew.security import paths_resolver

    for state in ("_path_resolve_degraded", "_path_resolve_load_probes"):
        monkeypatch.setattr(security_paths, state, {})
    monkeypatch.setattr(security_paths, "_path_resolve_thread_waits", {})
    security._home_targets_cache.clear()
    try:
        # Warm, outside the judgment: the pool's first child and the home target set.
        assert security_paths.sensitive_write_path_refusal(str(home / "warm.txt")) is None
        monkeypatch.setattr(security_paths, "path_resolve_executor", lambda: pool)
        budget = paths_resolver._PATH_RESOLVE_TIMEOUT_SECS
        monkeypatch.setattr(
            paths_resolver,
            "_PATH_RESOLVE_WAIT_CAP_SECS",
            budget,  # flake-ok: the budget is under test; the stub child never waits on it
        )
        with paths_resolver.bounded_judgment():
            refusal = security_paths.sensitive_write_path_refusal(str(path))
    finally:
        security._home_targets_cache.clear()
    assert isinstance(refusal, security_paths.UnverifiablePathRefusal)
    return refusal


@_POSIX_ONLY
def test_a_write_compared_with_the_hooks_folder_waits_only_what_the_judgment_has_left(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The agent's own path is a candidate: a share that does not answer when it is compared
    with the configured folder costs the judgment what it has left, not a full bound."""
    from kiro_crew import subprocess_pool

    configured = hooks_home / "KiroHooks"
    configured.mkdir()
    _configure_hooks_dir(str(configured))
    pool = _PoolWedgedOn(configured, {subprocess_pool.OP_SAME_FOLDER})

    refusal = _write_refusal_in_a_judgment(
        monkeypatch, pool, hooks_home, hooks_home / "kirohooks" / "guard.json"
    )

    assert refusal.resolver_branch.startswith(f"{security_paths.StallStage.CANDIDATE}.")
    budget = security_paths._PATH_RESOLVE_TIMEOUT_SECS
    assert len(pool.deadlines) == 1
    assert pool.deadlines[0] is not None and 0 < pool.deadlines[0] <= budget


@_POSIX_ONLY
@pytest.mark.parametrize("op_name", ["OP_SAME_FOLDER", "OP_REALPATH_MANY"])
def test_a_stall_reading_the_hooks_setting_is_recorded_against_the_targets(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch, op_name: str
) -> None:
    """Comparing the configured folder with ``KIRO_HOME``, or resolving it, is anchor work:
    it keeps its full bound and grace inside a judgment, and its stall is audited as the
    targets', not as the agent's path."""
    from kiro_crew import subprocess_pool

    (hooks_home / "kirohome").mkdir()
    configured = hooks_home / "KiroHome"
    configured.mkdir(exist_ok=True)
    monkeypatch.setenv("KIRO_HOME", str(hooks_home / "kirohome"))
    _configure_hooks_dir(str(configured))
    pool = _PoolWedgedOn(configured, {getattr(subprocess_pool, op_name)})

    refusal = _write_refusal_in_a_judgment(monkeypatch, pool, hooks_home, hooks_home / "notes.txt")

    assert refusal.resolver_branch == (
        f"{security_paths.StallStage.TARGETS}.{security_paths.StallCause.FILESYSTEM_STALL}"
    )
    assert len(pool.deadlines) == 1
    assert pool.deadlines[0] is not None
    assert pool.deadlines[0] > security_paths._PATH_RESOLVE_TIMEOUT_SECS


@_POSIX_ONLY
@pytest.mark.parametrize("backend", [BACKEND_NAMESPACE, BACKEND_SEATBELT])
def test_a_spawn_whose_hooks_comparison_is_refused_still_seals_the_configured_folder(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch, backend: str
) -> None:
    """The reader rejects a setting it could not compare in time, but the seal fails closed."""

    def refused(first: str, second: str, *, candidate: bool) -> bool:
        raise security_paths.PathResolutionStalled(first, first)

    monkeypatch.setattr(security_paths, "_same_folder_on_disk", refused)
    (hooks_home / ".kiro" / "hooks").mkdir()
    (hooks_home / "kirohome").mkdir()
    configured = hooks_home / "KiroHome"
    configured.mkdir(exist_ok=True)  # one folder on a case-insensitive volume
    monkeypatch.setenv("KIRO_HOME", str(hooks_home / "kirohome"))
    _configure_hooks_dir(str(configured))
    security._home_targets_cache.clear()
    try:
        assert agent.resolved_kiro_hooks_dir() == hooks_home / ".kiro" / "hooks"  # fell back
        request = SandboxRequest(tier="standard", backend=backend)
        plan = plan_confinement(request, sandbox._live_plan_host(request))
    finally:
        security._home_targets_cache.clear()
    assert str(configured) in plan.readonly


@_POSIX_ONLY
def test_a_folder_made_between_the_two_lookups_is_compared_not_read_as_another(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.security import _child_realpath

    folder = tmp_path / "Work"
    folder.mkdir()
    other_spelling = tmp_path / "Work-link"
    real_stat = os.stat
    made = []

    def stat_then_make(path, *args, **kwargs):  # type: ignore[no-untyped-def]
        try:
            return real_stat(path, *args, **kwargs)
        finally:
            if os.fspath(path) == str(other_spelling) and not made:
                other_spelling.symlink_to(folder)  # it now names the same folder
                made.append(True)

    monkeypatch.setattr(os, "stat", stat_then_make)

    assert _child_realpath.same_folder(str(other_spelling), str(folder)) is True
    assert made


@_POSIX_ONLY
def test_an_absent_configured_hooks_directory_is_created_for_the_seal(hooks_home: Path) -> None:
    (hooks_home / ".kiro" / "hooks").mkdir()
    (hooks_home / "my").mkdir()
    configured = hooks_home / "my" / "hooks"
    _configure_hooks_dir(str(configured))
    assert sandbox._materialize_kiro_hooks_dirs() == [str(configured)]
    assert (configured.stat().st_mode & 0o777) == 0o700
    assert sandbox._materialize_kiro_hooks_dirs() == []


@_POSIX_ONLY
def test_a_swapped_configured_hooks_ancestor_is_not_followed(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import sandbox_seals

    (hooks_home / ".kiro" / "hooks").mkdir()
    parent = hooks_home / "my"
    parent.mkdir()
    configured = parent / "nested" / "hooks"
    destination = hooks_home / "destination"
    destination.mkdir()
    _configure_hooks_dir(str(configured))
    real_isdir = os.path.isdir
    checked = False

    def swap_after_parent_check(path: object) -> bool:
        nonlocal checked
        result = real_isdir(path)
        if str(path) == str(parent) and not checked:
            checked = True
            parent.rename(hooks_home / "original-my")  # rename-ok: plants a link as an agent would
            parent.symlink_to(destination, target_is_directory=True)
        return result

    monkeypatch.setattr(sandbox_seals.os.path, "isdir", swap_after_parent_check)
    assert sandbox._materialize_kiro_hooks_dirs() == []
    assert not (destination / "nested").exists()


@_POSIX_ONLY
def test_a_configured_ancestor_swapped_after_validation_is_not_resolved_again(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import sandbox_seals

    (hooks_home / ".kiro" / "hooks").mkdir()
    parent = hooks_home / "my"
    parent.mkdir()
    configured = parent / "nested" / "hooks"
    destination = hooks_home / "destination"
    destination.mkdir()
    _configure_hooks_dir(str(configured))
    validated = sandbox_seals._configured_kiro_hooks_dirs

    def swap_after_validation() -> list[str]:
        targets = validated()
        parent.rename(hooks_home / "original-my")  # rename-ok: plants a link as an agent would
        parent.symlink_to(destination, target_is_directory=True)
        return targets

    monkeypatch.setattr(sandbox, "_configured_kiro_hooks_dirs", swap_after_validation)
    assert sandbox._materialize_kiro_hooks_dirs() == []
    assert not (destination / "nested").exists()


@_POSIX_ONLY
def test_a_written_link_re_pointed_after_validation_makes_only_the_resolved_folder(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import sandbox_seals

    (hooks_home / ".kiro" / "hooks").mkdir()
    real = hooks_home / "real"
    real.mkdir()
    elsewhere = hooks_home / "elsewhere"
    elsewhere.mkdir()
    link = hooks_home / "a"
    link.symlink_to(real, target_is_directory=True)
    _configure_hooks_dir("~/a/hooks")
    validated = sandbox_seals._configured_kiro_hooks_dirs

    def re_point_after_validation() -> list[str]:
        targets = validated()
        link.unlink()
        link.symlink_to(elsewhere, target_is_directory=True)
        return targets

    monkeypatch.setattr(sandbox, "_configured_kiro_hooks_dirs", re_point_after_validation)
    assert sandbox._materialize_kiro_hooks_dirs() == [str((real / "hooks").resolve())]
    assert not (elsewhere / "hooks").exists()


@_POSIX_ONLY
def test_a_configured_folder_that_became_a_dangling_link_is_not_followed(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import sandbox_seals

    (hooks_home / ".kiro" / "hooks").mkdir()
    (hooks_home / "my").mkdir()
    configured = hooks_home / "my" / "hooks"
    destination = hooks_home / "destination"
    destination.mkdir()
    _configure_hooks_dir(str(configured))
    validated = sandbox_seals._configured_kiro_hooks_dirs

    def link_after_validation() -> list[str]:
        targets = validated()
        configured.symlink_to(destination / "made", target_is_directory=True)
        return targets

    monkeypatch.setattr(sandbox, "_configured_kiro_hooks_dirs", link_after_validation)
    assert sandbox._materialize_kiro_hooks_dirs() == []
    assert not (destination / "made").exists()


@_POSIX_ONLY
def test_the_configured_folder_is_never_created_by_pathname(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import pinned_fs

    (hooks_home / "my").mkdir()
    configured = hooks_home / "my" / "hooks"
    _configure_hooks_dir(str(configured))
    monkeypatch.setattr(pinned_fs, "supports_pinned_walk", lambda: False)
    # The default folder is made by name, as on main; the configured one never is.
    assert sandbox._materialize_kiro_hooks_dirs() == [str(hooks_home / ".kiro" / "hooks")]
    assert not configured.exists()


def _a_walk_refused_at_the_parent_creates_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, o_path: bool
) -> None:
    from kiro_crew import sandbox_seals

    parent = tmp_path / "parent"
    parent.mkdir()
    real_open = os.open

    def refuse_parent(path: object, *args: object, **kwargs: object) -> int:
        if path == "parent":
            raise PermissionError(13, "Permission denied", path)
        return real_open(path, *args, **kwargs)  # type: ignore[arg-type]

    # ``os`` is the process-wide module, so the patch is undone before any fixture removes tmp_path.
    with monkeypatch.context() as patched_os:
        if not o_path:
            patched_os.delattr(os, "O_PATH", raising=False)
        patched_os.setattr(os, "open", refuse_parent)
        made = sandbox_seals._materialize_configured_kiro_hooks_dir([str(parent / "hooks")])
    assert made == []
    assert not (parent / "hooks").exists()


@_POSIX_ONLY
def test_a_refused_walk_without_o_path_creates_nothing_by_pathname(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _a_walk_refused_at_the_parent_creates_nothing(tmp_path, monkeypatch, o_path=False)


@_POSIX_ONLY
@pytest.mark.skipif(not hasattr(os, "O_PATH"), reason="no O_PATH on this system")
def test_a_walk_refused_where_o_path_exists_creates_nothing_by_pathname(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _a_walk_refused_at_the_parent_creates_nothing(tmp_path, monkeypatch, o_path=True)


@_POSIX_ONLY
@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root reads any folder")
@pytest.mark.skipif(
    not hasattr(os, "O_PATH"), reason="without O_PATH such a folder refuses the walk"
)
def test_an_absent_hooks_folder_under_an_execute_only_folder_is_still_made(
    hooks_home: Path,
) -> None:
    (hooks_home / ".kiro" / "hooks").mkdir()
    outer = hooks_home / "outer"
    (outer / "inner").mkdir(parents=True)
    configured = outer / "inner" / "hooks"
    _configure_hooks_dir(str(configured))
    outer.chmod(0o311)
    try:
        assert sandbox._materialize_kiro_hooks_dirs() == [str(configured)]
    finally:
        outer.chmod(0o755)
    assert configured.is_dir()


@_POSIX_ONLY
@pytest.mark.parametrize(
    ("form", "reason"),
    [
        ("home", "it is the home folder itself"),
        ("outside-home", "it resolves outside"),
        ("data-home", "it is or holds a Kiro state folder"),
        ("sensitive", "it is a sensitive location"),
    ],
)
def test_a_rejected_setting_is_reported_once_per_gateway_start(
    hooks_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    form: str,
    reason: str,
) -> None:
    """The person's hooks in that folder stop running, so the per-turn reader says so once."""
    from kiro_crew.agent_materialization import kiro_hooks

    monkeypatch.setattr(kiro_hooks, "_WARNED_REJECTED_KIRO_HOOKS_DIR", None)
    (hooks_home / "real" / "x").mkdir(parents=True)
    value = {
        "home": "~",
        "outside-home": str(hooks_home.parent / "outside" / "hooks"),
        "data-home": str(hooks_home / ".kiro" / "crew"),
        "sensitive": "~/.ssh/hooks",
    }[form]
    if form == "data-home":
        monkeypatch.setenv("KIROCREW_HOME", value)
    _configure_hooks_dir(value)
    with caplog.at_level(logging.WARNING):
        for _turn in range(3):
            assert agent.resolved_kiro_hooks_dir() == hooks_home / ".kiro" / "hooks"
    warnings = [
        r.getMessage()
        for r in caplog.records
        if r.name == agent.logger.name and "agent.kiro_hooks_dir" in r.getMessage()
    ]
    assert len(warnings) == 1, warnings
    assert reason in warnings[0]
    assert str(hooks_home / ".kiro" / "hooks") in warnings[0]  # the folder read instead
    assert "do not run" in warnings[0]


@_POSIX_ONLY
@pytest.mark.parametrize("value", ["~", "outside-home", "relative/hooks"])
def test_a_setting_crew_rejects_adds_no_seal_and_no_fence(hooks_home: Path, value: str) -> None:
    if value == "outside-home":
        value = str(hooks_home.parent / "outside" / "hooks")
    _configure_hooks_dir(value)
    assert agent.resolved_kiro_hooks_dir() == hooks_home / ".kiro" / "hooks"
    assert sandbox._configured_kiro_hooks_dirs() == []
    assert not is_sensitive_write_path(str(hooks_home / "notes.txt"))


@_POSIX_ONLY
def test_an_unencodable_hooks_setting_falls_back_without_blocking_other_writes(
    hooks_home: Path,
) -> None:
    project = hooks_home / "project"
    project.mkdir()
    _configure_hooks_dir("\ud800")

    assert agent.resolved_kiro_hooks_dir() == hooks_home / ".kiro" / "hooks"
    assert sandbox._configured_kiro_hooks_dirs() == []
    assert security_paths._configured_kiro_hooks_targets() == []
    assert not is_sensitive_write_path(str(project / "notes.txt"))


@_POSIX_ONLY
@pytest.mark.parametrize(
    ("form", "rejected"),
    [
        ("the-root", True),
        ("a-session-folder", True),
        ("a-link-into-it", True),
        ("a-dotdot-into-it", True),
        ("a-sibling-sharing-its-name-prefix", False),
    ],
)
def test_a_setting_in_the_agent_scratch_folder_is_rejected(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch, form: str, rejected: bool
) -> None:
    """A respawned session's scratch window is remounted writable over a seal at its root."""
    from kiro_crew import agent_scratch

    monkeypatch.setenv("KIROCREW_HOME", str(hooks_home / "data"))
    scratch = agent_scratch.scratch_root()
    assert scratch == hooks_home / "data" / "scratch"
    session = scratch / "0a1b2c3d"
    session.mkdir(parents=True)
    sibling = hooks_home / "data" / "scratch-sibling" / "hooks"
    sibling.mkdir(parents=True)
    (hooks_home / "link").symlink_to(session)
    value = {
        "the-root": "~/data/scratch",
        "a-session-folder": "~/data/scratch/0a1b2c3d",
        "a-link-into-it": "~/link",
        "a-dotdot-into-it": "~/data/scratch/0a1b2c3d/../0a1b2c3d",
        "a-sibling-sharing-its-name-prefix": "~/data/scratch-sibling/hooks",
    }[form]
    _configure_hooks_dir(value)
    if rejected:
        assert agent.resolved_kiro_hooks_dir() == hooks_home / ".kiro" / "hooks"
        assert sandbox._configured_kiro_hooks_dirs() == []
        assert not is_sensitive_write_path(str(session / "notes.md"))  # the fence agrees
    else:
        assert agent.resolved_kiro_hooks_dir() == sibling
        assert str(sibling) in sandbox._configured_kiro_hooks_dirs()
        assert is_sensitive_write_path(str(sibling / "guard.json"))


@_POSIX_ONLY
def test_a_setting_that_holds_the_agent_scratch_folder_is_rejected(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A session's scratch folder is one the harness writes, so a hooks folder holding a
    relocated scratch root is rejected by the readers, the seal and the fence alike."""
    from kiro_crew.config import paths as config_paths

    monkeypatch.setenv("KIROCREW_HOME", str(hooks_home / "data"))
    work = hooks_home / "work"
    relocated = work / "scratch"
    relocated.mkdir(parents=True)
    monkeypatch.setenv("KIROCREW_SCRATCH_ROOT", str(relocated))
    monkeypatch.setattr(config_paths, "_scratch_root_override_pin", (str(relocated), relocated))
    _configure_hooks_dir("~/work")
    assert agent.resolved_kiro_hooks_dir() == hooks_home / ".kiro" / "hooks"
    assert sandbox._configured_kiro_hooks_dirs() == []
    assert security_paths._configured_kiro_hooks_targets() == []
    assert not is_sensitive_write_path(str(work / "guard.json"))


@_POSIX_ONLY
def test_a_setting_that_names_a_file_is_rejected(hooks_home: Path) -> None:
    """The readers list a folder, so a file named by the setting is no hooks folder:
    nothing seals or fences it, and an absent folder is still accepted."""
    hook = hooks_home / "work" / "guard.json"
    hook.parent.mkdir(parents=True)
    hook.write_text("{}", encoding="utf-8")
    _configure_hooks_dir("~/work/guard.json")
    assert agent.resolved_kiro_hooks_dir() == hooks_home / ".kiro" / "hooks"
    assert sandbox._configured_kiro_hooks_dirs() == []
    assert security_paths._configured_kiro_hooks_targets() == []
    assert not is_sensitive_write_path(str(hook))
    _configure_hooks_dir("~/work/absent")
    assert agent.resolved_kiro_hooks_dir() == hooks_home / "work" / "absent"
    assert is_sensitive_write_path(str(hooks_home / "work" / "absent" / "guard.json"))


def test_the_resolver_child_names_only_what_is_not_a_folder(tmp_path: Path) -> None:
    """The fence asks the resolver child whether the setting names a folder, so the
    question stays within the gate's budget; a missing name is not a file."""
    import struct

    from kiro_crew.security import _child_realpath
    from kiro_crew.subprocess_pool import OP_NON_FOLDERS, pack_strings, unpack_strings

    folder, file = tmp_path / "folder", tmp_path / "file"
    folder.mkdir()
    file.write_text("x", encoding="utf-8")
    paths = [str(folder), str(file), str(tmp_path / "absent")]
    request = pack_strings(os.fsencode(path) for path in paths)
    response = _child_realpath._handle(struct.pack(">IB", 9, OP_NON_FOLDERS) + request)
    assert response[4] == _child_realpath.STATUS_OK
    assert unpack_strings(response[5:]) == [b"", os.fsencode(str(file)), b""]


@_POSIX_ONLY
def test_an_ignored_data_home_override_moves_neither_the_reader_nor_the_fence(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The readers ignore a ``KIROCREW_HOME`` naming a filesystem root, so the fence takes
    the scratch root from the same data home: a setting naming it adds no target."""
    from kiro_crew import agent_scratch

    monkeypatch.setenv("KIROCREW_HOME", "/")
    monkeypatch.delenv("KIROCREW_SCRATCH_ROOT", raising=False)
    scratch = agent_scratch.scratch_root()
    assert scratch == hooks_home / ".kiro" / "crew" / "scratch"
    session = scratch / "0a1b2c3d"
    session.mkdir(parents=True)
    _configure_hooks_dir("~/.kiro/crew/scratch")
    assert agent.resolved_kiro_hooks_dir() == hooks_home / ".kiro" / "hooks"
    assert not is_sensitive_write_path(str(session / "notes.md"))


@_POSIX_ONLY
def test_the_fence_reads_the_scratch_override_only_once_it_is_pinned(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Validating the override can wait on a share that does not answer, outside the
    gate's resolver budget, so the fence never validates it. Until allocation pins it the
    scratch root is unknown and no setting is excused for sitting in one; once pinned,
    the pinned root (or the default, for a refused override) excuses it as the readers do."""
    from kiro_crew.config import paths as config_paths

    monkeypatch.setenv("KIROCREW_HOME", str(hooks_home / "data"))
    override = hooks_home / "relocated"
    default_scratch = hooks_home / "data" / "scratch"
    for folder in (override / "hooks", default_scratch / "hooks", hooks_home / "automation"):
        folder.mkdir(parents=True)
    monkeypatch.setenv("KIROCREW_SCRATCH_ROOT", str(override))
    monkeypatch.setattr(config_paths, "_scratch_root_override_pin", config_paths._UNSET)

    def _no_validation() -> None:
        raise AssertionError("the write fence validated the scratch override")

    monkeypatch.setattr(config_paths, "_validate_scratch_root_override", _no_validation)
    _configure_hooks_dir("~/automation")
    assert is_sensitive_write_path(str(hooks_home / "automation" / "guard.json"))
    assert not is_sensitive_write_path(str(hooks_home / "notes.txt"))
    for setting, folder in (
        ("~/data/scratch/hooks", default_scratch),
        ("~/relocated/hooks", override),
    ):
        _configure_hooks_dir(setting)
        assert is_sensitive_write_path(str(folder / "hooks" / "guard.json")), setting

    monkeypatch.setattr(config_paths, "_scratch_root_override_pin", (str(override), override))
    _configure_hooks_dir("~/relocated/hooks")
    assert not is_sensitive_write_path(str(override / "hooks" / "guard.json"))
    _configure_hooks_dir("~/data/scratch/hooks")
    assert is_sensitive_write_path(str(default_scratch / "hooks" / "guard.json"))

    monkeypatch.setattr(config_paths, "_scratch_root_override_pin", (str(override), None))
    assert not is_sensitive_write_path(str(default_scratch / "hooks" / "guard.json"))


@_POSIX_ONLY
def test_a_link_before_dotdot_in_kiro_home_keeps_reader_and_fence_aligned(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    default = hooks_home / ".kiro" / "hooks"
    default.mkdir()
    install = hooks_home / "work" / "install"
    install.mkdir(parents=True)
    (hooks_home / "shortcut").symlink_to(install)
    monkeypatch.setenv("KIRO_HOME", str(hooks_home / "shortcut" / ".." / "state"))
    _configure_hooks_dir("~/work")

    assert agent.resolved_kiro_hooks_dir() == default
    assert security_paths._configured_kiro_hooks_targets() == []
    assert not is_sensitive_write_path(str(hooks_home / "work" / "notes.txt"))


@_POSIX_ONLY
def test_a_kiro_home_the_readers_ignore_keeps_the_hooks_folder_fenced(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``kiro_home`` ignores a ``KIRO_HOME`` naming an unsafe target, so the readers accept a
    hooks folder holding it; the fence must not count it as a state root either."""
    from kiro_crew.config import paths as config_paths

    hooks = hooks_home / "automation"
    override = hooks / "kiro"
    override.mkdir(parents=True)
    is_unsafe = config_paths._is_unsafe_home
    monkeypatch.setattr(
        config_paths, "_is_unsafe_home", lambda p: p == override.resolve() or is_unsafe(p)
    )
    monkeypatch.setenv("KIRO_HOME", str(override))
    _configure_hooks_dir("~/automation")

    assert config_paths.kiro_home() == hooks_home / ".kiro"
    assert agent.resolved_kiro_hooks_dir() == hooks
    assert is_sensitive_write_path(str(hooks / "guard.json"))


@_POSIX_ONLY
@pytest.mark.parametrize("spelling", ["absolute", "tilde"])
def test_a_link_before_dotdot_in_home_keeps_reader_and_fence_aligned(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch, spelling: str
) -> None:
    """A ``HOME`` spelled through a link and ``..`` is the folder the reader resolves, and a
    setting whose ``~`` expands to that ``..`` is rejected by the fence as by the reader."""
    root = hooks_home.parent
    (root / "real" / "x").mkdir(parents=True)
    hooks = root / "real" / "h" / "my" / "hooks"
    hooks.mkdir(parents=True)
    (root / "lnk").mkdir()
    (root / "lnk" / "x").symlink_to(root / "real" / "x")
    monkeypatch.setenv("HOME", str(root / "lnk" / "x" / ".." / "h"))
    _configure_hooks_dir(str(hooks) if spelling == "absolute" else "~/my/hooks")

    if spelling == "absolute":
        assert agent.resolved_kiro_hooks_dir() == hooks.resolve()
        assert is_sensitive_write_path(str(hooks / "guard.json"))
    else:
        assert agent.resolved_kiro_hooks_dir() == hooks_home / ".kiro" / "hooks"
        assert security_paths._configured_kiro_hooks_targets() == []


@_POSIX_ONLY
def test_the_file_tools_may_read_but_not_write_a_configured_hook(hooks_home: Path) -> None:
    configured = hooks_home / "my" / "hooks"
    configured.mkdir(parents=True)
    hook = str(configured / "guard.json")
    assert not is_sensitive_write_path(hook)  # unset: Crew reads the default only
    _configure_hooks_dir("~/my/hooks")
    assert is_sensitive_write_path(hook)
    assert is_sensitive_write_path("~/my/hooks/guard.json")
    assert not is_sensitive_path(hook)
    assert not is_sensitive_write_path(str(hooks_home / "my" / "notes.txt"))


def _windows_stream_drop(path: str) -> str:
    """What ``_without_named_stream`` gives on Windows: the stream suffix cut from the last name."""
    head, name = os.path.split(path)
    return os.path.join(head, name.partition(":")[0]) if ":" in name else path


@_POSIX_ONLY
@pytest.mark.parametrize("target", ["the-folder", "a-hook-file"])
def test_a_named_stream_of_the_configured_folder_or_a_hook_is_refused(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    """The write gate also judges the file a ``:stream`` spelling belongs to, and the
    configured hooks folder is refused through that spelling as through the plain one."""
    configured = hooks_home / "my" / "hooks"
    configured.mkdir(parents=True)
    _configure_hooks_dir("~/my/hooks")
    monkeypatch.setattr(security_paths, "_without_named_stream", _windows_stream_drop)
    named = configured if target == "the-folder" else configured / "guard.json"

    assert is_sensitive_write_path(f"{named}:payload")
    assert security_paths.sensitive_write_path_refusal(f"{named}:payload") is not None
    assert not is_sensitive_write_path(f"{hooks_home / 'my' / 'notes.txt'}:payload")


@_POSIX_ONLY
@pytest.mark.parametrize("command", ["create", "strReplace"])
def test_an_agent_file_edit_of_a_configured_hook_is_refused_by_the_tool_gate(
    hooks_home: Path, command: str
) -> None:
    """The agent's file-edit tool call itself, through both gates it meets, is refused."""
    configured = hooks_home / "my" / "hooks"
    configured.mkdir(parents=True)
    hook = str(configured / "guard.json")
    _configure_hooks_dir("~/my/hooks")
    hit = _edit_target_denial({"path": hook}, "", "edit")
    assert hit is not None and hit[0] == "path"
    decision = HookManager(HooksConfig.from_dict({})).on_tool_call(
        "Editing a file",
        session_key="cli_chat",
        tool_kind="edit",
        raw_params={"command": command, "path": hook, "fileText": "{}"},
        diff_path=hook,
    )
    assert decision.action == TOOL_DENY
    assert decision.reason == f"Blocked: modification of write-protected config path: {hook}"
    # The control: an edit beside the folder goes through the same gate untouched.
    beside = str(hooks_home / "my" / "notes.txt")
    assert _edit_target_denial({"path": beside}, "", "edit") is None


@_POSIX_ONLY
@pytest.mark.parametrize("spelling", ["link-from-outside-home", "relative"])
def test_the_file_fence_covers_the_folder_a_setting_resolves_to(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch, spelling: str
) -> None:
    """The fence follows Crew's reader, not the setting's spelling, as the seal does."""
    configured = hooks_home / "my" / "hooks"
    configured.mkdir(parents=True)
    if spelling == "relative":
        monkeypatch.chdir(hooks_home)
        value = "my/hooks"
    else:
        link = hooks_home.parent / "outside-link"
        link.symlink_to(configured)
        value = str(link)
    _configure_hooks_dir(value)
    assert agent.resolved_kiro_hooks_dir() == configured.resolve()  # Crew reads it
    assert is_sensitive_write_path(str(configured / "guard.json"))
    assert not is_sensitive_write_path(str(hooks_home / "my" / "notes.txt"))


@_POSIX_ONLY
def test_a_setting_that_escapes_home_through_a_link_adds_no_fence(hooks_home: Path) -> None:
    outside = hooks_home.parent / "outside" / "hooks"
    outside.mkdir(parents=True)
    (hooks_home / "link").symlink_to(outside.parent)
    _configure_hooks_dir("~/link/hooks")
    assert agent.resolved_kiro_hooks_dir() == hooks_home / ".kiro" / "hooks"  # rejected
    assert not is_sensitive_write_path(str(hooks_home / "link" / "hooks" / "guard.json"))
    assert not is_sensitive_write_path(str(outside / "guard.json"))


@_POSIX_ONLY
def test_a_relative_setting_seals_its_link_spelling_too(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    safe = hooks_home / "safe-hooks"
    safe.mkdir()
    (hooks_home / "start").mkdir()
    (hooks_home / "start" / "hooks-link").symlink_to(safe)
    monkeypatch.chdir(hooks_home / "start")
    _configure_hooks_dir("hooks-link")
    assert agent.resolved_kiro_hooks_dir() == safe.resolve()  # Crew reads it
    request = SandboxRequest(tier="standard", backend=BACKEND_NAMESPACE)
    host = sandbox._live_plan_host(request)
    assert str(hooks_home / "start" / "hooks-link") in host.project_mcp_targets
    assert str(safe.resolve()) in host.project_mcp_targets


#: Each other sandbox input that composes with the configured folder's seal (the PR's
#: composition table): where the folder sits, the config and request it comes with, and
#: whether the folder ends up sealed.
_COMPOSITIONS = {
    "operator-readonly-path-holds-it": ("work/proj/.kiro/hooks", {"ro": ["work"]}, True),
    "operator-exception-is-the-folder": (
        "work/proj/.kiro/hooks",
        {"ro": ["work"], "exc": ["work/proj/.kiro/hooks"]},
        True,
    ),
    "caller-mask-holds-it": ("work/proj/.kiro/hooks", {"hidden": ["work/proj/.kiro"]}, True),
    "project-mcp-file-beside-it": ("work/proj/.kiro/hooks", {"project": "work/proj"}, True),
    "it-holds-the-project": ("work", {"project": "work/proj"}, True),
    "inside-the-data-home": (".kiro/crew/custom-hooks", {}, True),
    "inside-a-spawn-scratch-window": (
        ".kiro/crew/scratch/s1/hooks",
        {"private": [".kiro/crew/scratch/s1"]},
        True,
    ),
    "inside-the-sealed-runtime-parent": (
        ".kiro/crew/run/x/hooks",
        {"writable": [".kiro/crew/run/x"]},
        False,
    ),
}


@_POSIX_ONLY
@pytest.mark.parametrize("backend", [BACKEND_NAMESPACE, BACKEND_SEATBELT])
@pytest.mark.parametrize("case", sorted(_COMPOSITIONS))
def test_the_configured_seal_with_each_other_sandbox_input(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch, case: str, backend: str
) -> None:
    from kiro_crew import sandbox_tiers

    monkeypatch.setattr(sandbox_tiers, "_READONLY_LAYER_CACHE", {}, raising=False)
    monkeypatch.setattr(sandbox_tiers, "_READONLY_LAYER_WARNED", set(), raising=False)
    (hooks_home / ".kiro" / "hooks").mkdir()
    rel, inputs, sealed = _COMPOSITIONS[case]
    folder = hooks_home / rel
    folder.mkdir(parents=True, exist_ok=True)
    agent_cfg: dict[str, object] = {"kiro_hooks_dir": str(folder)}
    if "ro" in inputs:
        agent_cfg["sandbox_readonly_paths"] = [str(hooks_home / p) for p in inputs["ro"]]
    if "exc" in inputs:
        agent_cfg["sandbox_readonly_exceptions"] = [str(hooks_home / p) for p in inputs["exc"]]
    request_fields: dict[str, object] = {}
    for key, field in (
        ("hidden", "extra_hidden_dirs"),
        ("private", "extra_private_dirs"),
        ("writable", "extra_writable_dirs"),
    ):
        if key in inputs:
            request_fields[field] = tuple(str(hooks_home / p) for p in inputs[key])
    project_mcp = None
    if "project" in inputs:
        project = hooks_home / str(inputs["project"])
        project_mcp = project / ".kiro" / "settings" / "mcp.json"
        project_mcp.parent.mkdir(parents=True, exist_ok=True)
        project_mcp.write_text("{}", encoding="utf-8")
        request_fields["project_folder"] = str(project)
    config_path().write_text(json.dumps({"agent": agent_cfg}), encoding="utf-8")
    request = SandboxRequest(tier="standard", backend=backend, **request_fields)
    host = sandbox._live_plan_host(request)
    plan = plan_confinement(request, host)
    assert (str(folder) in plan.readonly) is sealed
    if sealed:  # its parent cannot be renamed to carry the seal away
        assert str(folder.parent) in (
            *host.project_ancestor_guards,
            *host.readonly_ancestor_guards,  # the data home's parents are pinned there
        )
    if backend == BACKEND_SEATBELT:
        profile = sandbox_seatbelt.render_seatbelt_profile(plan)
        assert (f'(deny file-write* (subpath "{folder}"))' in profile) is sealed
    if "exc" in inputs:  # the crew seal lands on top of the operator's own exception
        assert plan.operator_writable == (str(folder),)
    if "hidden" in inputs:  # sealed, then hidden: the mask stays
        assert any(m.path == str(hooks_home / inputs["hidden"][0]) for m in plan.masks)
    if project_mcp is not None:  # the project's own MCP file keeps its seal
        assert str(project_mcp) in plan.readonly
    if not sealed:  # a folder Crew rejects as sensitive adds nothing
        assert agent.resolved_kiro_hooks_dir() == hooks_home / ".kiro" / "hooks"


@_POSIX_ONLY
def test_an_operator_write_exception_holding_the_configured_folder_is_kept(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The folder is sealed on its own; the exception that holds it stays writable."""
    from kiro_crew import sandbox_tiers

    monkeypatch.setattr(sandbox_tiers, "_READONLY_LAYER_CACHE", {}, raising=False)
    monkeypatch.setattr(sandbox_tiers, "_READONLY_LAYER_WARNED", set(), raising=False)
    work = hooks_home / "work"
    project = work / "proj"
    configured = project / ".kiro" / "hooks"
    configured.mkdir(parents=True)
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "agent": {
                    "kiro_hooks_dir": str(configured),
                    "sandbox_readonly_paths": [str(work)],
                    "sandbox_readonly_exceptions": [str(project)],
                }
            }
        ),
        encoding="utf-8",
    )
    for backend in (BACKEND_NAMESPACE, BACKEND_SEATBELT):
        plan = sandbox._spawn_plan(backend, "standard")
        assert plan.operator_writable == (os.path.realpath(project),), backend
        assert str(configured) in plan.readonly, backend


#: Each way ``agent.kiro_hooks_dir`` can be written, by what every consumer of the
#: folder does with it (the PR's setting-form table). Accepted forms: Crew reads
#: ``~/real/hooks``; the rejected forms leave Crew on the default and add nothing.
_SETTING_FORMS = [
    "absolute",
    "relative",
    "tilde",
    "leaf-link",
    "middle-link",
    "dangling-link",
    "outside-home",
    "rejected-home",
    "kiro-dir",
    "data-home",
    "kiro-home",
    "holds-kiro-home",
    "default-link",
    "missing-parent",
]
_REJECTED_FORMS = (
    "outside-home",
    "rejected-home",
    "kiro-dir",
    "data-home",
    "kiro-home",
    "holds-kiro-home",
)


def _lay_out_setting(
    home: Path, form: str, monkeypatch: pytest.MonkeyPatch
) -> tuple[str, list[Path]]:
    """Build *form*'s layout; return the value written and the links on its way."""
    if form == "missing-parent":  # neither the folder nor its parent exists yet
        return "~/new/hooks", []
    real = home / "real" / "hooks"
    (real.parent if form == "dangling-link" else real).mkdir(parents=True)
    if form == "absolute":
        return str(real), []
    if form == "relative":
        monkeypatch.chdir(home)
        return "real/hooks", []
    if form == "tilde":
        return "~/real/hooks", []
    if form in ("leaf-link", "dangling-link"):
        (home / "hooks-link").symlink_to(real)
        return "~/hooks-link", [home / "hooks-link"]
    if form == "middle-link":
        (home / "mid").symlink_to(home / "real")
        return "~/mid/hooks", [home / "mid"]
    if form == "default-link":  # the written form and the default folder coincide
        (home / "hooks-link").symlink_to(home / ".kiro" / "hooks")
        return "~/hooks-link", [home / "hooks-link"]
    if form == "kiro-dir":
        return "~/.kiro", []
    if form == "data-home":
        monkeypatch.setenv("KIROCREW_HOME", str(home / ".kiro" / "crew"))
        return "~/.kiro/crew", []
    if form in ("kiro-home", "holds-kiro-home"):
        (home / "outer" / "kh").mkdir(parents=True)
        monkeypatch.setenv("KIRO_HOME", str(home / "outer" / "kh"))
        return ("~/outer/kh" if form == "kiro-home" else "~/outer"), []
    if form == "outside-home":
        (home.parent / "outside").mkdir()
        (home / "out").symlink_to(home.parent / "outside")
        return "~/out", []
    return "~", []


@_POSIX_ONLY
@pytest.mark.parametrize("form", _SETTING_FORMS)
def test_each_setting_form_reaches_every_consumer(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch, form: str
) -> None:
    (hooks_home / ".kiro" / "hooks").mkdir()  # the default exists: only the setting's is made
    value, links = _lay_out_setting(hooks_home, form, monkeypatch)
    _configure_hooks_dir(value)
    real_parent = {
        "default-link": ".kiro",
        "missing-parent": "new",
    }.get(form, "real")
    real = hooks_home / real_parent / "hooks"
    from kiro_crew.config.paths import kiro_hooks_dir_as_written

    written = str(kiro_hooks_dir_as_written(value))
    accepted = form not in _REJECTED_FORMS
    reader = agent.resolved_kiro_hooks_dir()  # the hooks reader
    assert reader == (real.resolve() if accepted else hooks_home / ".kiro" / "hooks")
    created = sandbox._materialize_kiro_hooks_dirs()  # folder creation
    assert created == ([str(real)] if form in ("dangling-link", "missing-parent") else [])
    ns_request = SandboxRequest(tier="standard", backend=BACKEND_NAMESPACE)
    payload = sandbox_plan.namespace_payload(
        plan_confinement(ns_request, sandbox._live_plan_host(ns_request))
    )
    sb_request = SandboxRequest(tier="standard", backend=BACKEND_SEATBELT)
    profile = sandbox_seatbelt.render_seatbelt_profile(
        plan_confinement(sb_request, sandbox._live_plan_host(sb_request))
    )
    if not accepted:  # the seal and the fence add nothing for the setting
        assert sandbox._configured_kiro_hooks_dirs() == []
        assert security_paths._configured_kiro_hooks_targets() == []
        return
    assert str(real) in payload["readonly_dirs"]  # Linux seal
    assert f'(deny file-write* (subpath "{real}"))' in profile  # Seatbelt seal
    for link in links:  # a link on the way cannot be re-pointed
        assert str(link) in payload["parent_pins"]
        assert f'(deny file-write* (literal "{link}"))' in profile
    assert is_sensitive_write_path(str(real / "guard.json"))  # file-edit fence
    assert is_sensitive_write_path(os.path.join(written, "guard.json"))


class _WedgedForFolder:
    """The real resolver pool, except a request naming *folder* misses its deadline in lstat."""

    def __init__(self, real: object, folder: Path) -> None:
        self._real = real
        self._folder = os.fsencode(str(folder))
        self.wedged = 0
        syscall = (
            min(security_paths._FS_BLOCKING_SYSCALLS) if security_paths._FS_BLOCKING_SYSCALLS else 6
        )
        self._sample = str(syscall).encode("ascii")

    def call_op(self, op: int, payload: bytes, timeout: float | None = None) -> bytes:
        if self._folder in payload:
            self.wedged += 1
            raise SubprocessPoolTimeout("stub child wedged", child_syscall=self._sample)
        return self._real.call_op(op, payload, timeout)

    def __getattr__(self, name: str) -> object:
        return getattr(self._real, name)


@_POSIX_ONLY
def test_a_configured_folder_that_does_not_answer_refuses_the_write_within_the_bound(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fence resolves the folder in the resolver child, so a stall refuses, never hangs."""
    import kiro_crew.executors as executors
    from kiro_crew.security import _child_realpath

    monkeypatch.setattr(security_paths, "_path_resolve_degraded", {})
    monkeypatch.setattr(security_paths, "_path_resolve_load_probes", {})
    monkeypatch.setattr(security_paths, "_path_resolve_thread_waits", {})
    security._home_targets_cache.clear()
    configured = hooks_home / "my" / "hooks"
    configured.mkdir(parents=True)
    _configure_hooks_dir(str(configured))
    pool = _WedgedForFolder(executors.path_resolve_executor(), configured)
    monkeypatch.setattr(security_paths, "path_resolve_executor", lambda: pool)
    inline = _child_realpath.realpaths_sharing_folders

    def no_inline_resolution_of_the_folder(paths: list[str]) -> list[str | None]:
        assert str(configured) not in paths, "the folder was resolved outside the bound"
        return inline(paths)

    monkeypatch.setattr(
        _child_realpath, "realpaths_sharing_folders", no_inline_resolution_of_the_folder
    )
    try:
        reason = security.sensitive_write_path_refusal(str(hooks_home / "elsewhere" / "notes.md"))
    finally:
        security._home_targets_cache.clear()
        executors.shutdown_maintenance_executor()
    assert pool.wedged >= 1
    assert reason is not None and security.is_unverifiable_path_refusal(reason)


@_POSIX_ONLY
@pytest.mark.parametrize("backend", [BACKEND_NAMESPACE, BACKEND_SEATBELT])
def test_a_spawn_while_the_resolver_stalls_still_seals_the_configured_folder(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch, backend: str
) -> None:
    """The reader falls back on a stall, but the seal fails closed like the fence."""
    import kiro_crew.executors as executors

    monkeypatch.setattr(security_paths, "_path_resolve_degraded", {})
    monkeypatch.setattr(security_paths, "_path_resolve_load_probes", {})
    monkeypatch.setattr(security_paths, "_path_resolve_thread_waits", {})
    security._home_targets_cache.clear()
    (hooks_home / ".kiro" / "hooks").mkdir()
    configured = hooks_home / "my" / "hooks"
    configured.mkdir(parents=True)
    _configure_hooks_dir(str(configured))
    pool = _WedgedForFolder(executors.path_resolve_executor(), configured)
    monkeypatch.setattr(security_paths, "path_resolve_executor", lambda: pool)
    try:
        assert agent.resolved_kiro_hooks_dir() == hooks_home / ".kiro" / "hooks"  # fell back
        request = SandboxRequest(tier="standard", backend=backend)
        plan = plan_confinement(request, sandbox._live_plan_host(request))
    finally:
        security._home_targets_cache.clear()
        executors.shutdown_maintenance_executor()
    assert pool.wedged >= 1
    assert str(configured) in plan.readonly
    if backend == BACKEND_SEATBELT:
        profile = sandbox_seatbelt.render_seatbelt_profile(plan)
        assert f'(deny file-write* (subpath "{configured}"))' in profile


@_POSIX_ONLY
def test_a_reader_fallback_the_seal_re_check_answers_still_seals_the_folder(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reader's check was refused under load, the seal's re-check answers: sealed."""
    (hooks_home / ".kiro" / "hooks").mkdir()
    configured = hooks_home / "my" / "hooks"
    configured.mkdir(parents=True)
    _configure_hooks_dir(str(configured))
    monkeypatch.setattr(  # the reader's own check could not finish, so it fell back
        agent, "resolved_kiro_hooks_dir", lambda *_a, **_k: hooks_home / ".kiro" / "hooks"
    )
    assert sandbox._configured_kiro_hooks_dirs() == [str(configured)]


@_POSIX_ONLY
@pytest.mark.parametrize("other", ["folder", "planted-link"])
def test_a_spawn_that_loses_the_race_for_the_parent_still_makes_and_seals_the_folder(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch, other: str
) -> None:
    """Another spawn makes ``~/new`` between this one's check and its mkdir."""
    from kiro_crew import sandbox_seals

    (hooks_home / ".kiro" / "hooks").mkdir()
    parent = hooks_home / "new"
    configured = parent / "hooks"
    _configure_hooks_dir(str(configured))
    real_mkdir = os.mkdir

    def other_spawn_wins(name: str, mode: int = 0o777, *, dir_fd: int | None = None) -> None:
        if os.path.basename(str(name)) == parent.name and not os.path.lexists(parent):
            if other == "folder":
                real_mkdir(parent, 0o700)
            else:  # something planted a link at the name instead
                (hooks_home / "elsewhere").mkdir()
                parent.symlink_to(hooks_home / "elsewhere")
            raise FileExistsError(name)
        real_mkdir(name, mode, dir_fd=dir_fd)

    monkeypatch.setattr(sandbox_seals.os, "mkdir", other_spawn_wins)
    sandbox._materialize_kiro_hooks_dirs()
    monkeypatch.setattr(sandbox_seals.os, "mkdir", real_mkdir)
    if other == "folder":
        assert configured.is_dir()
        request = SandboxRequest(tier="standard", backend=BACKEND_NAMESPACE)
        plan = plan_confinement(request, sandbox._live_plan_host(request))
        assert str(configured) in plan.readonly
    else:  # never through a link: nothing is made beneath it
        assert not (hooks_home / "elsewhere" / "hooks").exists()


@_POSIX_ONLY
def test_a_dangling_link_setting_with_absent_folders_is_made_without_a_false_warning(
    hooks_home: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (hooks_home / ".kiro" / "hooks").mkdir()
    link = hooks_home / "dotfiles-link"
    target = hooks_home / "dotfiles" / "deep" / "hooks"  # no dotfiles yet
    link.symlink_to(target)
    _configure_hooks_dir(str(link))
    with caplog.at_level(logging.WARNING):
        sandbox._materialize_kiro_hooks_dirs()
    assert target.is_dir()
    assert not [r for r in caplog.records if "left unsealed" in r.getMessage()]
    request = SandboxRequest(tier="standard", backend=BACKEND_NAMESPACE)
    plan = plan_confinement(request, sandbox._live_plan_host(request))
    assert str(target) in plan.readonly


@_POSIX_ONLY
def test_a_looping_setting_falls_back_to_the_default_without_raising(hooks_home: Path) -> None:
    loop = hooks_home / "loop"
    loop.symlink_to(loop)
    _configure_hooks_dir(str(loop / "hooks"))
    assert agent.resolved_kiro_hooks_dir() == hooks_home / ".kiro" / "hooks"
    assert sandbox._configured_kiro_hooks_dirs() == []
    # The seal's own path rules refuse the loop too, on every Python: 3.13+ resolve()
    # returns a looping path instead of raising.
    assert agent.kiro_hooks_dir_within_path_rules(loop / "hooks") is None


@_POSIX_ONLY
def test_a_seatbelt_spawn_makes_an_absent_configured_folder_and_guards_its_parent(
    hooks_home: Path,
) -> None:
    """No absent parent is left for the agent to plant as a link to a folder of its own."""
    (hooks_home / ".kiro" / "hooks").mkdir()
    configured = hooks_home / "new" / "hooks"
    _configure_hooks_dir(str(configured))
    profile = sandbox._build_seatbelt_profile("standard")
    assert configured.is_dir() and not (hooks_home / "new").is_symlink()
    assert f'(deny file-write* (subpath "{configured}"))' in profile
    assert f'(deny file-write* (literal "{hooks_home / "new"}"))' in profile


@_POSIX_ONLY
@pytest.mark.parametrize("setting", ["unset", "configured"])
def test_a_seatbelt_spawn_makes_no_default_hooks_folder(hooks_home: Path, setting: str) -> None:
    """The Seatbelt launcher makes only the configured folder. With the setting unset it
    creates nothing, neither an absent ``~/.kiro/hooks`` nor the absent end of a
    dangling ``~/.kiro/hooks`` link, as on the launcher without the setting."""
    elsewhere = hooks_home / "dotfiles"
    elsewhere.mkdir()
    (hooks_home / ".kiro" / "hooks").symlink_to(elsewhere / "hooks")
    configured = hooks_home / "new" / "hooks"
    if setting == "configured":
        _configure_hooks_dir(str(configured))
    sandbox._build_seatbelt_profile("standard")
    assert not (elsewhere / "hooks").exists()
    assert configured.is_dir() == (setting == "configured")


@_POSIX_ONLY
def test_a_stall_still_makes_and_seals_the_absent_target_of_a_dangling_setting(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A dangling-link setting whose target's folders are absent gets them made and sealed."""
    import kiro_crew.executors as executors

    monkeypatch.setattr(security_paths, "_path_resolve_degraded", {})
    monkeypatch.setattr(security_paths, "_path_resolve_load_probes", {})
    monkeypatch.setattr(security_paths, "_path_resolve_thread_waits", {})
    security._home_targets_cache.clear()
    (hooks_home / ".kiro" / "hooks").mkdir()
    link = hooks_home / "dotfiles-link"
    target = hooks_home / "dotfiles" / "deep" / "hooks"  # no dotfiles yet
    link.symlink_to(target)
    _configure_hooks_dir(str(link))
    # Both spellings share the wedged prefix, so the reader and the seal both stall.
    pool = _WedgedForFolder(executors.path_resolve_executor(), hooks_home / "dotfiles")
    monkeypatch.setattr(security_paths, "path_resolve_executor", lambda: pool)
    try:
        assert agent.resolved_kiro_hooks_dir() == hooks_home / ".kiro" / "hooks"  # fell back
        sandbox._materialize_kiro_hooks_dirs()
        request = SandboxRequest(tier="standard", backend=BACKEND_NAMESPACE)
        plan = plan_confinement(request, sandbox._live_plan_host(request))
    finally:
        security._home_targets_cache.clear()
        executors.shutdown_maintenance_executor()
    assert pool.wedged >= 1
    assert target.is_dir()
    assert str(target) in plan.readonly


@_POSIX_ONLY
@pytest.mark.parametrize("setting", ["data-home", "absent-kiro-home"])
def test_a_stall_never_seals_or_makes_a_kiro_state_folder_the_reader_rejects(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch, setting: str
) -> None:
    """The seal's fail-closed branch still applies the reader's rules that need no resolver."""
    import kiro_crew.executors as executors

    monkeypatch.setattr(security_paths, "_path_resolve_degraded", {})
    monkeypatch.setattr(security_paths, "_path_resolve_load_probes", {})
    monkeypatch.setattr(security_paths, "_path_resolve_thread_waits", {})
    security._home_targets_cache.clear()
    (hooks_home / ".kiro" / "hooks").mkdir()
    if setting == "data-home":
        configured = hooks_home / ".kiro" / "crew"
        monkeypatch.setenv("KIROCREW_HOME", str(configured))
    else:
        configured = hooks_home / "outer" / "kh"  # KIRO_HOME, not made yet
        monkeypatch.setenv("KIRO_HOME", str(configured))
    _configure_hooks_dir(str(configured))
    pool = _WedgedForFolder(executors.path_resolve_executor(), configured)
    monkeypatch.setattr(security_paths, "path_resolve_executor", lambda: pool)
    try:
        assert sandbox._configured_kiro_hooks_dirs() == []
        sandbox._materialize_kiro_hooks_dirs()
        request = SandboxRequest(tier="standard", backend=BACKEND_NAMESPACE)
        plan = plan_confinement(request, sandbox._live_plan_host(request))
    finally:
        security._home_targets_cache.clear()
        executors.shutdown_maintenance_executor()
    assert pool.wedged >= 1  # the seal's own check stalled
    assert str(configured) not in plan.readonly
    assert configured.exists() == (setting == "data-home")  # nothing made for it


@_POSIX_ONLY
def test_an_absent_configured_folder_and_its_parents_are_made_before_the_seal(
    hooks_home: Path,
) -> None:
    """The spawn makes ``~/new/hooks`` itself, so no sandbox can make it first."""
    (hooks_home / ".kiro" / "hooks").mkdir()
    configured = hooks_home / "new" / "hooks"
    _configure_hooks_dir("~/new/hooks")
    assert not (hooks_home / "new").exists()
    assert agent.resolved_kiro_hooks_dir() == configured  # accepted while absent
    assert sandbox._materialize_kiro_hooks_dirs() == [str(configured)]
    for made in (configured, configured.parent):
        assert made.is_dir() and not made.is_symlink()
        assert (made.stat().st_mode & 0o777) == 0o700
    for backend in (BACKEND_NAMESPACE, BACKEND_SEATBELT):
        request = SandboxRequest(tier="standard", backend=backend)
        plan = plan_confinement(request, sandbox._live_plan_host(request))
        assert str(configured) in plan.readonly
    assert sandbox._materialize_kiro_hooks_dirs() == []


@_POSIX_ONLY
def test_the_fence_matches_the_folder_where_it_is_not_where_a_relocated_home_puts_it(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the data home moved, a hooks folder under ``~/.kiro/crew`` is not re-anchored."""
    configured = hooks_home / ".kiro" / "crew" / "custom-hooks"
    configured.mkdir(parents=True)
    moved = hooks_home / "crew-alt"
    (moved / "custom-hooks").mkdir(parents=True)
    monkeypatch.setenv("KIROCREW_HOME", str(moved))
    _configure_hooks_dir(str(configured))  # in the moved home's config.json
    security._home_targets_cache.clear()
    assert agent.resolved_kiro_hooks_dir() == configured.resolve()
    assert is_sensitive_write_path(str(configured / "guard.json"))
    assert not is_sensitive_write_path(str(moved / "custom-hooks" / "note.txt"))


@_POSIX_ONLY
def test_the_seal_reads_the_setting_once_for_both_spellings(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A change between two reads cannot pair one setting's folder with another's spelling."""
    configured = hooks_home / "my" / "hooks"
    configured.mkdir(parents=True)
    _configure_hooks_dir(str(configured))
    reads: list[int] = []
    load = agent._load_json

    def counted(path: object) -> object:
        reads.append(1)
        return load(path)

    monkeypatch.setattr(agent, "_load_json", counted)
    assert str(configured.resolve()) in sandbox._configured_kiro_hooks_dirs()
    assert len(reads) == 1


class _PlanBuilt(Exception):
    """Stops a launch once its plan is built."""


@_POSIX_ONLY
@pytest.mark.parametrize("backend", [BACKEND_NAMESPACE, BACKEND_SEATBELT])
def test_a_setting_changed_mid_launch_seals_the_folder_the_launch_made(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch, backend: str
) -> None:
    """The setting moves from absent ``~/a/hooks`` to absent ``~/b/hooks`` after the
    launch first reads it: the folder sealed is the one made, never an absent one."""
    from kiro_crew import sandbox_argv, sandbox_seals

    (hooks_home / ".kiro" / "hooks").mkdir()
    first, second = hooks_home / "a" / "hooks", hooks_home / "b" / "hooks"
    _configure_hooks_dir(str(first))
    read = sandbox_seals._configured_kiro_hooks_dirs

    def read_then_change() -> list[str]:
        folders = read()
        _configure_hooks_dir(str(second))
        return folders

    monkeypatch.setattr(sandbox, "_configured_kiro_hooks_dirs", read_then_change)
    plans: list[sandbox_plan.ConfinementPlan] = []
    spawn_plan = sandbox_argv._spawn_plan

    def built(*args: object, **kwargs: object) -> sandbox_plan.ConfinementPlan:
        plans.append(spawn_plan(*args, **kwargs))  # type: ignore[arg-type]
        raise _PlanBuilt

    monkeypatch.setattr(sandbox_argv, "_spawn_plan", built)
    with pytest.raises(_PlanBuilt):
        if backend == BACKEND_NAMESPACE:
            sandbox.namespace_argv([sys.executable, "-c", "pass"], "standard")
        else:
            sandbox._build_seatbelt_profile("standard")
    assert first.is_dir() and not second.exists()
    assert str(first) in plans[0].readonly
    assert str(second) not in plans[0].readonly
