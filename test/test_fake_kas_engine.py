"""``kiro_crew.testing.fake_kas_engine``: the engine root offline tests hand a gateway.

The root must be one ``acp.kas_bundle.installed_bundle`` accepts, its launcher must
name the packaged fake backend, and the ``.cmd`` launcher must refuse a path cmd.exe
cannot quote rather than write a line that runs something else.
"""

from __future__ import annotations

import json
import shlex

import pytest

from kiro_crew.agent_sdk.kas_bundle import pinned_version
from kiro_crew.constants import BUNDLED_KAS_DIR_ENV
from kiro_crew.testing import fake_kas_engine as fke


def test_the_posix_root_names_a_runnable_launcher(tmp_path, monkeypatch):
    monkeypatch.setattr(fke.sys, "platform", "linux")
    root = fke.fake_kas_engine_root(tmp_path / "engine")
    version_dir = root / pinned_version()
    record = json.loads((version_dir / "install.json").read_text(encoding="utf-8"))
    assert record["acp_server"] == fke.FAKE_ACP_SERVER_NAME
    launcher = version_dir / record["node_bin"]
    assert launcher.name == "node"
    assert "fake_acp_backend" in launcher.read_text(encoding="utf-8")
    assert (version_dir / fke.FAKE_ACP_SERVER_NAME).is_file()


def test_the_windows_root_writes_a_cmd_launcher(tmp_path, monkeypatch):
    monkeypatch.setattr(fke.sys, "platform", "win32")
    root = fke.fake_kas_engine_root(tmp_path / "engine")
    version_dir = root / pinned_version()
    record = json.loads((version_dir / "install.json").read_text(encoding="utf-8"))
    launcher = version_dir / record["node_bin"]
    assert launcher.name == "node.cmd"
    text = launcher.read_bytes().decode("utf-8")
    assert text.startswith("@echo off\r\n") and text.rstrip().endswith("%*")


@pytest.mark.parametrize("value", ['C:\\a"b', "a\rb", "a\nb"])
def test_a_value_cmd_cannot_quote_is_refused(value):
    with pytest.raises(ValueError, match="cannot quote"):
        fke._cmd_literal(value)


def test_a_percent_is_doubled_for_cmd():
    assert fke._cmd_literal(r"C:\100%\py.exe") == r'"C:\100%%\py.exe"'


def test_the_env_names_the_root_through_the_existing_variable(tmp_path):
    env = fke.fake_kas_engine_env(tmp_path / "engine")
    assert set(env) == {BUNDLED_KAS_DIR_ENV}
    assert (tmp_path / "engine" / pinned_version() / "install.json").is_file()


def test_main_prints_the_root_for_one_directory(tmp_path, capsys):
    assert fke.main([str(tmp_path / "engine")]) == 0
    printed = capsys.readouterr().out.strip()
    assert printed == str((tmp_path / "engine").resolve())


@pytest.mark.parametrize("argv", [[], ["a", "b"]])
def test_main_refuses_any_other_argument_count(argv, capsys):
    assert fke.main(argv) == 2
    assert "usage:" in capsys.readouterr().err


def _launcher_text(root):
    version_dir = root / pinned_version()
    record = json.loads((version_dir / "install.json").read_text(encoding="utf-8"))
    return (version_dir / record["node_bin"]).read_bytes().decode("utf-8")


def test_a_callers_program_is_started_as_itself(tmp_path, monkeypatch):
    monkeypatch.setattr(fke.sys, "platform", "linux")
    wrapper = tmp_path / "gated-fake-backend"
    text = _launcher_text(fke.fake_kas_engine_root(tmp_path / "engine", wrapper))
    assert text.splitlines()[-1] == f'exec {shlex.quote(str(wrapper))} "$@"'
    assert "fake_acp_backend" not in text


def test_a_callers_python_file_runs_on_this_interpreter(tmp_path, monkeypatch):
    monkeypatch.setattr(fke.sys, "platform", "linux")
    backend = tmp_path / "backend.py"
    text = _launcher_text(fke.fake_kas_engine_root(tmp_path / "engine", backend))
    words = shlex.join([fke.sys.executable, str(backend)])
    assert text.splitlines()[-1] == f'exec {words} "$@"'


def test_the_posix_launcher_puts_this_checkout_on_the_import_path(tmp_path, monkeypatch):
    import kiro_crew

    monkeypatch.setattr(fke.sys, "platform", "linux")
    source = str(fke.Path(kiro_crew.__file__).resolve().parent.parent)
    text = _launcher_text(fke.fake_kas_engine_root(tmp_path / "engine"))
    assert f"PYTHONPATH={shlex.quote(source)}" in text and "export PYTHONPATH" in text


def test_the_windows_launcher_calls_a_callers_cmd(tmp_path, monkeypatch):
    monkeypatch.setattr(fke.sys, "platform", "win32")
    shim = tmp_path / "kiro-backend.cmd"
    text = _launcher_text(fke.fake_kas_engine_root(tmp_path / "engine", shim))
    lines = text.split("\r\n")
    assert lines[1].startswith('set "PYTHONPATH=') and lines[1].endswith(';%PYTHONPATH%"')
    assert lines[2] == f'call "{shim}" %*'


def test_the_env_carries_the_callers_program(tmp_path, monkeypatch):
    monkeypatch.setattr(fke.sys, "platform", "linux")
    wrapper = tmp_path / "wrapper"
    env = fke.fake_kas_engine_env(tmp_path / "engine", wrapper)
    assert f"exec {shlex.quote(str(wrapper))}" in _launcher_text(fke.Path(env[BUNDLED_KAS_DIR_ENV]))


def test_the_placeholder_sign_in_lands_in_that_homes_vault(tmp_path, monkeypatch):
    from kiro_crew.auth.store import TokenStore

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "other"))
    fke.seed_placeholder_sign_in(tmp_path / "home")
    stored = TokenStore(tmp_path / "home").load("builder_id")
    assert stored is not None and stored.access_token == "e2e-placeholder-token"
    assert fke.os.environ["KIROCREW_HOME"] == str(tmp_path / "other")


def test_the_placeholder_sign_in_keeps_a_sign_in_the_home_already_holds(tmp_path):
    """A reused pod home with a real sign-in keeps it; seeding again is harmless."""
    from datetime import datetime, timezone

    from kiro_crew.auth.store import KasToken, TokenStore

    home = tmp_path / "home"
    real = KasToken(
        access_token="real-account",
        expires_at=datetime(2099, 1, 1, tzinfo=timezone.utc),
        provider="BuilderId",
        identity="builder_id",
    )
    TokenStore(home).save(real)
    with pytest.raises(ValueError, match="already holds a sign-in"):
        fke.seed_placeholder_sign_in(home)
    assert TokenStore(home).load("builder_id").access_token == "real-account"
    fresh = tmp_path / "fresh"
    fke.seed_placeholder_sign_in(fresh)
    fke.seed_placeholder_sign_in(fresh)
    assert TokenStore(fresh).load("builder_id").access_token == "e2e-placeholder-token"


def test_the_placeholder_sign_in_never_writes_the_default_home(tmp_path, monkeypatch):
    """The default data home holds the operator's real sign-in, so it is refused."""
    monkeypatch.setenv("HOME", str(tmp_path / "os-home"))
    monkeypatch.setattr(fke.Path, "home", classmethod(lambda cls: tmp_path / "os-home"))
    default = tmp_path / "os-home" / ".kiro" / "crew"
    with pytest.raises(ValueError, match="refusing to seed"):
        fke.seed_placeholder_sign_in(default)
    assert not (default / "kas").exists()


def test_a_kas_backend_without_the_fake_engine_is_refused(tmp_path):
    """``kas_backend`` names the fake engine's program, so it needs that engine."""
    from kiro_crew.testing.harness import spawn_feature_gateway

    with pytest.raises(ValueError, match="kas_backend needs fake_kas_engine=True"):
        with spawn_feature_gateway(fake_kas_engine=False, kas_backend=tmp_path / "b"):
            pass
