"""Text whose edit spans can overlap is rewritten in one place.

The markdown image scan reports a reference written inside another's title as
well as the outer one, so the spans a caller rewrites can nest. Rewriting them
one after another cuts the later one at offsets the earlier rewrite moved, and
the text keeps a piece of a replacement or loses the words after the reference.
:func:`kiro_crew.span_rewrite.rewrite_spans` applies every edit at its offsets
in the text as given. The census below holds every reader of the scan to it.
"""

from __future__ import annotations

import ast

import pytest
from source_corpus import parsed_candidates, src_root

#: The shared markdown image scan's entry points: every span a caller can rewrite
#: over comes from one of these. Bare paths are out of scope: ``re.finditer``
#: spans never overlap.
_SCANNERS = ("iter_local_refs", "iter_image_destinations", "protected_ref_spans")
_HELPER = "rewrite_spans"

#: Readers of the scan that rewrite no text over its spans, each with the reason
#: an overlapping span cannot spoil what it returns.
_READERS = {
    "dashboard/chat_history_search.py::row_images": "collects each reference's own path",
    "dashboard/chat_history_search.py::row_videos": "collects each reference's own path",
    "dashboard/chat_history_search.py::_ref_alts": "collects each reference's own alt text",
    "dashboard/chat_turn/recipient.py::_cross_surface_images": "asks whether any reference exists",
    "discord/renderer.py::DiscordRenderer._rotate_on_length": "reads whether spans exist and where the first starts",
    "discord/renderer.py::DiscordRenderer._flush_thinking": "asks whether any span exists",
    "discord/renderer_text.py::_transform_buries_refs": "compares span counts",
    "telegram/renderer.py::TelegramRenderer._rotate_on_length": "reads where the first span starts",
    "acp/prompt_blocks.py::_wrapped_destinations": "keeps no wrap that starts inside one already kept",
    "image_artifacts.py::register_images": "registers each reference's own path",
    "image_refs.py::mask_literal_spans": "masks characters span by span, which overlap cannot move",
    "messaging/outbound_files.py::iter_local_refs": "is the scan",
    "messaging/outbound_files.py::protected_ref_spans": "returns the spans in order for the readers above",
    "messaging/outbound_files.py::extract_local_refs": "cuts through _apply_cuts, which joins overlapping cuts",
    "messaging/outbound_files.py::hide_local_refs": "cuts through _apply_cuts, which joins overlapping cuts",
    "messaging/outbound_files.py::hide_complete_local_refs": "cuts through _apply_cuts, which joins overlapping cuts",
    "messaging/part_local_refs.py::hide_part_local_refs": "asks whether any destination failed to walk",
    "whatsapp/turn_renderer.py::_image_cut_start": "reads where the run of spans reaching the end starts",
}


@pytest.mark.parametrize(
    "edits,expected",
    [
        pytest.param([(2, 8, "X"), (4, 6, "Y")], "abXij", id="contained"),
        pytest.param([(2, 6, "X"), (4, 8, "Y")], "abXij", id="sharing-part"),
        pytest.param([(4, 6, "Y"), (2, 4, "X")], "abXYghij", id="touching"),
        pytest.param([(1, 9, "X"), (2, 7, "Y"), (3, 5, "Z"), (9, 10, "W")], "aXW", id="chain"),
        pytest.param([(6, 8, "Y"), (0, 2, "X")], "XcdefYij", id="unsorted"),
        pytest.param([(2, 6, "X"), (2, 8, "Y")], "abYij", id="same-start-longest-wins"),
    ],
)
def test_each_run_of_overlapping_spans_takes_its_first_replacement(edits, expected):
    from kiro_crew.span_rewrite import rewrite_spans

    assert rewrite_spans("abcdefghij", edits) == expected


def test_text_with_no_edit_comes_back_as_itself():
    from kiro_crew.span_rewrite import rewrite_spans

    text = "abc"

    assert rewrite_spans(text, []) is text


def _scanner_readers(tree: ast.Module) -> dict[str, set[str]]:
    """Each enclosing function that names a scanner, with the names it calls.

    A scanner counts wherever its name is read (a call, or a callable handed to
    ``asyncio.to_thread``), never in an import. Module-level code is ``<module>``.
    """
    readers: dict[str, set[str]] = {}

    def called(node: ast.AST) -> set[str]:
        names = set()
        for inner in ast.walk(node):
            if isinstance(inner, ast.Call):
                func = inner.func
                if isinstance(func, ast.Name):
                    names.add(func.id)
                elif isinstance(func, ast.Attribute):
                    names.add(func.attr)
        return names

    def visit(node: ast.AST, scope: list[str], owner: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                visit(child, [*scope, child.name], child)
                continue
            if isinstance(child, ast.ClassDef):
                visit(child, [*scope, child.name], owner)
                continue
            if isinstance(child, (ast.Import, ast.ImportFrom)):
                continue
            name = None
            if isinstance(child, ast.Name):
                name = child.id
            elif isinstance(child, ast.Attribute):
                name = child.attr
            if name in _SCANNERS:
                readers.setdefault(".".join(scope) or "<module>", called(owner))
            visit(child, scope, owner)

    visit(tree, [], tree)
    return readers


def _census() -> dict[str, set[str]]:
    root = src_root()
    census = {}
    for path, _text, tree in parsed_candidates(require_any=_SCANNERS, skip_syntax_errors=False):
        module = path.relative_to(root).as_posix()
        for qualname, calls in _scanner_readers(tree).items():
            census[f"{module}::{qualname}"] = calls
    return census


def test_every_reader_of_the_image_scan_rewrites_through_the_one_helper():
    census = _census()

    bypassing = sorted(
        site for site, calls in census.items() if _HELPER not in calls and site not in _READERS
    )
    stale = sorted(site for site in _READERS if site not in census)

    assert not bypassing, (
        f"{bypassing} read the markdown image scan and rewrite without {_HELPER}: rewrite "
        f"through it, or list the site in _READERS with why overlapping spans cannot spoil it"
    )
    assert not stale, f"{stale} do not read the scan; drop them from _READERS"


def test_the_census_flags_a_rewrite_that_bypasses_the_helper():
    planted = ast.parse(
        "def bypass(text):\n"
        "    for ref in reversed(iter_local_refs(text)):\n"
        "        text = text[: ref.start] + text[ref.end :]\n"
        "    return text\n"
        "def through(text):\n"
        "    return rewrite_spans(text, [(r.start, r.end, '') for r in iter_local_refs(text)])\n"
        "class Renderer:\n"
        "    async def hold(self, raw):\n"
        "        return await asyncio.to_thread(protected_ref_spans, raw)\n"
    )

    readers = _scanner_readers(planted)

    assert set(readers) == {"bypass", "through", "Renderer.hold"}
    assert _HELPER not in readers["bypass"]
    assert _HELPER in readers["through"]
