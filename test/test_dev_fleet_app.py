"""The app backend's spawn env carries the platform's own settings.

A gateway-spawned app backend starts from ``minimal_env()``, which strips every
variable; the spawn re-adds the config home and the settings their owner names, so a
backend resolves the same home and source checkout as the gateway that spawned it.
"""

from __future__ import annotations


def test_backend_spawn_env_includes_kirocrew_home(monkeypatch):
    """The app backend must resolve the SAME config home as the gateway:
    minimal_env() strips KIROCREW_HOME, so spawn must re-inject it or the
    backend reads the wrong .app_secret and every proxied call 401s."""
    import kiro_crew.apps.registry as registry

    monkeypatch.setenv("KIROCREW_HOME", "/tmp/some-pod-home")
    env = registry.minimal_env(KIROCREW_HOME="/tmp/some-pod-home")
    assert env["KIROCREW_HOME"] == "/tmp/some-pod-home"
    # And the bare strip behavior that motivated the fix:
    assert "KIROCREW_HOME" not in registry.minimal_env()


def test_backend_spawn_env_passes_project_dir(monkeypatch, tmp_path):
    """KIROCREW_PROJECT_DIR is a platform var like KIROCREW_HOME — backends
    (e.g. dev-fleet worktree discovery) need the gateway's source checkout."""
    import inspect

    import kiro_crew.apps.backend as backend_mod
    from kiro_crew.apps.backend_settings_env import backend_settings_env

    src = inspect.getsource(backend_mod)
    assert "KIROCREW_HOME=str(config_dir())" in src
    # The spawn adds the settings its owner names, the project checkout among them.
    assert "backend_settings_env()" in src
    checkout = str(tmp_path / "checkout")
    monkeypatch.setenv("KIROCREW_PROJECT_DIR", checkout)
    assert backend_settings_env()["KIROCREW_PROJECT_DIR"] == checkout
