from __future__ import annotations

import os
import sys
from types import SimpleNamespace

import pytest
from test_sandbox_windows_mask import _plan, _run_masked, masked_home  # noqa: F401

from kiro_crew import config as crew_config
from kiro_crew import sandbox_windows
from kiro_crew import sandbox_windows_launcher as launcher
from kiro_crew.agent_sdk import tool_gate as gate

CACHES = {"npm_config_cache": "npm-cache", "PIP_CACHE_DIR": "pip-cache", "UV_CACHE_DIR": "uv-cache"}
PLANNED = {name.upper() for name, _leaf in sandbox_windows._SCRATCH_CACHES}


def _agent_env(monkeypatch, env) -> None:
    loaded = SimpleNamespace(agent=SimpleNamespace(env=env))
    monkeypatch.setattr(crew_config.KiroCrewConfig, "load", classmethod(lambda cls: loaded))


@pytest.fixture
def unset(monkeypatch):
    for spelling in [key for key in os.environ if key.upper() in PLANNED]:
        monkeypatch.delenv(spelling, raising=False)
    _agent_env(monkeypatch, {})
    return monkeypatch


def _plan_env(monkeypatch, tmp_path, grant) -> dict:
    run_dir = tmp_path / "run"
    run_dir.mkdir(exist_ok=True)
    monkeypatch.setattr(sandbox_windows, "_ensure_run_dir", lambda: str(run_dir))
    monkeypatch.setattr(sandbox_windows, "config_dir", lambda: tmp_path / "data")
    _argv, plan_path = sandbox_windows.mask_argv(
        ["codex"],
        mode="auto",
        hidden=[str(tmp_path / "home" / ".aws")],
        state=gate.WINDOWS_MASK_STATE_FOLDERS["codex"],
        write=[str(tmp_path / "proj"), *grant],
        grant=grant,
        project=str(tmp_path / "proj"),
    )
    return launcher.load_plan(plan_path)["set_env"]


def test_each_cache_is_in_the_first_grant_folder(unset, tmp_path) -> None:
    scratch, shared = tmp_path / "z-scratch", tmp_path / "a-shared"
    env = _plan_env(unset, tmp_path, [str(scratch), str(shared)])
    root = os.path.realpath(str(scratch))
    assert env.pop("KIROCREW_SANDBOX_ACTIVE") == "1"
    assert env.pop("KIROCREW_SANDBOX_LEVEL")
    assert env == {name: os.path.join(root, leaf) for name, leaf in CACHES.items()}


def test_a_child_with_no_folder_of_its_own_gets_no_cache(unset, tmp_path) -> None:
    env = _plan_env(unset, tmp_path, [])
    assert not {name.upper() for name in env} & PLANNED


def test_a_cache_the_owner_names_is_left_to_the_owner(unset, tmp_path) -> None:
    unset.setenv("NPM_CONFIG_CACHE", r"D:\owner\npm")
    _agent_env(unset, {"pip_cache_dir": r"D:\owner\pip"})
    env = _plan_env(unset, tmp_path, [str(tmp_path / "scratch")])
    assert {name.upper() for name in env} & PLANNED == {"UV_CACHE_DIR"}
    child = launcher.child_environment(
        {"set_env": env}, {"NPM_CONFIG_CACHE": r"D:\owner\npm", "PIP_CACHE_DIR": r"D:\owner\pip"}
    )
    assert child["NPM_CONFIG_CACHE"] == r"D:\owner\npm"
    assert child["PIP_CACHE_DIR"] == r"D:\owner\pip"


def test_an_unreadable_config_still_plans_every_cache(unset, tmp_path) -> None:
    def unreadable(cls):
        raise OSError("unreadable")

    unset.setattr(crew_config.KiroCrewConfig, "load", classmethod(unreadable))
    env = _plan_env(unset, tmp_path, [str(tmp_path / "scratch")])
    assert {name.upper() for name in env} & PLANNED == PLANNED


def test_no_cache_name_is_one_the_agent_scrub_removes() -> None:
    from kiro_crew.config.sections import agent_env_scrub_removes

    spellings = {
        spelling
        for name, _leaf in sandbox_windows._SCRATCH_CACHES
        for spelling in (name, name.upper(), name.lower())
    }
    assert not [name for name in spellings if agent_env_scrub_removes(name)]


def test_no_cache_moves_a_harness_state_folder() -> None:
    read = {
        recipe["env"].upper()
        for recipes in gate.WINDOWS_MASK_STATE_FOLDERS.values()
        for recipe in recipes
    }
    assert "XDG_CACHE_HOME" in read
    assert not read & PLANNED


_CACHE_WRITER = """
import os, sys
for name in sys.argv[1:]:
    try:
        folder = os.environ[name]
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, "probe"), "w") as handle:
            handle.write("x")
        print(name, "OK")
    except (KeyError, OSError) as exc:
        print(name, "DENIED", type(exc).__name__)
"""


def test_a_masked_child_writes_each_cache(masked_home, unset, tmp_path) -> None:  # noqa: F811
    project, scratch = masked_home / "project", masked_home / "scratch"
    scratch.mkdir()
    script = project / "writer.py"
    script.write_text(_CACHE_WRITER, encoding="utf-8")
    plan = _plan(
        tmp_path,
        hide=[str(masked_home / ".aws")],
        write=[str(project), str(scratch)],
        grant=[str(masked_home)],
        project=str(project),
        home=str(masked_home),
        set_env={
            "KIROCREW_SANDBOX_ACTIVE": "1",
            **sandbox_windows._scratch_cache_env([str(scratch)]),
        },
    )
    code, out, err = _run_masked(plan, [sys.executable, str(script), *CACHES], str(project))
    assert code == 0, err
    assert out.split("\n")[:-1] == [f"{name} OK" for name in CACHES]
    for leaf in CACHES.values():
        assert (scratch / leaf / "probe").read_text(encoding="utf-8") == "x"
