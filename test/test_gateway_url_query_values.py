"""Each value product code splices raw into a gateway route URL's query is listed here.

A gateway route (``/api/...``) reads its query with aiohttp, which decodes ``+`` as a
space, splits at ``&``, cuts at ``#`` and decodes ``%XX``. So a value built into such a
URL by hand goes through ``quote`` or ``urlencode``, unless it cannot hold any of those
characters. The App Store wrote its art URLs raw, and an art name holding ``&`` or ``#``
reached the blob route as a different name. This test lists each remaining raw value
with why it needs no encoding, so a new one fails until it is encoded or listed.

It reads f-strings and ``+`` joins whose literal text has ``/api/`` before the ``?``
and ``?name=`` or ``&name=`` right before the value. It cannot see a query built in a
variable and joined on later, a ``%`` or ``.format`` template, a URL whose route is
held in a variable, or the second value of a ``+`` chain.
"""

from __future__ import annotations

import ast
import functools
import re
from pathlib import PurePath

import file_facts
import pytest
import source_corpus

pytestmark = pytest.mark.xdist_group(name="tree_scan_test_gateway_url_query_values")

_QUERY_NAME_BEFORE_VALUE = re.compile(r"[?&]([A-Za-z_][\w.\-]*)=$")
_ENCODERS = frozenset({"quote", "quote_plus", "urlencode"})

#: ``(file under src/kiro_crew, query name)``: why that raw value needs no encoding.
_LISTED_RAW_VALUES = {
    ("app_lifecycle_client.py", "token"): "``encoded_credential`` is quote()d where it is made",
    ("cli_commands_gateway_api.py", "wait_secs"): "a number",
    ("cli_server_requests.py", "ttl"): "a duration the CLI already checked: digits, h or m",
    ("cli_server_restart.py", "ttl"): "the constant ``20h``",
    ("cli_server_status.py", "token"): "quote()d on the line before",
    ("mcp_cron_list_render.py", "limit"): "a number",
    ("mcp_tools/spawn_parts/wave.py", "wait_secs"): "a number",
}


def _literal_text(node: ast.expr) -> str | None:
    """The literal text of a string or f-string, each value in it written as a NUL."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(
            str(part.value) if isinstance(part, ast.Constant) else "\0" for part in node.values
        )
    return None


def _is_encoded(value: ast.expr) -> bool:
    if not isinstance(value, ast.Call):
        return False
    func = value.func
    return (func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")) in _ENCODERS


def _query_name(text_before_value: str) -> str | None:
    name = _QUERY_NAME_BEFORE_VALUE.search(text_before_value)
    if name and "/api/" in text_before_value.rsplit("?", 1)[0]:
        return name.group(1)
    return None


@file_facts.per_text
def _gateway_query_values(source: str) -> list[tuple[str, bool]]:
    """``(query name, encoded)`` for each value spliced into a gateway URL's query."""
    found = []
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            text = ""
            for part in node.values:
                if isinstance(part, ast.FormattedValue):
                    name = _query_name(text)
                    if name:
                        found.append((name, _is_encoded(part.value)))
                    text += "\0"
                else:
                    text += str(part.value)
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            name = _query_name(_literal_text(node.left) or "")
            if name:
                found.append((name, _is_encoded(node.right)))
    return found


def _is_product_code(relative: PurePath) -> bool:
    return not (
        relative.parts[0] == "_vendor"
        or "tests" in relative.parts
        or relative.name.startswith("test_")
    )


@functools.lru_cache(maxsize=1)
def _scan() -> tuple[frozenset[tuple[str, str]], int]:
    """The raw ``(file, query name)`` pairs in product code, and how many values are encoded."""
    root = source_corpus.src_root()
    raw: set[tuple[str, str]] = set()
    encoded = 0
    with source_corpus.untraced():
        for path, text in source_corpus.iter_source_texts():
            relative = path.relative_to(root)
            if not _is_product_code(relative):
                continue
            for name, is_encoded in _gateway_query_values(text):
                if is_encoded:
                    encoded += 1
                else:
                    raw.add((relative.as_posix(), name))
    return frozenset(raw), encoded


def test_every_raw_value_in_a_gateway_url_query_is_listed() -> None:
    raw, _ = _scan()
    unlisted = sorted(raw - _LISTED_RAW_VALUES.keys())
    no_longer_raw = sorted(_LISTED_RAW_VALUES.keys() - raw)
    assert not unlisted, f"encode with quote() or urlencode(), or list with why: {unlisted}"
    assert not no_longer_raw, f"drop these from _LISTED_RAW_VALUES: {no_longer_raw}"


def test_the_scan_reads_gateway_query_values() -> None:
    _, encoded = _scan()
    assert encoded > 0, "the scan found no encoded value either, so it read no query"
    planted = (
        'u = f"{base}/api/apps/blob?repo={repo}&path={quote(p)}"\n'
        'v = "/api/artifacts?tag=" + tag\n'
        'w = f"repos/{repo}/pulls?state={state}"\n'
    )
    assert sorted(_gateway_query_values(planted)) == [
        ("path", True),
        ("repo", False),
        ("tag", False),
    ]
