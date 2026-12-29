"""``kirocrew update --reinstall``: repair a package install at the same version.

Every install here is faked: the feed is a stubbed ``urlopen``, the installer a
stubbed ``Popen`` that never runs, and the install shape is set by patching the
venv probes. Nothing on this host is reinstalled.
"""

from __future__ import annotations

import json
import sys
from unittest.mock import MagicMock, patch

import pytest

from kiro_crew.platform.update_layout import InstallLayout

_LAYOUT = InstallLayout(
    kind="wheel", proj="", is_git=False, is_externally_managed=False, guidance=""
)


def _manifest(version: str) -> bytes:
    return json.dumps(
        {
            "schema": "kirocrew-cli-artifact-manifest-v1",
            "channel": "stable",
            "version": version,
            "pub_date": "2026-12-28T12:00:00Z",
        }
    ).encode("utf-8")


class _Resp:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def read(self, n: int = -1) -> bytes:
        return self._body

    def __enter__(self) -> "_Resp":
        return self

    def __exit__(self, *a: object) -> None:
        pass


@pytest.fixture
def wheel_install(monkeypatch, tmp_path):
    """A wheel install on 0.2.0 whose feed answers with the version set on it."""
    import kiro_crew.cli_server as cs

    monkeypatch.delenv("KIROCREW_PROJECT_DIR", raising=False)
    monkeypatch.delenv("KIROCREW_CDN_BASE", raising=False)
    monkeypatch.setattr("kiro_crew.platform.update_layout.distribution", lambda: "wheel")
    monkeypatch.setattr("kiro_crew.platform.update_layout.data_home", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.cli_server.__version__", "0.2.0")
    monkeypatch.setattr("kiro_crew.__version__", "0.2.0")
    monkeypatch.setattr("sys.platform", "linux")
    monkeypatch.setattr(cs, "_snapshot_memory_or_exit", lambda: None)
    # A gateway probe in the "already latest" report must stay local.
    monkeypatch.setattr(
        "kiro_crew.doctor_checks.services._running_gateway_version", lambda port: None
    )

    feed = {"version": "0.2.0"}
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: _Resp(_manifest(feed["version"])))
    popen_calls: list[tuple] = []

    def fake_popen(*args, **kwargs):
        popen_calls.append(args)
        proc = MagicMock()
        # Above every pid_max: no stop path could signal a live process.
        proc.pid = 99_999_999_999
        proc.wait.return_value = 0
        return proc

    monkeypatch.setattr("subprocess.Popen", fake_popen)
    shadow_calls: list[tuple] = []
    monkeypatch.setattr(cs, "_update_managed_venv", lambda *a: shadow_calls.append(a))

    def shape(managed: bool, pipx: bool) -> None:
        monkeypatch.setattr(
            "kiro_crew.platform.wheel_engine.running_from_managed_venv", lambda: managed
        )
        monkeypatch.setattr("kiro_crew.platform.wheel_engine.running_from_pipx", lambda: pipx)

    return cs, feed, popen_calls, shadow_calls, shape


def test_same_version_without_reinstall_installs_nothing(wheel_install, capsys) -> None:
    cs, _feed, popen_calls, shadow_calls, shape = wheel_install
    shape(managed=False, pipx=True)
    cs._update_wheel(_LAYOUT)
    assert "already on the latest" in capsys.readouterr().out.lower()
    assert popen_calls == [] and shadow_calls == []


def test_reinstall_on_pipx_reruns_the_installer_at_the_same_version(wheel_install, capsys) -> None:
    cs, _feed, popen_calls, shadow_calls, shape = wheel_install
    shape(managed=False, pipx=True)
    cs._update_wheel(_LAYOUT, reinstall=True)
    out = capsys.readouterr().out
    assert "reinstalled 0.2.0" in out.lower()
    assert len(popen_calls) == 1 and popen_calls[0][0][:2] == ["sh", "-c"]
    assert shadow_calls == []


def test_reinstall_on_the_managed_venv_refuses_and_runs_no_installer(wheel_install, capsys) -> None:
    """The installer re-run could land in pipx, not this venv, so nothing runs."""
    cs, _feed, popen_calls, shadow_calls, shape = wheel_install
    shape(managed=True, pipx=True)
    with pytest.raises(SystemExit) as exc:
        cs._update_wheel(_LAYOUT, reinstall=True)
    assert exc.value.code == 1
    out = capsys.readouterr().out
    assert "cannot rebuild the version this managed install runs" in out
    assert "reinstalling" not in out.lower() and "reinstalled" not in out.lower()
    assert popen_calls == [] and shadow_calls == []


def test_a_newer_feed_with_reinstall_still_takes_the_shadow_engine(wheel_install) -> None:
    cs, feed, popen_calls, shadow_calls, shape = wheel_install
    feed["version"] = "0.3.0"
    shape(managed=True, pipx=False)
    cs._update_wheel(_LAYOUT, reinstall=True)
    assert len(shadow_calls) == 1 and shadow_calls[0][-1] == "0.3.0"
    assert popen_calls == []


def test_reinstall_never_installs_an_older_feed_version(wheel_install, capsys) -> None:
    cs, feed, popen_calls, shadow_calls, shape = wheel_install
    feed["version"] = "0.1.0"
    shape(managed=False, pipx=True)
    with pytest.raises(SystemExit) as exc:
        cs._update_wheel(_LAYOUT, reinstall=True)
    assert exc.value.code == 1
    assert "never installs an older version" in capsys.readouterr().out
    assert popen_calls == [] and shadow_calls == []


def test_reinstall_on_plain_pip_hands_a_force_reinstall_command(
    wheel_install, monkeypatch, capsys
) -> None:
    cs, _feed, popen_calls, shadow_calls, shape = wheel_install
    shape(managed=False, pipx=False)
    wheel_url = "https://download.crew.kiro.dev/cli/stable/0.2.0/kirocrew-0.2.0-py3-none-any.whl"
    monkeypatch.setattr(
        "kiro_crew.platform.wheel_engine.fetch_verified_manifest",
        lambda **kw: {"wheel_url": wheel_url, "sha256": "a" * 64},
    )
    with pytest.raises(SystemExit) as exc:
        cs._update_wheel(_LAYOUT, reinstall=True)
    assert exc.value.code == 1
    out = capsys.readouterr().out
    assert f'install --force-reinstall --no-deps "{wheel_url}#sha256={"a" * 64}"' in out
    assert "Reinstall it in place instead" in out
    assert popen_calls == [] and shadow_calls == []


def test_a_plain_pip_upgrade_hint_stays_unforced(monkeypatch) -> None:
    from kiro_crew.platform import update_layout

    monkeypatch.delenv("KIROCREW_CDN_BASE", raising=False)
    monkeypatch.setattr(
        "kiro_crew.platform.wheel_engine.fetch_verified_manifest",
        lambda **kw: {"wheel_url": "https://download.crew.kiro.dev/w.whl", "sha256": "b" * 64},
    )
    hint = update_layout.non_managed_pip_upgrade_command("stable")
    assert hint.command is not None
    assert "--force-reinstall" not in hint.command


def test_cli_wires_the_reinstall_flag() -> None:
    with (
        patch.object(sys, "argv", ["kirocrew", "update", "--reinstall"]),
        patch("kiro_crew.cli._setup_cli_logging"),
        patch("kiro_crew.cli_server._update") as mock_update,
    ):
        from kiro_crew.cli import main

        main()
        mock_update.assert_called_once_with(force=False, release=None, reinstall=True)
