"""A session whose agent has no definition says why, instead of quoting a failed open.

Disabling an app removes the agent specs it registered, but a Crew Member bound to
one of them stays configured so that re-enabling the app restores it untouched.
Starting that member's session on KAS reaches the projection with no spec to read.
These pin the handled refusal: a typed, non-transient error whose message names the
app and the fix rather than the projection's ``[Errno 2]`` file open, and the chat
row kind that withholds Resume for it.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kiro_crew import agent as agent_mod
from kiro_crew import members as members_mod
from kiro_crew.acp import kas_agents as kas_agents_mod
from kiro_crew.acp.harness import harness_for
from kiro_crew.acp.harness import kas as kas_mod
from kiro_crew.acp.session_handle import AcpAgentUnavailable, AcpRuntimeError
from kiro_crew.acp.types import ACP_BACKEND_KAS
from kiro_crew.apps import manager as manager_mod
from kiro_crew.apps.manager import InstalledApp, _write_installed
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.config import paths as paths_mod
from kiro_crew.mcp_gateway import session_servers as session_servers_mod
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.links import make_dir_link

APP = "demo-app"
LABEL = "Demo App"


@pytest.fixture
def agents_dir(tmp_path, monkeypatch):
    """An isolated data home and an agents directory holding no spec at all."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    agents = tmp_path / "agents"
    agents.mkdir()
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: agents)
    monkeypatch.setattr(agent_mod, "require_fork_governance", lambda agent, work_dir: None)
    monkeypatch.setattr(agent_mod, "ensure_agent_materialized", lambda agent: None)
    monkeypatch.setattr(
        session_servers_mod, "injection_server_names", lambda overlay, agent, **_: frozenset()
    )
    return agents


def _install_app(*, enabled: bool, declared: str = "worker") -> None:
    """An installed app whose manifest declares one agent, as the app tree holds it."""
    root = manager_mod.app_dir(APP)
    (root / "agents").mkdir(parents=True)
    (root / manager_mod.APP_MANIFEST_FILENAME).write_text(
        json.dumps(
            {
                "name": APP,
                "version": "1.0.0",
                "displayName": LABEL,
                "agents": ["agents/worker.json"],
            }
        ),
        encoding="utf-8",
    )
    (root / "agents" / "worker.json").write_text(
        json.dumps({"name": declared, "prompt": "p", "tools": []}), encoding="utf-8"
    )
    _write_installed(APP, InstalledApp(name=APP, version="1.0.0", enabled=enabled))


async def _start(agent: str, tmp_path: Path, session_key: str = "") -> None:
    await harness_for(ACP_BACKEND_KAS).session_extras(
        agent, work_dir=str(tmp_path / "work"), session_key=session_key
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("bound_to", ["worker", f"{APP}--worker"])
async def test_disabled_app_agent_refuses_with_the_app_and_the_fix(agents_dir, tmp_path, bound_to):
    """The declared name and the namespaced file stem both resolve to the app."""
    _install_app(enabled=False)

    with pytest.raises(AcpAgentUnavailable) as caught:
        await _start(bound_to, tmp_path)

    message = str(caught.value)
    assert f"comes from the {LABEL} app, which is disabled" in message
    assert f"Enable {LABEL} in Apps \u203a Library" in message
    assert "Errno" not in message and str(agents_dir) not in message
    assert caught.value.agent == bound_to
    # A subclass of the runtime error every session-start caller already handles,
    # and a verdict the retry layer reads structurally: no retry ladder for it.
    assert isinstance(caught.value, AcpRuntimeError)
    assert caught.value.transient is False


@pytest.mark.asyncio
async def test_member_session_names_the_crew_member(agents_dir, tmp_path, monkeypatch):
    _install_app(enabled=False)
    monkeypatch.setattr(
        members_mod,
        "member_identity_for_session",
        lambda key: {"slug": "scout", "name": "scout"} if key == "member-scout" else None,
    )

    with pytest.raises(AcpAgentUnavailable) as caught:
        await _start("worker", tmp_path, session_key="member-scout")

    assert str(caught.value) == (
        f'Bot "scout" comes from the {LABEL} app, which is disabled. '
        f"Enable {LABEL} in Apps \u203a Library to use this Bot."
    )


@pytest.mark.asyncio
async def test_enabled_app_with_a_missing_spec_says_to_register_it_again(agents_dir, tmp_path):
    _install_app(enabled=True)

    with pytest.raises(AcpAgentUnavailable) as caught:
        await _start("worker", tmp_path)

    message = str(caught.value)
    assert f"comes from the {LABEL} app, but its agent definition" in message
    assert "Disable and re-enable" in message


@pytest.mark.asyncio
async def test_agent_no_app_declares_gets_the_generic_reason(agents_dir, tmp_path):
    _install_app(enabled=False, declared="someone-else")

    with pytest.raises(AcpAgentUnavailable) as caught:
        await _start("worker", tmp_path)

    assert str(caught.value) == 'The agent "worker" can\'t start: its agent definition is missing.'


def _run_from_worktree_on_shared_home(agents_dir, tmp_path, monkeypatch) -> None:
    """This checkout is a linked worktree and *agents_dir* is the shared home."""
    wt = tmp_path / "wt"
    (wt / "src" / "kiro_crew").mkdir(parents=True)
    (wt / ".git").write_text("gitdir: /somewhere/KiroCrew/.git/worktrees/wt\n", encoding="utf-8")
    monkeypatch.setattr(agent_mod, "__file__", str(wt / "src" / "kiro_crew" / "agent.py"))
    monkeypatch.delenv("KIRO_HOME", raising=False)
    monkeypatch.delenv("KIROCREW_POD", raising=False)
    # The guard compares against the default data home; keep it off the real one.
    monkeypatch.setattr(paths_mod, "_resolve_default_home", lambda: tmp_path / "default")
    # The agents dir is what the ambient environment resolves: the shared home.
    monkeypatch.setattr(agent_mod, "KIRO_AGENTS_DIR", agents_dir)
    monkeypatch.setattr(agent_mod, "ambient_agents_dir", lambda: agents_dir)
    assert agent_mod._decline_shared_agent_home(audit=False) is not None


@pytest.mark.asyncio
async def test_a_worktree_gateway_with_specs_on_the_shared_home_keeps_the_plain_reason(
    agents_dir, tmp_path, monkeypatch
):
    """A home that already holds kirocrew.json was written by an install, so one
    agent missing from it is not the worktree guard's doing: no hint."""
    _run_from_worktree_on_shared_home(agents_dir, tmp_path, monkeypatch)
    (agents_dir / agent_mod.AGENT_FILENAME).write_text("{}", encoding="utf-8")

    with pytest.raises(AcpAgentUnavailable) as caught:
        await _start("worker", tmp_path)

    assert str(caught.value) == 'The agent "worker" can\'t start: its agent definition is missing.'


@pytest.mark.asyncio
async def test_a_worktree_gateway_refused_the_shared_home_says_so(
    agents_dir, tmp_path, monkeypatch
):
    """A linked-worktree gateway on an empty shared home never writes a
    spec, so the refusal names the guard and the way out, not a missing file."""
    _run_from_worktree_on_shared_home(agents_dir, tmp_path, monkeypatch)

    with pytest.raises(AcpAgentUnavailable) as caught:
        await _start("worker", tmp_path)

    message = str(caught.value)
    assert message.startswith('The agent "worker" can\'t start: its agent definition is missing.')
    assert "runs from a linked git worktree" in message
    assert str(agents_dir) in message
    assert "Run it from a main clone or a regular install" in message


@pytest.mark.asyncio
async def test_a_missing_default_agent_names_the_setting_as_the_fix(agents_dir, tmp_path):
    """Every session that names no agent starts from ``agent.default_agent``, so a
    default nothing defines refuses all of them until the setting changes."""
    from kiro_crew.config import config_path

    config_path().write_text(json.dumps({"agent": {"default_agent": "worker"}}), encoding="utf-8")

    with pytest.raises(AcpAgentUnavailable) as caught:
        await _start("worker", tmp_path)

    assert str(caught.value) == (
        'The agent "worker" can\'t start: its agent definition is missing. It is '
        "agent.default_agent, which setup does not write. Run `kirocrew config set "
        "agent.default_agent kirocrew`, or pick another default in the chat agent "
        "picker, then start a new session."
    )


@pytest.mark.asyncio
async def test_a_spec_on_disk_is_still_projected(agents_dir, tmp_path):
    """Only a missing definition takes the new refusal; a present spec runs as before."""
    _install_app(enabled=True)
    (agents_dir / f"{APP}--worker.json").write_text(
        json.dumps({"name": "worker", "prompt": "p", "tools": []}), encoding="utf-8"
    )

    extras = await harness_for(ACP_BACKEND_KAS).session_extras(
        "worker", work_dir=str(tmp_path / "work")
    )

    assert extras.custom_agents


@pytest.mark.asyncio
async def test_an_unreadable_spec_keeps_the_translation_refusal(agents_dir, tmp_path, monkeypatch):
    """A spec that exists but cannot be read is not an absent one."""
    _install_app(enabled=False)
    monkeypatch.setattr(kas_agents_mod, "agent_spec_absent", lambda d, a: False)

    def _unreadable(d, a, **_kw):
        raise kas_agents_mod.KasAgentTranslationError("agent spec x is not an object")

    monkeypatch.setattr(kas_agents_mod, "load_agent_spec", _unreadable)

    with pytest.raises(AcpRuntimeError, match="cannot project agent") as caught:
        await _start("worker", tmp_path)

    assert not isinstance(caught.value, AcpAgentUnavailable)


def test_resolve_projected_spec_types_the_absent_spec(agents_dir, tmp_path):
    with pytest.raises(kas_agents_mod.KasAgentSpecAbsent) as caught:
        kas_mod.resolve_projected_spec(agents_dir, "worker", str(tmp_path / "work"))

    # Still the translation refusal for every caller that only knows that type.
    assert isinstance(caught.value, kas_agents_mod.KasAgentTranslationError)
    assert caught.value.agent_id == "worker"


def test_owning_app_lookup_reads_disabled_apps(agents_dir):
    _install_app(enabled=False)

    owner = manager_mod.owning_app_for_agent("worker")

    assert owner == manager_mod.AgentOwner(app=APP, label=LABEL, enabled=False)
    assert manager_mod.owning_app_for_agent(f"{APP}--worker") == owner
    assert manager_mod.owning_app_for_agent("unrelated") is None


def test_owning_app_lookup_ignores_an_agent_path_outside_the_app(agents_dir, tmp_path):
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps({"name": "worker"}), encoding="utf-8")
    root = manager_mod.app_dir(APP)
    root.mkdir(parents=True)
    (root / manager_mod.APP_MANIFEST_FILENAME).write_text(
        json.dumps({"name": APP, "version": "1.0.0", "agents": ["../../../outside.json"]}),
        encoding="utf-8",
    )
    _write_installed(APP, InstalledApp(name=APP, version="1.0.0", enabled=False))

    assert manager_mod.owning_app_for_agent("worker") is None


def test_owning_app_lookup_reads_a_builtin_from_its_package_root(agents_dir, tmp_path, monkeypatch):
    """A builtin's agents ship in the package, not in its installed data-home tree."""
    package = tmp_path / "package" / "demo_app"
    (package / "agents").mkdir(parents=True)
    (package / manager_mod.APP_MANIFEST_FILENAME).write_text(
        json.dumps(
            {"name": APP, "version": "1.0.0", "displayName": LABEL, "agents": ["agents/w.json"]}
        ),
        encoding="utf-8",
    )
    (package / "agents" / "w.json").write_text(json.dumps({"name": "worker"}), encoding="utf-8")
    _write_installed(APP, InstalledApp(name=APP, version="1.0.0", enabled=False))
    monkeypatch.setattr(
        manager_mod, "shipped_builtin_app_root", lambda name: package if name == APP else None
    )

    assert manager_mod.owning_app_for_agent("worker") == manager_mod.AgentOwner(
        app=APP, label=LABEL, enabled=False
    )


def test_owning_app_lookup_reads_nothing_the_screen_refuses(agents_dir, monkeypatch):
    """No metadata file is read unscreened: a refused ``installed.json`` skips the app."""
    from kiro_crew import agent_discovery

    _install_app(enabled=False)
    real_screen = manager_mod._screened_spec_path
    monkeypatch.setattr(
        manager_mod,
        "_screened_spec_path",
        lambda p: None if p.name == manager_mod.INSTALLED_META_FILENAME else real_screen(p),
    )

    assert manager_mod.owning_app_for_agent("worker") is None

    monkeypatch.setattr(manager_mod, "_screened_spec_path", real_screen)
    read = []
    real_reader = agent_discovery._read_agent_spec

    def _recording(path, *, operation, source):
        read.append((Path(path).name, operation))
        return real_reader(path, operation=operation, source=source)

    monkeypatch.setattr(agent_discovery, "_read_agent_spec", _recording)

    assert manager_mod.owning_app_for_agent("worker") is not None
    assert {name for name, op in read if op == "app_agent_owner"} == {
        manager_mod.INSTALLED_META_FILENAME,
        manager_mod.APP_MANIFEST_FILENAME,
        "worker.json",
    }


def test_owning_app_lookup_screens_an_entry_before_probing_it(agents_dir, monkeypatch):
    """An app entry is screened before anything follows it; a linked entry is never probed."""
    _install_app(enabled=False)
    (manager_mod.apps_dir() / "stray-file").write_text("x", encoding="utf-8")
    entries = {p.name for p in manager_mod.apps_dir().iterdir()}
    events: list[tuple[str, str]] = []
    real_screen = manager_mod._screened_spec_path
    real_is_dir = Path.is_dir

    def _screen(p):
        if p.parent.parent == manager_mod.apps_dir():
            events.append(("screen", p.parent.name))
        return real_screen(p)

    def _is_dir(self):
        if self.parent == manager_mod.apps_dir() and self.name in entries:
            events.append(("is_dir", self.name))
        return real_is_dir(self)

    monkeypatch.setattr(manager_mod, "_screened_spec_path", _screen)
    monkeypatch.setattr(Path, "is_dir", _is_dir)

    assert manager_mod.owning_app_for_agent("worker") is not None
    assert ("is_dir", APP) not in events and ("is_dir", "stray-file") not in events
    assert ("screen", APP) in events


def test_chat_row_withholds_resume_for_an_unavailable_agent():
    from kiro_crew.dashboard.chat_runner import APP_AGENT_REFUSED_KIND, _terminal_error_meta

    exc = AcpAgentUnavailable("the reason", agent="worker")

    assert _terminal_error_meta(exc) == {"kind": APP_AGENT_REFUSED_KIND}
    assert _terminal_error_meta(AcpRuntimeError("other")) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("builtin", ["kiro_default", "kiro_planner", "kiro_guide"])
async def test_a_kiro_cli_builtin_agent_is_refused_naming_crews_default_agent(
    agents_dir, tmp_path, builtin
):
    """KAS has no safe match for kiro-cli's built-ins, so the start is refused, never mapped."""
    with pytest.raises(AcpAgentUnavailable) as caught:
        await _start(builtin, tmp_path)

    message = str(caught.value)
    assert f'"{builtin}" is built into kiro-cli and has no safe match on KAS' in message
    assert 'Pick Kiro Crew\'s default agent "kirocrew" instead' in message
    assert f"`kiro-cli --agent {builtin}` in this chat's Terminal tab" in message
    assert "Agent Harness" not in message
    assert caught.value.agent == builtin
    assert caught.value.transient is False


@pytest.mark.asyncio
async def test_an_app_agent_named_like_a_kiro_cli_builtin_keeps_the_app_refusal(
    agents_dir, tmp_path
):
    _install_app(enabled=False, declared="kiro_default")

    with pytest.raises(AcpAgentUnavailable) as caught:
        await _start("kiro_default", tmp_path)

    assert f"comes from the {LABEL} app, which is disabled" in str(caught.value)


@pytest.mark.asyncio
async def test_a_default_agent_set_to_a_kiro_cli_builtin_names_the_managed_default(
    agents_dir, tmp_path, monkeypatch
):
    """The pick offered is never another agent this refusal turns away."""
    from kiro_crew.config import loader

    # Through the facade, which patches every holder of the name together.
    monkeypatch.setattr(loader, "default_template", lambda config: "kiro_planner")

    with pytest.raises(AcpAgentUnavailable) as caught:
        await _start("kiro_default", tmp_path)

    assert 'Pick Kiro Crew\'s default agent "kirocrew" instead' in str(caught.value)


@pytest.fixture
def _memo_kept_off_windows(monkeypatch):
    """The owner-lookup memo is the fabric's and is kept off Windows only (on Windows
    ``st_ctime_ns`` is creation time, ``declared_agents_fabric.remembered_declared_agents``),
    so the cases that pin it run as off Windows on every runner."""
    from kiro_crew import platform_compat

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)


@pytest.mark.usefixtures("runtime_fabric_on", "_memo_kept_off_windows")
def test_owning_app_lookup_rereads_an_app_only_when_its_files_change(agents_dir, monkeypatch):
    """Each chat start asks who owns its agent. An app whose manifest and agent files
    are unchanged since its last read is not read again; an edited agent file is."""
    import time as time_mod

    from kiro_crew.apps import declared_agents_fabric, manager_lookup

    _install_app(enabled=True)
    # The files were just written; read them as an older clock would see them.
    clock = ManualClock(
        start=(time_mod.time_ns() + 10 * declared_agents_fabric._RACY_WINDOW_NS) / 1e9
    )
    clock.install(monkeypatch, declared_agents_fabric)
    reads: list[str] = []
    real = manager_lookup._owner_json

    def counting(path, **kwargs):
        reads.append(Path(path).name)
        return real(path, **kwargs)

    monkeypatch.setattr(manager_lookup, "_owner_json", counting)
    assert manager_mod.owning_app_for_agent("worker").app == APP
    assert reads
    reads.clear()
    assert manager_mod.owning_app_for_agent("worker").app == APP
    assert manager_mod.owning_app_for_agent("unrelated") is None
    assert reads == []
    spec = manager_mod.app_dir(APP) / "agents" / "worker.json"
    spec.write_text(json.dumps({"name": "renamed", "prompt": "p", "tools": []}), encoding="utf-8")
    clock.advance(10 * declared_agents_fabric._RACY_WINDOW_NS / 1e9)
    assert manager_mod.owning_app_for_agent("worker") is None
    assert manager_mod.owning_app_for_agent("renamed").app == APP


def test_off_owning_app_lookup_reads_an_unchanged_app_on_every_lookup(agents_dir, monkeypatch):
    """With the Runtime Fabric off, as on main, every lookup reads the app's files again,
    however old they are."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    import time as time_mod

    from kiro_crew.apps import declared_agents_fabric, manager_lookup

    _install_app(enabled=True)
    clock = ManualClock(
        start=(time_mod.time_ns() + 10 * declared_agents_fabric._RACY_WINDOW_NS) / 1e9
    )
    clock.install(monkeypatch, declared_agents_fabric)
    reads: list[str] = []
    real = manager_lookup._owner_json

    def counting(path, **kwargs):
        reads.append(Path(path).name)
        return real(path, **kwargs)

    monkeypatch.setattr(manager_lookup, "_owner_json", counting)
    assert manager_mod.owning_app_for_agent("worker").app == APP
    first = list(reads)
    assert first
    reads.clear()
    assert manager_mod.owning_app_for_agent("worker").app == APP
    assert reads == first
    assert str(manager_mod.app_dir(APP)) not in declared_agents_fabric._DECLARED_MEMO


@pytest.mark.usefixtures("runtime_fabric_on", "_memo_kept_off_windows")
def test_owning_app_lookup_rereads_an_app_whose_agents_folder_moved_out_behind_a_link(
    agents_dir, monkeypatch, tmp_path
):
    """The agents folder moved out of the app, with a link in its place: each file keeps
    its inode and times, but its path leaves the app root, which the screen refuses."""
    import time as time_mod

    from kiro_crew.apps import declared_agents_fabric

    _install_app(enabled=True)
    clock = ManualClock(
        start=(time_mod.time_ns() + 10 * declared_agents_fabric._RACY_WINDOW_NS) / 1e9
    )
    clock.install(monkeypatch, declared_agents_fabric)
    assert manager_mod.owning_app_for_agent("worker").app == APP
    assert str(manager_mod.app_dir(APP)) in declared_agents_fabric._DECLARED_MEMO
    folder = manager_mod.app_dir(APP) / "agents"
    outside = tmp_path / "outside-the-app"
    replace_with_retry(folder, outside)
    make_dir_link(folder, outside)
    assert manager_mod.owning_app_for_agent("worker") is None


@pytest.mark.usefixtures("runtime_fabric_on", "_memo_kept_off_windows")
def test_an_oversized_declared_answer_is_not_remembered(agents_dir, monkeypatch):
    """An app's files may hold megabytes of name; the memo keeps no such answer."""
    import time as time_mod

    from kiro_crew.apps import declared_agents_fabric

    _install_app(enabled=True)
    clock = ManualClock(
        start=(time_mod.time_ns() + 10 * declared_agents_fabric._RACY_WINDOW_NS) / 1e9
    )
    clock.install(monkeypatch, declared_agents_fabric)
    spec = manager_mod.app_dir(APP) / "agents" / "worker.json"
    long = "w" * (declared_agents_fabric._DECLARED_ROW_MAX + 1)
    spec.write_text(json.dumps({"name": long, "prompt": "p", "tools": []}), encoding="utf-8")
    assert manager_mod.owning_app_for_agent(long).app == APP
    assert declared_agents_fabric._DECLARED_MEMO == {}


@pytest.mark.usefixtures("runtime_fabric_on", "_memo_kept_off_windows")
def test_an_app_that_lists_one_agent_many_times_is_stamped_once(agents_dir, monkeypatch):
    """The row holds one stamp per file read, and its stamps count toward its bound."""
    import time as time_mod

    from kiro_crew.apps import declared_agents_fabric

    _install_app(enabled=True)
    manifest = manager_mod.app_dir(APP) / manager_mod.APP_MANIFEST_FILENAME
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    raw["agents"] = raw["agents"] * 50
    manifest.write_text(json.dumps(raw), encoding="utf-8")
    clock = ManualClock(
        start=(time_mod.time_ns() + 10 * declared_agents_fabric._RACY_WINDOW_NS) / 1e9
    )
    clock.install(monkeypatch, declared_agents_fabric)
    assert manager_mod.owning_app_for_agent("worker").app == APP
    ((stamps, _answer),) = declared_agents_fabric._DECLARED_MEMO.values()
    assert len(stamps) == 3  # installed.json, app.json and the one agent file
    declared_agents_fabric._DECLARED_MEMO.clear()
    monkeypatch.setattr(declared_agents_fabric, "_DECLARED_ROW_MAX", 300)
    assert manager_mod.owning_app_for_agent("worker").app == APP
    assert declared_agents_fabric._DECLARED_MEMO == {}


@pytest.mark.usefixtures("runtime_fabric_on", "_memo_kept_off_windows")
def test_an_agents_folder_swapped_in_during_the_read_is_not_remembered_as_the_old_one(
    agents_dir, monkeypatch, tmp_path
):
    """A prepared folder renamed over the app's between the read and the stamps keeps its
    files' old times: the row must not hold the old answer under the new files."""
    import time as time_mod

    from kiro_crew.apps import declared_agents_fabric

    _install_app(enabled=True)
    folder = manager_mod.app_dir(APP) / "agents"
    prepared = tmp_path / "prepared"
    prepared.mkdir()
    (prepared / "worker.json").write_text(
        json.dumps({"name": "renamed", "prompt": "p", "tools": []}), encoding="utf-8"
    )
    clock = ManualClock(
        start=(time_mod.time_ns() + 10 * declared_agents_fabric._RACY_WINDOW_NS) / 1e9
    )
    clock.install(monkeypatch, declared_agents_fabric)
    real = declared_agents_fabric._stamps
    swaps = [True]

    def stamps_after_a_swap(paths):
        if swaps:
            swaps.clear()
            replace_with_retry(folder, tmp_path / "old")
            replace_with_retry(prepared, folder)
        return real(paths)

    monkeypatch.setattr(declared_agents_fabric, "_stamps", stamps_after_a_swap)
    manager_mod.owning_app_for_agent("worker")
    assert not swaps
    assert manager_mod.owning_app_for_agent("renamed").app == APP
    assert manager_mod.owning_app_for_agent("worker") is None


@pytest.mark.usefixtures("runtime_fabric_on", "_memo_kept_off_windows")
def test_an_answer_read_from_no_file_is_never_remembered(tmp_path, monkeypatch):
    """The memo keeps an answer only while every file it was read from stats the same,
    so a read that noted no file has nothing to stand on and is read again."""
    from kiro_crew.apps import declared_agents_fabric

    calls: list[str] = []

    def reads_nothing(entry):
        calls.append(entry.name)
        return ("label", True, frozenset({"worker"}))

    monkeypatch.setattr(
        declared_agents_fabric, "_noted_declared_agents", lambda entry, note: reads_nothing(entry)
    )
    entry = tmp_path / "noted-nothing"
    first = declared_agents_fabric.remembered_declared_agents(entry)
    assert declared_agents_fabric.remembered_declared_agents(entry) == first
    assert calls == ["noted-nothing", "noted-nothing"]
    assert str(entry) not in declared_agents_fabric._DECLARED_MEMO


@pytest.mark.usefixtures("runtime_fabric_on", "_memo_kept_off_windows")
def test_owning_app_lookup_stamps_only_the_agent_paths_the_screen_accepts(
    agents_dir, monkeypatch, tmp_path
):
    """A manifest agent path the path screen refuses (rooted here; a UNC path on
    Windows) is never stat'ed to stamp the remembered answer."""
    from kiro_crew.apps import declared_agents_fabric

    _install_app(enabled=True)
    refused = tmp_path / "elsewhere" / "agent.json"
    manifest = manager_mod.app_dir(APP) / manager_mod.APP_MANIFEST_FILENAME
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    raw["agents"].append(str(refused))
    manifest.write_text(json.dumps(raw), encoding="utf-8")
    stamped: list[Path] = []
    real = declared_agents_fabric._stamps

    def recording(paths):
        stamped.extend(paths)
        return real(paths)

    monkeypatch.setattr(declared_agents_fabric, "_stamps", recording)
    assert manager_mod.owning_app_for_agent("worker").app == APP
    assert manager_mod.app_dir(APP) / "agents" / "worker.json" in stamped
    assert refused not in stamped


@pytest.mark.usefixtures("runtime_fabric_on")  # the memo is the fabric's; off reads every time
@pytest.mark.parametrize("windows", [False, True], ids=["posix", "windows"])
def test_owning_app_lookup_keeps_no_answer_on_windows(agents_dir, monkeypatch, windows):
    """On Windows ``st_ctime_ns`` is creation time, so the racy-window check cannot see
    an edit made during the read: every lookup reads the app again there."""
    import time as time_mod

    from kiro_crew import platform_compat
    from kiro_crew.apps import declared_agents_fabric, manager_lookup

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
    _install_app(enabled=True)
    clock = ManualClock(
        start=(time_mod.time_ns() + 10 * declared_agents_fabric._RACY_WINDOW_NS) / 1e9
    )
    clock.install(monkeypatch, declared_agents_fabric)
    reads: list[str] = []
    real = manager_lookup._owner_json

    def counting(path, **kwargs):
        reads.append(Path(path).name)
        return real(path, **kwargs)

    monkeypatch.setattr(manager_lookup, "_owner_json", counting)
    assert manager_mod.owning_app_for_agent("worker").app == APP
    first = list(reads)
    assert first
    reads.clear()
    assert manager_mod.owning_app_for_agent("worker").app == APP
    assert reads == (first if windows else [])


def test_off_owning_app_lookup_gives_an_edited_agent_files_new_answer(agents_dir, monkeypatch):
    """With the Runtime Fabric off an edited agent file gives the new answer at the next
    lookup, which reads the files again."""
    import time as time_mod

    from kiro_crew.apps import declared_agents_fabric, manager_lookup

    _install_app(enabled=True)
    clock = ManualClock(
        start=(time_mod.time_ns() + 10 * declared_agents_fabric._RACY_WINDOW_NS) / 1e9
    )
    clock.install(monkeypatch, declared_agents_fabric)
    reads: list[str] = []
    real = manager_lookup._owner_json

    def counting(path, **kwargs):
        reads.append(Path(path).name)
        return real(path, **kwargs)

    monkeypatch.setattr(manager_lookup, "_owner_json", counting)
    assert manager_mod.owning_app_for_agent("worker").app == APP
    spec = manager_mod.app_dir(APP) / "agents" / "worker.json"
    spec.write_text(json.dumps({"name": "renamed", "prompt": "p", "tools": []}), encoding="utf-8")
    reads.clear()
    assert manager_mod.owning_app_for_agent("worker") is None
    assert manager_mod.owning_app_for_agent("renamed").app == APP
    assert "worker.json" in reads


@pytest.mark.usefixtures("runtime_fabric_on", "_memo_kept_off_windows")
@pytest.mark.parametrize("which", ["installed.json", "app.json", "agent"])
def test_a_file_the_owner_screen_refuses_is_never_stat_ed_and_never_remembered(
    agents_dir, monkeypatch, which
):
    """No filesystem call on an app file the screen refused, on any lookup, and its
    refused answer is screened again next time rather than kept."""
    import os
    import sys

    from kiro_crew.apps import manager_lookup

    _install_app(enabled=True)
    root = manager_mod.app_dir(APP)
    refused = {
        "installed.json": root / manager_mod.INSTALLED_META_FILENAME,
        "app.json": root / manager_mod.APP_MANIFEST_FILENAME,
        "agent": root / "agents" / "worker.json",
    }[which]
    # The read's own screen refuses the file, as it refuses a link out of the app; an
    # agent path linked out is refused by the path screen before any read.
    screened: list[Path] = []
    real_screen = manager_lookup._screened_spec_path

    def screen(path, **kwargs):
        if Path(path) == refused:
            screened.append(Path(path))
            return None
        return real_screen(path, **kwargs)

    monkeypatch.setattr(manager_lookup, "_screened_spec_path", screen)
    statted: list[str] = []
    # The screens read the tree to decide; any other call the lookup makes counts,
    # direct or through a helper, stat or lstat.
    screens = {"_screened_spec_path", "_app_path_refusal", "screen_app_path", "_read_agent_spec"}

    def recorder(real):
        def recording(path, *args, **kwargs):
            frame = sys._getframe(1)
            while frame is not None and frame.f_code.co_name not in screens:
                if frame.f_code.co_filename == manager_lookup.__file__:
                    statted.append(os.fspath(path))
                    break
                frame = frame.f_back
            return real(path, *args, **kwargs)

        return recording

    monkeypatch.setattr(os, "stat", recorder(os.stat))
    monkeypatch.setattr(os, "lstat", recorder(os.lstat))
    for _ in range(2):
        assert manager_mod.owning_app_for_agent("worker") is None
    assert str(refused) not in statted
    assert len(screened) == 2


@pytest.mark.parametrize("bad", ["refused", "missing"])
def test_an_app_with_one_bad_agent_file_still_owns_its_good_agent(agents_dir, monkeypatch, bad):
    """A refused or missing agent file costs only that agent: the app still owns its
    good one on every lookup, and is read through the screens again each time."""
    from kiro_crew.apps import declared_agents_fabric, manager_lookup

    _install_app(enabled=True)
    root = manager_mod.app_dir(APP)
    manifest = root / manager_mod.APP_MANIFEST_FILENAME
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    raw["agents"].append("agents/bad.json")
    manifest.write_text(json.dumps(raw), encoding="utf-8")
    bad_path = root / "agents" / "bad.json"
    if bad == "refused":
        bad_path.write_text(json.dumps({"name": "bad", "prompt": "p"}), encoding="utf-8")
    # Every file older than the racy window, so only the refusal keeps the answer out.
    monkeypatch.setattr(declared_agents_fabric, "_RACY_WINDOW_NS", -(10**12))
    real_screen = manager_lookup._screened_spec_path
    real_read = manager_lookup._owner_json
    asked: list[Path] = []

    def screen(path, **kwargs):
        return None if Path(path) == bad_path else real_screen(path, **kwargs)

    def read(path, **kwargs):
        if Path(path) == bad_path:
            asked.append(Path(path))
        return real_read(path, **kwargs)

    if bad == "refused":
        monkeypatch.setattr(manager_lookup, "_screened_spec_path", screen)
    monkeypatch.setattr(manager_lookup, "_owner_json", read)
    for _ in range(2):
        owner = manager_mod.owning_app_for_agent("worker")
        assert owner is not None and owner.app == APP
    assert len(asked) == 2


@pytest.mark.usefixtures("runtime_fabric_on", "_memo_kept_off_windows")
@pytest.mark.parametrize(
    "refused_read", ["installed.json", "app.json", "agent rel", "agent spec", "screened root"]
)
def test_an_answer_resting_on_a_refused_read_is_read_again_once_it_is_lifted(
    agents_dir, monkeypatch, refused_read
):
    """Every read the declared-agent answer depends on, refused once and then lifted
    with every stamped file unchanged: the next lookup reads the app again and finds
    its agent, so a passing refusal is never remembered as the app's answer."""
    from kiro_crew import hooks
    from kiro_crew.apps import declared_agents_fabric, manager_lookup

    _install_app(enabled=True)
    root = manager_mod.app_dir(APP)
    # Every file older than the racy window, so only the refusal keeps the answer out.
    monkeypatch.setattr(declared_agents_fabric, "_RACY_WINDOW_NS", -(10**12))
    refusing = [True]
    file = {
        "installed.json": root / manager_mod.INSTALLED_META_FILENAME,
        "app.json": root / manager_mod.APP_MANIFEST_FILENAME,
        "agent spec": root / "agents" / "worker.json",
    }.get(refused_read)
    real_screen = manager_lookup._screened_spec_path
    # The agent path and the app root are refused where every app-path check asks,
    # the shared screen: "could not finish checking", which a later lookup may pass.
    unchecked = {"agent rel": root / "agents" / "worker.json", "screened root": root}.get(
        refused_read
    )
    real_screen_file = hooks.screen_file_path

    def screen(path, **kwargs):
        if refusing[0] and Path(path) == file:
            return None
        return real_screen(path, **kwargs)

    def screen_file(path, *args, **kwargs):
        if refusing[0] and Path(path) == unchecked:
            return hooks.PathDecline.UNCHECKED
        return real_screen_file(path, *args, **kwargs)

    monkeypatch.setattr(manager_lookup, "_screened_spec_path", screen)
    monkeypatch.setattr(hooks, "screen_file_path", screen_file)
    reads: list[str] = []
    real_read = manager_lookup._owner_json

    def counting(path, **kwargs):
        reads.append(Path(path).name)
        return real_read(path, **kwargs)

    monkeypatch.setattr(manager_lookup, "_owner_json", counting)
    assert manager_mod.owning_app_for_agent("worker") is None
    refusing[0] = False
    reads.clear()
    owner = manager_mod.owning_app_for_agent("worker")
    assert reads, "the lookup answered from the refused read without reading again"
    assert owner is not None and owner.app == APP
