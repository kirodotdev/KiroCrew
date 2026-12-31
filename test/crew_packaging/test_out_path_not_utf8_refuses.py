"""An ``--out`` whose name is not valid UTF-8 ends in the builder's stated refusal.

Python carries an undecodable byte of a POSIX path as a lone surrogate. The build report
records ``bundle_dir`` and is written as UTF-8, and ``plan`` prints the path, so neither can
carry such a name. The contract is a refusal line, exit status 2 and nothing written.
"""

from __future__ import annotations

import os
import pathlib

import pytest

from .test_producer import load_build, make_crew, patch_builder_global

_posix_only = pytest.mark.skipif(
    os.name != "posix",
    reason="the crew bundle builder is POSIX-only; guarded off on platforms without an "
    "atomic no-follow primitive (Windows).",
)

_BAD = "caf\udce9"


class _OsThatSaysWindows:
    """``os`` as the builder sees it, reporting nt, with everything else the genuine module."""

    name = "nt"

    def __getattr__(self, attr):
        return getattr(os, attr)


def _run(mod, verb: str, home: pathlib.Path, out: pathlib.Path) -> int:
    return mod.main([verb, "--crew", "frontdesk", "--source", str(home), "--out", str(out)])


def _home(tmp_path: pathlib.Path) -> pathlib.Path:
    return make_crew(tmp_path / "home", skills={"faq": {"SKILL.md": "# FAQ\nhours"}})


def _beside(root: pathlib.Path) -> list[str]:
    return sorted(p.name for p in root.iterdir())


@_posix_only
@pytest.mark.parametrize("verb", ["plan", "build"])
@pytest.mark.parametrize("where", ["parent", "name"])
def test_an_out_with_an_undecodable_byte_is_refused_and_creates_nothing(
    tmp_path, capsys, verb, where
) -> None:
    mod = load_build()
    home = _home(tmp_path)
    work = tmp_path / "w"
    work.mkdir()
    out = work / _BAD / "bundle" if where == "parent" else work / _BAD

    code = _run(mod, verb, home, out)

    captured = capsys.readouterr()
    assert code == 2, captured.err
    assert "refused:" in captured.err
    assert "is not valid UTF-8" in captured.err
    assert "caf\\udce9" in captured.err
    assert "Traceback" not in captured.err
    assert captured.out == ""
    assert _beside(work) == [], "the refusal left something beside --out"


@_posix_only
def test_build_bundle_refuses_the_same_way_when_called_directly(tmp_path) -> None:
    mod = load_build()
    crew = mod.resolve_crew("frontdesk", _home(tmp_path))
    spec = mod.read_agent_spec(crew)
    work = tmp_path / "w"
    work.mkdir()

    with pytest.raises(mod.ExportRefused, match="is not valid UTF-8"):
        mod.build_bundle(crew, spec, mod.enumerate_all(crew, spec), None, work / _BAD / "bundle")

    assert _beside(work) == []


def test_the_screen_refuses_a_path_holding_a_lone_surrogate_on_every_platform(tmp_path) -> None:
    mod = load_build()

    with pytest.raises(mod.ExportRefused) as caught:
        mod._refuse_unc_out(tmp_path / _BAD / "bundle")

    assert "is not valid UTF-8" in str(caught.value)
    assert "whose name is valid UTF-8" in str(caught.value)
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__ is True


def test_the_refusal_escapes_control_characters_in_the_path(tmp_path) -> None:
    mod = load_build()

    with pytest.raises(mod.ExportRefused) as caught:
        mod._refuse_unc_out(tmp_path / ("evil\n\x1b[31m-" + _BAD))

    text = str(caught.value)
    assert "evil\\n\\x1b[31m-caf\\udce9" in text
    assert "\n" not in text
    assert "\x1b" not in text


def test_a_valid_non_ascii_path_passes_the_screen(tmp_path) -> None:
    mod = load_build()

    assert mod._refuse_unc_out(tmp_path / "bündle" / "café") is None


@_posix_only
@pytest.mark.parametrize("verb", ["plan", "build"])
def test_a_valid_non_ascii_out_still_plans_and_builds(tmp_path, capsys, verb) -> None:
    mod = load_build()
    home = _home(tmp_path)
    out = tmp_path / "bündle" / "café"

    code = _run(mod, verb, home, out)

    captured = capsys.readouterr()
    assert code == 0, captured.err
    if verb == "build":
        assert (out / "manifest.json").is_file()
        assert (out.parent / "café.smc-bundle.json").is_file()
    else:
        assert (out / "curation-plan.json").is_file()


@_posix_only
def test_the_unc_screen_still_refuses_a_unc_path_that_is_valid_utf8(monkeypatch, tmp_path) -> None:
    mod = load_build()
    patch_builder_global(monkeypatch, mod, "os", _OsThatSaysWindows())

    with pytest.raises(mod.ExportRefused, match="UNC"):
        mod._refuse_unc_out(pathlib.Path("\\\\attacker\\share\\bundle"))
