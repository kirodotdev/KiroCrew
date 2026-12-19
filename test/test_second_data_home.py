"""A second data home on the same ``$HOME`` (config.md, "A second data home on the same `$HOME`").

Both installs keep Crew's specs in kiro-cli's one agents folder. The second one,
started without ``KIRO_HOME``, leaves the first one's specs alone, so its worker
mirror stays the first one's and its dispatch is refused as stale. Started with
``KIRO_HOME=<its data home>/kiro``, it owns its own folder and dispatches.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from agent_home_isolation_helpers import _durable_checkout

from conftest import forget_env_at_teardown
from kiro_crew.atomic_write import rename_with_retry

#: The module seams the floor pins to a per-test agents dir; unset here so the
#: agents folder is the one the environment resolves, as in a real install.
_SPEC_DIR_SEAMS = (
    ("kiro_crew.agent", "KIRO_AGENTS_DIR"),
    ("kiro_crew.agent_discovery", "_KIRO_AGENTS_DIR"),
    ("kiro_crew.apps.bridges", "KIRO_AGENTS_DIR"),
    ("kiro_crew.cli_doctor", "KIRO_AGENTS_DIR"),
    ("kiro_crew.doctor_deadpath", "KIRO_AGENTS_DIR"),
)


@pytest.fixture
def two_homes(monkeypatch, tmp_path):
    """One ``$HOME`` under *tmp_path*, a durable checkout, and two data homes on it."""
    user = tmp_path / "user"
    user.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: user))
    for module, attr in _SPEC_DIR_SEAMS:
        if module in sys.modules:
            monkeypatch.setattr(sys.modules[module], attr, None, raising=False)
    from kiro_crew import agent, agent_state
    from kiro_crew.config import paths

    # Each data home keeps its own mirror record, as a separate process would read it.
    monkeypatch.setattr(
        agent_state, "_state_path", lambda: paths.config_dir() / agent_state._STATE_FILENAME
    )
    _durable_checkout(monkeypatch, agent)
    monkeypatch.delenv("KIROCREW_POD", raising=False)
    forget_env_at_teardown(monkeypatch, "KIRO_HOME")
    return user, tmp_path / "home-a", tmp_path / "home-b"


def _boot(monkeypatch, data_home: Path, *, kiro_home: Path | None = None) -> None:
    """Start an install on *data_home*: the spec rebuild its gateway runs at boot."""
    from kiro_crew import agent

    monkeypatch.setenv("KIROCREW_HOME", str(data_home))
    if kiro_home is None:
        monkeypatch.delenv("KIRO_HOME", raising=False)
    else:
        monkeypatch.setenv("KIRO_HOME", str(kiro_home))
    agent.rebuild_agent_config()


def _dispatch_worker() -> None:
    """The freshness check a conductor's worker dispatch runs before it spawns."""
    from kiro_crew import agent

    agent.require_fresh_derived_spec("kirocrew-worker", None)


def test_a_second_home_without_kiro_home_has_its_worker_refused(two_homes, monkeypatch):
    user, home_a, home_b = two_homes
    from kiro_crew.agent import DerivedSpecStale

    _boot(monkeypatch, home_a)
    _dispatch_worker()
    _boot(monkeypatch, home_b)
    with pytest.raises(DerivedSpecStale) as refused:
        _dispatch_worker()
    text = str(refused.value)
    assert "kirocrew-worker.json mirrors an older generation of" in text
    assert "this instance's data home does not own" in text
    assert str(user / ".kiro" / "agents") in text


def test_a_second_home_with_its_own_kiro_home_dispatches(two_homes, monkeypatch):
    user, home_a, home_b = two_homes
    from kiro_crew.config import paths

    _boot(monkeypatch, home_a)
    _dispatch_worker()
    _boot(monkeypatch, home_b, kiro_home=home_b / "kiro")
    _dispatch_worker()
    assert paths.kiro_agents_dir() == (home_b / "kiro" / "agents").resolve()
    assert (home_b / "kiro" / "agents" / "kirocrew-worker.json").is_file()
    assert (user / ".kiro" / "agents" / "kirocrew-worker.json").is_file()


# ── A non-default data home uses main's layout: kiro-cli's one user folder ──


@pytest.fixture
def one_home(two_homes, monkeypatch):
    """``$HOME`` under tmp with a ``~/.kiro``; returns (user home, a non-default data home)."""
    from kiro_crew.config import paths

    user, home_a, _home_b = two_homes
    (user / ".kiro").mkdir()
    monkeypatch.setenv("HOME", str(user))
    monkeypatch.setattr(paths, "_agents_dir_override", None)
    monkeypatch.setattr(paths, "_sessions_dir_override", None)
    return user, home_a


@pytest.mark.parametrize("which", ["unset", "default", "legacy", "non-default"])
def test_every_data_home_reads_kiro_clis_own_user_folder(one_home, monkeypatch, which):
    from kiro_crew.config import paths

    user, data_home = one_home
    if which == "unset":
        monkeypatch.delenv("KIROCREW_HOME", raising=False)
    else:
        chosen = {"default": ".kiro/crew", "legacy": ".kirocrew"}.get(which)
        monkeypatch.setenv("KIROCREW_HOME", str(user / chosen if chosen else data_home))
    assert paths.kiro_home() == user / ".kiro"
    assert paths.ambient_agents_dir() == paths.kiro_agents_dir() == user / ".kiro" / "agents"
    assert paths.mate_agents_dir() == user / ".kiro" / "mates" / "agents"
    assert paths.kiro_sessions_dir() == user / ".kiro" / "sessions" / "cli"


def test_the_kas_sign_in_stays_in_the_data_home(one_home, monkeypatch):
    from kiro_crew.auth.store import TokenStore
    from kiro_crew.config import paths

    _user, data_home = one_home
    monkeypatch.setenv("KIROCREW_HOME", str(data_home))
    assert TokenStore(paths.config_dir())._kas_dir == data_home.resolve() / "kas"
    monkeypatch.setenv("KIRO_HOME", str(data_home / "kiro"))
    assert TokenStore(paths.config_dir())._kas_dir == data_home.resolve() / "kas"


def test_a_kiro_home_the_caller_set_is_kept(one_home, monkeypatch, tmp_path):
    from kiro_crew.config import paths

    _user, data_home = one_home
    monkeypatch.setenv("KIROCREW_HOME", str(data_home))
    monkeypatch.setenv("KIRO_HOME", str(tmp_path / "chosen"))
    assert paths.ambient_agents_dir() == (tmp_path / "chosen").resolve() / "agents"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX paths only")
@pytest.mark.parametrize("which", ["default", "non-default"])
def test_the_sandbox_seals_the_one_agents_folder_and_registry(one_home, monkeypatch, which):
    from kiro_crew import sandbox

    user, data_home = one_home
    monkeypatch.setenv(
        "KIROCREW_HOME", str(user / ".kiro" / "crew" if which == "default" else data_home)
    )
    assert sandbox._resolved_kiro_agents_targets() == [str(user / ".kiro" / "agents")]
    targets = sandbox._resolved_kiro_mcp_registry_targets()
    assert targets == [str(user / ".kiro" / "settings" / "mcp.json")]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX paths only")
def test_a_symlinked_kiro_home_is_guarded_and_spelled_as_written(one_home, monkeypatch, tmp_path):
    from kiro_crew import sandbox
    from kiro_crew.sandbox_plan import BACKEND_SEATBELT, SandboxRequest

    user, data_home = one_home
    monkeypatch.setenv("KIROCREW_HOME", str(data_home))
    real = tmp_path / "dotfiles-kiro"
    rename_with_retry(user / ".kiro", real)
    (user / ".kiro").symlink_to(real, target_is_directory=True)
    (real / "agents").mkdir()
    assert str(user / ".kiro" / "agents") in sandbox._resolved_kiro_agents_targets()
    host = sandbox._live_plan_host(SandboxRequest(tier="standard", backend=BACKEND_SEATBELT))
    assert str(user / ".kiro") in host.readonly_ancestor_guards


def test_a_users_own_agent_is_found_on_a_non_default_home(one_home, monkeypatch):
    import json

    from kiro_crew.agent_discovery_parts.agent_roster import list_agents
    from kiro_crew.agent_parts.spec_lookup import agent_spec_path
    from kiro_crew.config import paths

    user, data_home = one_home
    monkeypatch.setenv("KIROCREW_HOME", str(data_home))
    agents = user / ".kiro" / "agents"
    agents.mkdir()
    spec = agents / "my-agent.json"
    spec.write_text(json.dumps({"name": "my-agent", "description": "mine"}), encoding="utf-8")
    assert paths.spec_dir_for("my-agent") == agents
    assert agent_spec_path("my-agent") == spec
    assert "my-agent" in {a.name for a in list_agents()}


def test_the_agents_folder_is_write_fenced_on_a_non_default_home(one_home, monkeypatch):
    from kiro_crew.security import is_sensitive_write_path

    user, data_home = one_home
    monkeypatch.setenv("KIROCREW_HOME", str(data_home))
    assert is_sensitive_write_path(str(user / ".kiro" / "agents" / "x.json"))
