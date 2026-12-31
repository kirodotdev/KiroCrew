"""The shared run-time template format: manifest validation and page parity."""

from __future__ import annotations

import json
import re

import pytest

from kiro_crew.dashboard_templates.manifest import (
    ManifestError,
    check_parity,
    load_template,
    parse_manifest,
)


def _raw(**over):
    raw = {
        "id": "goal-board",
        "version": 1,
        "title": "Goal board",
        "description": "What the Bot is driving.",
        "source": "builtin",
        "fields": {
            "credits": {"type": "number", "source": {"fold": "usage", "path": "credits"}},
            "phase": {"type": "string", "source": {"agentic": True}},
        },
    }
    raw.update(over)
    return raw


PAGE = '<div><b data-dashboard-field="credits"></b><i data-dashboard-field="phase"></i></div>'


def test_a_valid_manifest_names_its_folds():
    m = parse_manifest(_raw())
    assert m.folds == {"usage"}
    assert m.fields["phase"].agentic and m.fields["phase"].fold is None


def test_every_problem_is_reported_at_once():
    with pytest.raises(ManifestError) as err:
        parse_manifest(
            _raw(
                id="Bad Id",
                version=0,
                fields={
                    "x": {"type": "date", "source": {"fold": "nope", "path": "a..b"}},
                },
            )
        )
    text = str(err.value)
    for needle in ("id", "version", "date", "nope", "a..b"):
        assert needle in text


@pytest.mark.parametrize(
    "over, needle",
    [
        ({"fields": {"x": {"type": [], "source": {"agentic": True}}}}, "type []"),
        ({"fields": {"x": {"type": "string", "source": {"fold": {}, "path": "a"}}}}, "fold {}"),
        ({"source": ["builtin"]}, "source ['builtin']"),
    ],
)
def test_a_name_that_is_not_a_string_is_refused_like_any_other_bad_value(over, needle):
    """Every ``in`` check hashes its candidate, so a list or object is refused first."""
    with pytest.raises(ManifestError, match=re.escape(needle)):
        parse_manifest(_raw(**over))


def test_an_agentic_source_may_not_also_name_a_fold():
    with pytest.raises(ManifestError, match="agentic source"):
        parse_manifest(
            _raw(fields={"p": {"type": "string", "source": {"agentic": True, "fold": "usage"}}})
        )


def test_parity_refuses_both_directions():
    m = parse_manifest(_raw())
    check_parity(m, PAGE, ())
    with pytest.raises(ManifestError, match="declares 'phase'"):
        check_parity(m, '<div><b data-dashboard-field="credits"></b></div>', ())
    with pytest.raises(ManifestError, match="binds 'extra'"):
        check_parity(m, PAGE.replace("</div>", '<s data-dashboard-field="extra"></s></div>'), ())


def test_a_page_may_carry_a_script(tmp_path):
    (tmp_path / "manifest.json").write_text(json.dumps(_raw()))
    (tmp_path / "template.html").write_text(
        PAGE + "<script>const f = window.kirocrew.fields; void f;</script>"
    )
    manifest, html = load_template(tmp_path)
    assert manifest.id == "goal-board" and "<script>" in html


def test_a_non_utf8_page_is_refused_as_a_manifest_error(tmp_path):
    """So ONE bad directory isolates itself instead of taking the registry down.

    ``UnicodeDecodeError`` is a ``ValueError``, neither ``OSError`` nor
    ``JSONDecodeError``, so unguarded it would 500 the whole registry read.
    """
    (tmp_path / "manifest.json").write_text(json.dumps(_raw()))
    # Windows-1252, which a template edited on a non-UTF-8 host is saved as.
    (tmp_path / "template.html").write_bytes(
        PAGE.encode("utf-8") + "<p>caf\u00e9</p>".encode("cp1252")
    )
    with pytest.raises(ManifestError):
        load_template(tmp_path)


def test_a_non_utf8_manifest_is_refused_as_a_manifest_error(tmp_path):
    """The same for the other of the two files, which is read first."""
    # `ensure_ascii=False`, or json escapes the accent to \\u00e9 and the bytes come
    # out pure ASCII -- identical under both encodings, so the case would prove
    # nothing while passing.
    (tmp_path / "manifest.json").write_bytes(
        json.dumps(_raw(description="caf\u00e9"), ensure_ascii=False).encode("cp1252")
    )
    (tmp_path / "template.html").write_text(PAGE)
    with pytest.raises(ManifestError):
        load_template(tmp_path)


_UTF8_BOM = b"\xef\xbb\xbf"


def test_an_operator_page_whose_manifest_has_a_utf8_bom_is_listed(tmp_path):
    """Windows editors save UTF-8 "with BOM"; the one leading mark is not content."""
    from kiro_crew.dashboard_templates.catalog import USER_SOURCE, _scan

    page = tmp_path / "goal-board"
    page.mkdir()
    (page / "template.html").write_text(PAGE)
    manifest = json.dumps(_raw(source="user")).encode("utf-8")
    (page / "manifest.json").write_bytes(_UTF8_BOM + manifest)
    entries, problems = _scan(tmp_path, USER_SOURCE)
    assert problems == [] and [e.id for e in entries] == ["goal-board"]

    (page / "manifest.json").write_bytes(_UTF8_BOM + b"{not json")
    entries, problems = _scan(tmp_path, USER_SOURCE)
    assert entries == [] and [name for name, _ in problems] == ["goal-board"]


def test_the_manifest_an_instance_copies_reads_past_a_utf8_bom(tmp_path):
    """Preview and adopt re-read the file, so a page the catalog lists must read there too."""
    from kiro_crew.dashboard_templates.catalog import CatalogEntry
    from kiro_crew.dashboard_templates.instance import InstanceRefused, _manifest_json

    raw = _raw(source="user")
    (tmp_path / "manifest.json").write_bytes(_UTF8_BOM + json.dumps(raw).encode("utf-8"))
    entry = CatalogEntry(manifest=parse_manifest(raw), html=PAGE, directory=tmp_path, origin="user")
    try:
        copied = _manifest_json(entry)
    except InstanceRefused as exc:
        pytest.fail(f"preview and adopt refuse a page the catalog lists: {exc}")
    assert copied == raw


def test_a_trailing_newline_cannot_pass_an_id_a_field_or_a_path():
    """``\\Z``, not ``$``: Python's ``$`` also matches before a trailing newline.

    ``"report\\n"`` would make a directory and registry key that looks like ``report``.
    Ids, field names and paths are all checked.
    """
    from kiro_crew.dashboard_templates.manifest import _FIELD, _ID, _PATH

    for pattern, good in ((_ID, "report"), (_FIELD, "items"), (_PATH, "conductor.slot")):
        assert pattern.match(good), f"{pattern.pattern} refuses the valid {good!r}"
        assert not pattern.match(good + "\n"), (
            f"{pattern.pattern} accepts {good + chr(10)!r}, so a trailing newline "
            "rides through as part of the name"
        )


def test_a_manifest_id_with_a_trailing_newline_is_refused():
    """Through the real entry point, so the pattern is reached the way an import is."""
    with pytest.raises(ManifestError, match="must match"):
        parse_manifest(_raw(id="goal-board\n"))


# Every value a refusal quotes from a template, a page or a record is bounded

_LONG = "x" * 300_000
#: Far above one bounded line (80 characters quoted plus the sentence around it)
#: and far below the 300,000-character value it quotes.
_LINE_CAP = 600


def _all_bounded(problems):
    return all(len(line) < _LINE_CAP for line in problems)


def test_a_300000_character_binding_gives_a_bounded_parity_problem():
    m = parse_manifest(_raw())
    page = PAGE.replace("</div>", f'<s data-dashboard-field="{_LONG}"></s></div>')

    with pytest.raises(ManifestError) as info:
        check_parity(m, page, ())

    assert _all_bounded(info.value.problems), [len(p) for p in info.value.problems]
    assert "cut from 300000 characters" in str(info.value)


def test_a_300000_character_binding_is_bounded_in_the_catalog(tmp_path):
    from kiro_crew.dashboard_templates import catalog

    page = tmp_path / "goal-board"
    page.mkdir()
    (page / "manifest.json").write_text(json.dumps(_raw(source="user")))
    (page / "template.html").write_text(
        PAGE.replace("</div>", f'<s data-dashboard-field="{_LONG}"></s></div>')
    )

    entries, problems = catalog._scan(tmp_path, catalog.USER_SOURCE)

    assert entries == [] and problems
    assert all(len(why) < _LINE_CAP * 2 for _name, why in problems), [len(w) for _n, w in problems]


@pytest.mark.parametrize(
    "over",
    [
        {"id": _LONG},
        {"version": _LONG},
        {"source": _LONG},
        {"fields": {"phase": {"type": _LONG, "source": {"agentic": True}}}},
        {"fields": {"credits": {"type": "number", "source": {"fold": _LONG, "path": "a"}}}},
        {
            "fields": {
                "credits": {"type": "number", "source": {"fold": "usage", "path": _LONG + "!"}}
            }
        },
        {
            "fields": {
                "phase": {
                    "type": "object",
                    "properties": {_LONG: {"type": "string"}},
                    "source": {"agentic": True},
                }
            }
        },
        {"fields": {_LONG: {"type": "number", "source": {"agentic": True}}}},
    ],
    ids=["id", "version", "source", "type", "fold", "path", "property", "field-name"],
)
def test_a_300000_character_manifest_value_gives_bounded_problems(over):
    with pytest.raises(ManifestError) as info:
        parse_manifest(_raw(**over))

    assert _all_bounded(info.value.problems), [len(p) for p in info.value.problems]


def test_a_manifest_with_many_bad_entries_keeps_a_bounded_refusal():
    from kiro_crew.dashboard_templates.shown import PROBLEMS_SHOWN

    props = {f"bad key {i}": {"type": "string"} for i in range(10_000)}
    with pytest.raises(ManifestError) as info:
        parse_manifest(
            _raw(
                fields={
                    "phase": {"type": "object", "properties": props, "source": {"agentic": True}}
                }
            )
        )

    assert len(info.value.problems) == PROBLEMS_SHOWN + 1
    assert info.value.problems[-1] == f"and {10_000 - PROBLEMS_SHOWN} more problems"


def test_a_300000_character_tag_gives_a_bounded_page_refusal():
    m = parse_manifest(_raw())

    with pytest.raises(ManifestError) as info:
        check_parity(m, PAGE + f"</{_LONG}>", ())

    assert len(str(info.value)) < _LINE_CAP * 2, len(str(info.value))
    assert "cut from 300000 characters" in str(info.value)


def test_a_record_value_is_quoted_bounded():
    from kiro_crew.dashboard_templates.shown import shown

    assert shown("goal-board") == "'goal-board'"
    assert len(shown(_LONG)) < 200 and shown(_LONG).endswith("(cut from 300000 characters)")
    assert len(shown([_LONG])) < 200
