"""The plain-pip upgrade hint in an environment with no pip (a ``uv venv``)."""

from __future__ import annotations

from unittest.mock import patch


class TestNoPipUpgradeHint:
    """With no ``pip`` module the hint names uv, with the same pinned wheel."""

    def _payload_for(self, channel: str, version: str):
        wheel = (
            f"https://download.crew.kiro.dev/cli/{channel}/{version}/"
            f"kirocrew-{version}-py3-none-any.whl"
        )
        return {
            "schema": "kirocrew-cli-artifact-manifest-v1",
            "channel": channel,
            "version": version,
            "wheel_url": wheel,
            "sha256": "b" * 64,
        }

    def _hint_without_pip(self, monkeypatch, os_name: str, uv: str | None):
        """The pinned hint as an interpreter with no ``pip`` module sees it,
        with ``resolve_uv`` answering *uv*."""
        import importlib.util

        from kiro_crew import env
        from kiro_crew.platform import update_layout

        real_find_spec = importlib.util.find_spec

        def _no_pip(name, *args, **kwargs):
            if name == "pip":
                return None
            return real_find_spec(name, *args, **kwargs)

        monkeypatch.setattr(importlib.util, "find_spec", _no_pip)
        monkeypatch.setattr(env, "resolve_uv", lambda: uv)
        monkeypatch.setattr(update_layout.os, "name", os_name)
        monkeypatch.setattr(update_layout.sys, "executable", "/home/O'Brien/venv/bin/python")
        with (
            patch(
                "kiro_crew.platform.update_layout.cdn_bases",
                return_value=("https://updates.crew.kiro.dev", "https://download.crew.kiro.dev"),
            ),
            patch(
                "kiro_crew.platform.wheel_engine.fetch_verified_manifest",
                return_value=self._payload_for("stable", "9.9.9"),
            ),
        ):
            return update_layout.non_managed_pip_upgrade_command("stable")

    _PINNED = (
        '"https://download.crew.kiro.dev/cli/stable/9.9.9/'
        "kirocrew-9.9.9-py3-none-any.whl#sha256=" + "b" * 64 + '"'
    )

    def test_a_venv_without_pip_gets_uv_with_the_same_pinned_wheel(self, monkeypatch) -> None:
        """RED-THEN-GREEN. A venv made by `uv venv` has no pip, so
        `<python> -m pip install` exits "No module named pip". The hint names
        `<uv> pip install --python <this python>` there, with the same signed
        URL and #sha256 pin, so the hash is still verified and no index is asked
        for kirocrew. uv is the absolute path resolve_uv finds, so a shell with
        no uv on PATH can still run it."""
        hint = self._hint_without_pip(monkeypatch, "posix", "/home/O'Brien/venv/bin/uv")
        assert hint.command == (
            "'/home/O'\"'\"'Brien/venv/bin/uv' pip install "
            "--python '/home/O'\"'\"'Brien/venv/bin/python' " + self._PINNED
        )
        assert "-m pip" not in hint.command

    def test_a_windows_venv_without_pip_gets_a_powershell_uv_command(self, monkeypatch) -> None:
        """RED-THEN-GREEN. The Windows spelling quotes both paths for
        PowerShell and runs the quoted uv path with the call operator."""
        hint = self._hint_without_pip(monkeypatch, "nt", "/home/O'Brien/venv/Scripts/uv.exe")
        assert hint.command == (
            "& '/home/O''Brien/venv/Scripts/uv.exe' pip install "
            "--python '/home/O''Brien/venv/bin/python' " + self._PINNED
        )

    def test_with_no_uv_found_the_command_names_a_bare_uv(self, monkeypatch) -> None:
        """RED-THEN-GREEN. With no uv in the venv or on PATH the step still
        names uv, the tool that made this venv, rather than the pip that
        cannot run here."""
        hint = self._hint_without_pip(monkeypatch, "posix", None)
        assert hint.command == (
            "uv pip install --python '/home/O'\"'\"'Brien/venv/bin/python' " + self._PINNED
        )
