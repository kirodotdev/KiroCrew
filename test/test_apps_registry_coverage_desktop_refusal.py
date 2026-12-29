"""The desktop build refusal for a ``pyproject.toml`` or ``setup.py`` names the file.

On the desktop app's bundled interpreter, either file at the top of the app
directory refuses a registry install, because the build would install the app into
that interpreter. These cases pin what the refusal tells the person installing: the
files it matched and the way past it, on the build pass and on the final pass after
the build and ``setup.onInstall``.
"""

from __future__ import annotations

import pytest
from apps_registry_coverage_helpers import _explicit_registry_execution_admission  # noqa: F401
from apps_registry_coverage_helpers import bundled_interpreter_fixture  # noqa: F401
from apps_registry_coverage_helpers import _fake_sandbox, _FakeProc

from kiro_crew.apps import registry
from kiro_crew.apps.manifest import AppManifest

#: Each case's root files, then the refusal's names for them joined by "and" and by "or".
_PACKAGING_FILES = [
    (["setup.py"], "setup.py", "setup.py"),
    (["pyproject.toml"], "pyproject.toml", "pyproject.toml"),
    (["setup.py", "pyproject.toml"], "pyproject.toml and setup.py", "pyproject.toml or setup.py"),
]
_PACKAGING_IDS = ["setup.py", "pyproject.toml", "both"]


def _final_refusal(named: str, either: str) -> str:
    """The final pass's refusal, spelled out."""
    return (
        "When this app's build and its setup.onInstall script, if it has one, had run, the top "
        f"of its app directory had {named} and no package.json. That layout selects the build "
        "step that installs the app as a Python package into Kiro Crew's own interpreter, and "
        "the layout before they ran did not. In Kiro Crew's desktop build that interpreter is "
        "inside the signed application bundle and cannot be installed into. If the app does not "
        f"need that build step, change whichever of them wrote {named} or removed package.json, "
        f"so that when they finish the top of the app directory has no {either}, or keeps its "
        "package.json."
    )


class TestDesktopPackagingRefusal:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "present, named", [case[:2] for case in _PACKAGING_FILES], ids=_PACKAGING_IDS
    )
    async def test_the_packaging_file_refusal_names_the_file_and_the_way_out(
        self, tmp_path, monkeypatch, bundled_interpreter, present, named
    ):
        """The refusal names every root file that makes the build install the app into
        the gateway's interpreter, and how to install without that step. An empty
        ``setup.py`` kept for another build system is refused like a real one, so the
        author has to learn from the message which file to move."""
        for name in present:
            (tmp_path / name).write_text("", encoding="utf-8")
        spawned = _fake_sandbox(monkeypatch, [_FakeProc(returncode=0)])
        log: list[str] = []
        manifest = AppManifest.from_dict({"name": "demo"})
        result = await registry._run_app_build(
            tmp_path, "demo", log, manifest=manifest, self_managed=False
        )
        assert result["ok"] is False
        assert result["code"] == registry.DESKTOP_BUILD_STEP_UNSUPPORTED
        assert result["error"] == (
            f"This app has {named} at the top of its app directory, so installing it would "
            "build the app as a Python package and install that package into Kiro Crew's own "
            "interpreter. In Kiro Crew's desktop build that interpreter is inside the signed "
            "application bundle and cannot be installed into. If the app does not need that "
            f"build step, move {named} out of the top of the app directory, or put the app in "
            "a folder of its own and point the subdirectory field of the app's registry entry "
            "at that folder."
        )
        assert log == [f"Refusing install: {result['error']}"]
        assert spawned == []

    @pytest.mark.asyncio
    async def test_a_packaging_file_below_the_top_of_the_app_directory_is_no_build_step(
        self, tmp_path, monkeypatch, bundled_interpreter
    ):
        """Only a ROOT ``setup.py`` or ``pyproject.toml`` selects ``pip install .``, so a
        file moved into a subfolder, as the refusal advises, does not refuse the install."""
        (tmp_path / "packaging").mkdir()
        (tmp_path / "packaging" / "setup.py").write_text("", encoding="utf-8")
        spawned = _fake_sandbox(monkeypatch, [_FakeProc(returncode=0)])
        log: list[str] = []
        manifest = AppManifest.from_dict({"name": "demo"})
        result = await registry._run_app_build(
            tmp_path, "demo", log, manifest=manifest, self_managed=False
        )
        assert result == {"ok": True}
        assert spawned == []
        assert "No build step detected — using source as-is" in log

    @pytest.mark.parametrize("present, named, either", _PACKAGING_FILES, ids=_PACKAGING_IDS)
    def test_the_final_pass_names_the_change_and_both_layouts_that_pass(
        self, tmp_path, bundled_interpreter, present, named, either
    ):
        """The final pass meets a root ``pyproject.toml`` or ``setup.py`` only after the
        build or ``setup.onInstall`` changed a layout the build pass let through, so the
        refusal says what the steps left, and names both layouts that pass: no such file,
        or the ``package.json`` kept."""
        for name in present:
            (tmp_path / name).write_text("", encoding="utf-8")
        manifest = AppManifest.from_dict({"name": "demo", "setup": {"onInstall": "true"}})
        refusal = registry._desktop_build_refusal(
            tmp_path, manifest, self_managed=False, final=True
        )
        assert refusal == _final_refusal(named, either)

    def test_a_package_json_removed_after_the_build_pass_gets_the_final_refusal(
        self, tmp_path, bundled_interpreter
    ):
        """A ``package.json`` beside a ``setup.py`` selects the JavaScript build, so the
        build pass lets the checkout through. Once a step removes the ``package.json``,
        the final pass refuses the checkout, with the same refusal as for a file a step
        wrote."""
        (tmp_path / "package.json").write_text("{}", encoding="utf-8")
        (tmp_path / "setup.py").write_text("", encoding="utf-8")
        manifest = AppManifest.from_dict(
            {"name": "demo", "setup": {"onInstall": "rm package.json"}}
        )
        assert (
            registry._desktop_build_refusal(tmp_path, manifest, self_managed=False, final=False)
            == ""
        )
        (tmp_path / "package.json").unlink()
        refusal = registry._desktop_build_refusal(
            tmp_path, manifest, self_managed=False, final=True
        )
        assert refusal == _final_refusal("setup.py", "setup.py")
