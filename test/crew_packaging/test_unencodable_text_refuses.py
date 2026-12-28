"""A name or spec text that is not valid UTF-8 ends in the builder's stated refusal.

A POSIX file name is bytes, and Python carries an undecodable byte as a lone surrogate; a JSON
spec can carry half of a surrogate pair as an escape. Either string reaches ``.encode("utf-8")``
and ends as a ``UnicodeEncodeError`` traceback that names no file and no field. The contract is
a refusal line and exit status 2, with nothing written.
"""

from __future__ import annotations

import json
import os
import pathlib

import pytest

from .test_producer import load_build, make_crew, sign_plan

_posix_only = pytest.mark.skipif(
    os.name != "posix",
    reason="the crew bundle builder is POSIX-only; guarded off on platforms without an "
    "atomic no-follow primitive (Windows).",
)

_BAD = "caf\udce9.md"


def _run(mod, verb: str, home: pathlib.Path, out: pathlib.Path, allow=None) -> int:
    argv = [verb, "--crew", "frontdesk", "--source", str(home), "--out", str(out)]
    if allow is not None:
        argv += ["--allow", str(allow)]
    return mod.main(argv)


def _beside(out: pathlib.Path) -> list[str]:
    return sorted(p.name for p in out.parent.iterdir()) if out.parent.is_dir() else []


def _bytes_named(path: pathlib.Path, rel: bytes, *, directory: bool) -> None:
    """Create ``rel`` (raw bytes) under ``path``; skip where the filesystem refuses the name."""
    full = os.fsencode(str(path)) + b"/" + rel
    try:
        if directory:
            os.makedirs(full, exist_ok=True)
        else:
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "wb") as fh:
                fh.write(b"# text\n")
    except OSError as exc:
        pytest.skip(f"this filesystem refuses a name that is not valid UTF-8: {exc}")


def _assert_refused(code: int, capsys, out: pathlib.Path, needle: str) -> None:
    captured = capsys.readouterr()
    assert code == 2, captured.err
    assert "refused:" in captured.err
    assert needle in captured.err
    assert "Traceback" not in captured.err
    assert _beside(out) == [], "the refusal left something beside --out"


@_posix_only
@pytest.mark.parametrize("verb", ["plan", "build"])
def test_a_bytes_named_file_inside_a_skill_is_refused(tmp_path, capsys, verb) -> None:
    mod = load_build()
    home = make_crew(tmp_path / "home", skills={"faq": {"SKILL.md": "# FAQ\n"}})
    _bytes_named(home / "skills" / "faq", b"caf\xe9.md", directory=False)
    out = tmp_path / "w" / "bundle"

    code = _run(mod, verb, home, out)

    _assert_refused(code, capsys, out, "caf\\udce9.md' under")


@_posix_only
@pytest.mark.parametrize("verb", ["plan", "build"])
def test_a_bytes_named_skill_folder_at_the_skills_root_is_refused(tmp_path, capsys, verb) -> None:
    mod = load_build()
    home = make_crew(tmp_path / "home", skills={"faq": {"SKILL.md": "# FAQ\n"}})
    _bytes_named(home / "skills", b"caf\xe9/SKILL.md", directory=False)
    out = tmp_path / "w" / "bundle"

    code = _run(mod, verb, home, out)

    _assert_refused(code, capsys, out, "caf\\udce9/SKILL.md")


@_posix_only
@pytest.mark.parametrize("verb", ["plan", "build"])
def test_a_name_the_filesystem_cannot_hold_is_refused_when_forced(
    tmp_path, capsys, monkeypatch, verb
) -> None:
    """Forces the listing to show an undecodable name, so the path runs on every filesystem."""
    mod = load_build()
    home = make_crew(tmp_path / "home", skills={"faq": {"SKILL.md": "# FAQ\n"}})
    skill_dir = str(home / "skills" / "faq")
    real_scandir = os.scandir

    class _Entry:
        name = _BAD
        path = skill_dir + "/" + _BAD

        def is_dir(self, follow_symlinks: bool = True) -> bool:
            return False

    def fake_scandir(target):
        if not isinstance(target, (str, os.PathLike)) or os.fspath(target) != skill_dir:
            return real_scandir(target)
        return [*real_scandir(target), _Entry()]

    monkeypatch.setattr(os, "scandir", fake_scandir)
    out = tmp_path / "w" / "bundle"

    code = _run(mod, verb, home, out)

    _assert_refused(code, capsys, out, "caf\\udce9.md' under")


@_posix_only
@pytest.mark.parametrize("verb", ["plan", "build"])
def test_the_refusal_shows_a_valid_non_ascii_folder_as_it_is(tmp_path, capsys, verb) -> None:
    """Only the undecodable byte is escaped: a valid non-ASCII folder on the way stays readable."""
    mod = load_build()
    home = make_crew(tmp_path / "höme", skills={"faq": {"SKILL.md": "# FAQ\n"}})
    _bytes_named(home / "skills" / "faq", b"caf\xe9.md", directory=False)
    out = tmp_path / "w" / "bundle"

    code = _run(mod, verb, home, out)

    captured = capsys.readouterr()
    assert code == 2, captured.err
    assert "refused:" in captured.err and "Traceback" not in captured.err
    assert "caf\\udce9.md' under" in captured.err
    assert "höme" in captured.err
    assert _beside(out) == [], "the refusal left something beside --out"


@_posix_only
@pytest.mark.parametrize("verb", ["plan", "build"])
def test_the_refusal_escapes_control_characters_in_the_name(tmp_path, capsys, verb) -> None:
    """A name cannot add a line or a terminal sequence to the refusal."""
    mod = load_build()
    home = make_crew(tmp_path / "home", skills={"faq": {"SKILL.md": "# FAQ\n"}})
    _bytes_named(home / "skills" / "faq", b"evil\n\x1b[31m-\xe9.md", directory=False)
    out = tmp_path / "w" / "bundle"

    code = _run(mod, verb, home, out)

    captured = capsys.readouterr()
    assert code == 2, captured.err
    assert "evil\\n\\x1b[31m-\\udce9.md" in captured.err
    assert "evil\n" not in captured.err
    assert "\x1b" not in captured.err
    assert _beside(out) == [], "the refusal left something beside --out"


@_posix_only
def test_a_leftover_staging_tree_holding_such_a_name_is_still_purged(tmp_path) -> None:
    """A leftover staging tree is deleted, not read into a bundle: its names are not judged."""
    mod = load_build()
    home = make_crew(tmp_path / "home", skills={"faq": {"SKILL.md": "# FAQ\n"}})
    work = tmp_path / "w"
    work.mkdir()
    crew = mod.resolve_crew("frontdesk", home)
    spec = mod.read_agent_spec(crew)
    plan_path = sign_plan(mod, crew, spec, work, select={"skills": {"faq"}})
    (work / "bundle.staging").mkdir()
    mod._write_marker_exclusive(work / "bundle.staging.owned", ours=True)
    _bytes_named(work / "bundle.staging" / "skills", b"caf\xe9.md", directory=False)

    assert _run(mod, "build", home, work / "bundle", allow=plan_path) == 0

    assert (work / "bundle" / "manifest.json").is_file()
    assert not (work / "bundle.staging").exists()
    assert not (work / "bundle.staging.owned").exists()


@_posix_only
def test_a_stray_bytes_named_folder_with_no_skill_in_it_is_still_ignored(tmp_path, capsys) -> None:
    """Only a name that reaches the result is refused: a folder holding no skill is not read."""
    mod = load_build()
    home = make_crew(tmp_path / "home", skills={"faq": {"SKILL.md": "# FAQ\n"}})
    _bytes_named(home / "skills", b"caf\xe9", directory=True)
    out = tmp_path / "w" / "bundle"

    assert _run(mod, "plan", home, out) == 0
    assert (out / mod.PLAN_FILENAME).is_file()


@_posix_only
@pytest.mark.parametrize("name", ["café.md", "note-\U0001f600.md"])
def test_an_ordinary_non_ascii_name_still_builds(tmp_path, name) -> None:
    mod = load_build()
    home = make_crew(tmp_path / "home", skills={"faq": {"SKILL.md": "# FAQ\n", name: "# text\n"}})
    work = tmp_path / "w"
    work.mkdir()
    crew = mod.resolve_crew("frontdesk", home)
    spec = mod.read_agent_spec(crew)
    plan_path = sign_plan(mod, crew, spec, work, select={"skills": {"faq"}})

    assert _run(mod, "build", home, work / "bundle", allow=plan_path) == 0
    assert (work / "bundle" / "skills" / "faq" / name).is_file()


_SPECS = {
    "description": r'{"name": "frontdesk", "prompt": "You are the front desk.", '
    r'"description": "Front desk \ud83d"}',
    "mcp-args": r'{"name": "frontdesk", "prompt": "You are the front desk.", '
    r'"mcpServers": {"docs": {"command": "docs-mcp", "args": ["--label", "\ud83d"]}}}',
    "prompt-ref": r'{"name": "frontdesk", "prompt": "file://per\ud83dsona.md"}',
}


def _spec_home(root: pathlib.Path, text: str) -> pathlib.Path:
    home = make_crew(root, skills={"faq": {"SKILL.md": "# FAQ\n"}})
    (home / "agents" / "frontdesk.json").write_text(text, encoding="ascii")
    (home / "agents" / "persona.md").write_text("You are the front desk.\n", encoding="utf-8")
    return home


@_posix_only
@pytest.mark.parametrize("verb", ["plan", "build"])
@pytest.mark.parametrize("field", sorted(_SPECS))
def test_a_spec_with_an_unpaired_surrogate_escape_is_refused_at_read(
    tmp_path, capsys, verb, field
) -> None:
    mod = load_build()
    home = _spec_home(tmp_path / "home", _SPECS[field])
    out = tmp_path / "w" / "bundle"

    code = _run(mod, verb, home, out)

    _assert_refused(code, capsys, out, "unpaired surrogate")


@_posix_only
def test_the_spec_refusal_names_the_spec_file(tmp_path, capsys) -> None:
    mod = load_build()
    home = _spec_home(tmp_path / "home", _SPECS["description"])

    code = _run(mod, "plan", home, tmp_path / "w" / "bundle")

    err = capsys.readouterr().err
    assert code == 2
    assert str(home / "agents" / "frontdesk.json") in err


@_posix_only
def test_a_spec_with_a_whole_surrogate_pair_builds(tmp_path) -> None:
    mod = load_build()
    text = json.dumps(
        {"name": "frontdesk", "prompt": "You are the front desk.", "description": "Hi \U0001f600"}
    )
    assert "\\ud83d\\ude00" in text
    home = _spec_home(tmp_path / "home", text)
    work = tmp_path / "w"
    work.mkdir()
    crew = mod.resolve_crew("frontdesk", home)
    spec = mod.read_agent_spec(crew)
    assert spec["description"] == "Hi \U0001f600"
    plan_path = sign_plan(mod, crew, spec, work, select={"skills": {"faq"}})

    assert _run(mod, "plan", home, tmp_path / "w2" / "bundle") == 0
    assert _run(mod, "build", home, work / "bundle", allow=plan_path) == 0
    assert (work / "bundle" / "manifest.json").is_file()
