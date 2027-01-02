"""Every path product code writes into a markdown image destination goes through the encoder.

A picture is named by the destination of ``![alt](dest)``, and a bare destination cannot
carry every path: it ends at a space, a lone ``(`` or ``)`` breaks it, and a CommonMark
reader drops a backslash that comes before punctuation, as in the ``\\.kiro`` of a Windows
data home. So a screenshot under ``D:\\shared files`` or in a folder named ``shots(1``
is written as markup no reader resolves to the file.
``chat_attachments._encode_destination`` wraps such a path in ``<...>`` and writes a
Windows path with ``/``, so this test fails on an f-string field that fills an image
destination with anything but an ``_encode_destination`` call, and on a ``%`` or
``str.format`` field in one. Every product file is parsed, because adjacent literals can
spell ``![`` that the source text never holds. The scan cannot see a destination built by
concatenation or across functions, or one whose alt text holds a ``[``.
"""

from __future__ import annotations

import ast
import functools
import re
from pathlib import PurePath

import file_facts
import pytest
import source_corpus

pytestmark = pytest.mark.xdist_group(name="tree_scan_test_image_destination_writer_sites")

#: A ``%`` or ``str.format`` field that opens the destination of a markdown image.
_TEMPLATE_DESTINATION = re.compile(r"!\[[^\]\n]*\]\(<?(?:%(?:\(\w+\))?s|\{[^{}]*\})")


def _call_name(node: ast.AST) -> str:
    if not isinstance(node, ast.Call):
        return ""
    func = node.func
    return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")


def _image_destination_fields(joined: ast.JoinedStr) -> list[ast.FormattedValue]:
    """The fields of *joined* that open an image destination, right after ``](`` or ``](<``."""
    fields = []
    literal = ""
    for part in joined.values:
        if isinstance(part, ast.Constant):
            literal += str(part.value)
            continue
        before = literal.removesuffix("<")
        if before.endswith("]("):
            label_start = before.rfind("[", 0, -2)
            if label_start > 0 and before[label_start - 1] == "!":
                fields.append(part)
        literal += "\0"
    return fields


@file_facts.per_text
def _destination_writers(source: str) -> tuple[set[str], set[str]]:
    """``(raw, encoded)``: the source of what fills each image destination in *source*."""
    raw: set[str] = set()
    encoded: set[str] = set()
    fstring_parts: set[int] = set()
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return raw, encoded
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            fstring_parts.update(id(part) for part in node.values)
            for field in _image_destination_fields(node):
                bucket = encoded if _call_name(field.value) == "_encode_destination" else raw
                bucket.add(ast.get_source_segment(source, field.value) or "")
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in fstring_parts
        ):
            raw.update(match.group(0) for match in _TEMPLATE_DESTINATION.finditer(node.value))
    return raw, encoded


def _is_product_code(relative: PurePath) -> bool:
    return not (
        relative.parts[0] == "_vendor"
        or "tests" in relative.parts
        or relative.name.startswith("test_")
    )


@functools.lru_cache(maxsize=1)
def _scan() -> tuple[frozenset[tuple[str, str]], frozenset[tuple[str, str]]]:
    root = source_corpus.src_root()
    raw: set[tuple[str, str]] = set()
    encoded: set[tuple[str, str]] = set()
    with source_corpus.untraced():
        for path, text in source_corpus.iter_source_texts():
            relative = path.relative_to(root)
            if not _is_product_code(relative):
                continue
            file_raw, file_encoded = _destination_writers(text)
            raw |= {(relative.as_posix(), written) for written in file_raw}
            encoded |= {(relative.as_posix(), written) for written in file_encoded}
    return frozenset(raw), frozenset(encoded)


def test_every_image_destination_product_code_writes_is_encoded() -> None:
    raw, encoded = _scan()
    assert encoded, "the scan found no encoded image destination, so it read none"
    assert not raw, f"write these through chat_attachments._encode_destination(): {sorted(raw)}"


def test_the_scan_flags_a_raw_destination_and_passes_an_encoded_one() -> None:
    source = (
        "def show(shot, folder, alt, url, name, glued):\n"
        '    a = f"Show it with ![shot]({shot})"\n'
        '    b = f"![{alt}](<{folder}/x.png>)"\n'
        '    c = f"![{alt}]({_encode_destination(name, angle_wrapped=False)})"\n'
        '    d = f"see [the page]({url})"\n'
        '    e = "![x](%s)" % shot\n'
        '    f = "![x]({})".format(shot)\n'
        '    g = "!" f"[x]({glued})"\n'
    )
    raw, encoded = _destination_writers(source)
    assert raw == {"shot", "folder", "glued", "![x](%s", "![x]({}"}
    assert encoded == {"_encode_destination(name, angle_wrapped=False)"}
