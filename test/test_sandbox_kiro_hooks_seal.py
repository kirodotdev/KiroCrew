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
@pytest.mark.parametrize(
    ("form", "reason"),
    [
        ("dotdot", "it has a '..' part"),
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

    monkeypatch.setattr(kiro_hooks, "_WARNED_REJECTED_KIRO_HOOKS_DIRS", set())
    (hooks_home / "real" / "x").mkdir(parents=True)
    value = {
        "dotdot": "~/real/x/../hooks",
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
    "dotdot-after-link",
    "dotdot",
    "missing-parent",
]
_REJECTED_FORMS = (
    "outside-home",
    "rejected-home",
    "kiro-dir",
    "data-home",
    "kiro-home",
    "holds-kiro-home",
    "dotdot-after-link",
    "dotdot",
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
    if form == "dotdot-after-link":  # the reader follows ``~/link`` before ``..``
        (home / "real" / "child").mkdir()
        (home / "link").symlink_to(home / "real" / "child")
        return "~/link/../hooks", []
    if form == "dotdot":
        return "~/real/x/../hooks", []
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
    real = (
        hooks_home / {"default-link": ".kiro", "missing-parent": "new"}.get(form, "real") / "hooks"
    )
    written = os.path.abspath(os.path.expanduser(value))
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

    def other_spawn_wins(name: str, mode: int = 0o777) -> None:
        if str(name) == str(parent) and not os.path.lexists(parent):
            if other == "folder":
                real_mkdir(parent, 0o700)
            else:  # something planted a link at the name instead
                (hooks_home / "elsewhere").mkdir()
                parent.symlink_to(hooks_home / "elsewhere")
            raise FileExistsError(name)
        real_mkdir(name, mode)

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
