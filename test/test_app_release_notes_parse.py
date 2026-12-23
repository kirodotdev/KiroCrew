"""``contributes.releaseNotes``: the manifest field and the section parser.

Pure checks with no I/O: what a declaration may say, how a changelog splits into
keyed sections, and that the field stays out of the signed manifest.
"""

from __future__ import annotations

import hashlib

import pytest

from kiro_crew.apps.manifest import AppManifest
from kiro_crew.apps.manifest_release_notes import ReleaseNotesConfig
from kiro_crew.apps.release_notes_parse import (
    MAX_BODY_UNITS,
    MAX_HEADING_UNITS,
    MAX_SECTIONS,
    cap_display_name,
    parse_sections,
    section_hash,
)


def _manifest(**contributes: object) -> AppManifest:
    return AppManifest.from_dict(
        {
            "name": "notes-app",
            "version": "1.0.0",
            "displayName": "Notes App",
            "description": "d",
            "contributes": contributes,
        }
    )


# ── the manifest field ────────────────────────────────────────────────────────


@pytest.mark.parametrize("file", ["CHANGELOG.md", "data/CHANGELOG.md", "docs/notes/x.md"])
def test_a_markdown_file_in_the_app_tree_is_declared(file: str) -> None:
    manifest = _manifest(releaseNotes={"file": file})
    assert manifest.validate() == []
    assert manifest.contributes.releaseNotes.declared
    assert manifest.contributes.releaseNotes.file == file


@pytest.mark.parametrize(
    ("value", "fragment"),
    [
        ("CHANGELOG.md", "must be an object"),
        (["CHANGELOG.md"], "must be an object"),
        ({}, "file is required"),
        ({"file": 3}, "file is required"),
        ({"file": ""}, "file is required"),
        ({"file": "CHANGELOG.txt"}, "must name a .md file"),
        ({"file": "CHANGELOG.md", "title": "x"}, "unknown keys: title"),
        ({"file": "a" * 600 + ".md"}, "exceeds"),
    ],
)
def test_a_malformed_block_refuses_the_manifest(value: object, fragment: str) -> None:
    manifest = _manifest(releaseNotes=value)
    errors = manifest.validate()
    assert any(fragment in e for e in errors), errors
    assert not manifest.contributes.releaseNotes.declared


@pytest.mark.parametrize("file", ["../outside.md", "/etc/notes.md", "data/../../x.md"])
def test_a_file_that_leaves_the_app_root_is_refused(file: str) -> None:
    errors = _manifest(releaseNotes={"file": file}).validate()
    assert any("contributes.releaseNotes.file" in e for e in errors), errors


def test_a_file_through_dotdot_is_refused_like_any_other_app_path(tmp_path) -> None:
    # `_app_path_refusal` refuses every `..` segment lexically, even one that would
    # stay inside the root, so this path gets the same answer an agent path gets.
    root = tmp_path / "app"
    (root / "docs").mkdir(parents=True)
    notes = _manifest(releaseNotes={"file": "docs/../CHANGELOG.md"})
    agents = AppManifest.from_dict({**notes.to_dict(), "agents": ["docs/../CHANGELOG.md"]})
    assert any("releaseNotes" in e for e in notes.validate(root))
    assert any("agents path" in e for e in agents.validate(root))


def test_absent_means_not_declared() -> None:
    assert ReleaseNotesConfig.from_value(None) == ReleaseNotesConfig()
    assert not _manifest().contributes.releaseNotes.declared


def test_the_field_is_never_serialized_so_never_signed() -> None:
    plain = _manifest(commands=[{"id": "go", "title": "Go", "prompt": "hi"}])
    with_notes = _manifest(
        commands=[{"id": "go", "title": "Go", "prompt": "hi"}],
        releaseNotes={"file": "CHANGELOG.md"},
    )
    assert "releaseNotes" not in with_notes.contributes.to_dict()
    assert "releaseNotes" not in with_notes.to_dict().get("contributes", {})
    assert with_notes.signing_payload() == plain.signing_payload()
    assert _manifest(releaseNotes={"file": "CHANGELOG.md"}).signing_payload() == (
        _manifest().signing_payload()
    )


# ── sections and keys ─────────────────────────────────────────────────────────


def _keys(text: str, **kwargs: bool) -> list[str]:
    return [s.key for s in parse_sections(text, **kwargs)]


def test_sections_are_split_at_h2_headings_and_preamble_is_ignored() -> None:
    text = "# Changelog\nintro\n\n## 1.2.0\n\n- new\n### Details\nmore\n\n## 1.1.0\n- old\n"
    sections = parse_sections(text)
    assert [(s.key, s.title, s.body) for s in sections] == [
        ("1.2.0", "1.2.0", "- new\n### Details\nmore"),
        ("1.1.0", "1.1.0", "- old"),
    ]


def test_a_heading_inside_a_code_fence_does_not_start_a_section() -> None:
    text = "## A\n```md\n## not a heading\n```\n~~~\n## nor this\n~~~\n## B\nb\n"
    sections = parse_sections(text)
    assert [s.key for s in sections] == ["A", "B"]
    assert "## not a heading" in sections[0].body and "## nor this" in sections[0].body


def test_a_shorter_backtick_run_does_not_close_a_longer_fence() -> None:
    text = "## A\n````md\n## fenced\n```\n## still fenced\n````\n" "## B\nafter\n"
    sections = parse_sections(text)
    assert [s.key for s in sections] == ["A", "B"]
    assert "## still fenced" in sections[0].body


def test_a_tilde_fence_hides_headings() -> None:
    text = "## A\n~~~md\n## fenced\n~~~\n## B\nafter\n"
    sections = parse_sections(text)
    assert [s.key for s in sections] == ["A", "B"]
    assert "## fenced" in sections[0].body


def test_a_closing_fence_with_trailing_text_does_not_close() -> None:
    text = "## A\n```md\n``` trailing text\n## still fenced\n```\n" "## B\nafter\n"
    sections = parse_sections(text)
    assert [s.key for s in sections] == ["A", "B"]
    assert "## still fenced" in sections[0].body


def test_a_heading_is_normalized_into_its_key() -> None:
    decomposed = "Café"
    assert _keys(f"##   {decomposed}   —\tnew  things  \nx\n") == ["Café — new things"]


def test_a_changed_heading_is_exactly_one_new_section() -> None:
    before = _keys("## Fix the login\na\n## Add search\nb\n")
    after = _keys("## Fix the login page\na\n## Add search\nb\n")
    assert set(after) - set(before) == {"Fix the login page"}


def test_unversioned_repeated_headings_keep_every_seen_key_when_one_is_added() -> None:
    def body_key(title: str, body: str) -> str:
        return f"{title}#{hashlib.sha256(body.encode()).hexdigest()[:8]}"

    old = "## [Unreleased] — fix\none\n## [Unreleased] — fix\ntwo\n"
    assert _keys(old) == [body_key("[Unreleased] — fix", "one"), "[Unreleased] — fix"]
    new = "## [Unreleased] — fix\nthree\n" + old
    assert _keys(new)[1:] == _keys(old)
    assert _keys(new)[0] == body_key("[Unreleased] — fix", "three")


def test_identical_earlier_copies_count_as_one_section() -> None:
    text = "## Same\nx\n## Same\nx\n## Same\nlast\n"
    sections = parse_sections(text)
    assert len(sections) == 2
    assert sections[1].key == "Same" and sections[1].body == "last"


def test_the_section_cap_never_changes_a_key() -> None:
    # The only plain-keyed copy of `Dup` sits past the cap; the copy inside keeps its
    # hashed key rather than taking the plain one.
    head = "## Dup\nfirst\n" + "".join(f"## s{i}\nb\n" for i in range(MAX_SECTIONS))
    sections = parse_sections(head + "## Dup\nlast\n")
    assert len(sections) == MAX_SECTIONS
    assert sections[0].key.startswith("Dup#")


def test_a_body_over_the_cap_is_cut_at_a_line_boundary() -> None:
    line = "x" * 1000
    body = "\n".join([line] * 25)
    (section,) = parse_sections("## Big\n" + body + "\n")
    assert section.truncated
    assert len(section.body) <= MAX_BODY_UNITS
    assert section.body.split("\n") == [line] * 19


def test_a_single_line_over_the_cap_is_cut_inside_it() -> None:
    (section,) = parse_sections("## Long\n" + "😀" * MAX_BODY_UNITS + "\n")
    assert section.truncated
    assert len(section.body.encode("utf-16-le")) // 2 == MAX_BODY_UNITS


def test_a_heading_is_cut_to_its_cap_in_utf16_units() -> None:
    (section,) = parse_sections("## " + "😀" * MAX_HEADING_UNITS + "\nx\n")
    assert len(section.title.encode("utf-16-le")) // 2 == MAX_HEADING_UNITS
    assert section.key == section.title


def test_a_cut_short_text_drops_its_incomplete_last_section() -> None:
    text = "## New\nwhole\n## Old\npart"
    assert _keys(text) == ["New", "Old"]
    assert _keys(text, cut_short=True) == ["New"]


def test_display_names_are_capped_with_an_ellipsis() -> None:
    assert cap_display_name("Short") == "Short"
    capped = cap_display_name("n" * 60)
    assert capped == "n" * 39 + "…" and len(capped) == 40


def test_the_seen_token_is_sixteen_hex_characters_of_the_keys_sha256() -> None:
    assert section_hash("1.2.0") == hashlib.sha256(b"1.2.0").hexdigest()[:16]
