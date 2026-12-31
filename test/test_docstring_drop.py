"""The gateway loads ``kiro_crew`` without docstrings, and nothing it shows changes.

:func:`kiro_crew.docstring_drop.install` runs only in the gateway process. These tests
compare two fresh interpreters, one with the finder installed and one without: the CLI
help, the gateway help and every ``kirocrew-core`` tool descriptor must be identical,
each module in :data:`~kiro_crew.docstring_drop.KEEP` must keep its docstring, and an
ordinary module must lose its own.
"""

from __future__ import annotations

import ast
import json
import subprocess
import sys
import time

import pytest

from kiro_crew import docstring_drop
from kiro_crew.testing.wait import default_timeout

pytestmark = [
    pytest.mark.skipif(sys.version_info[:2] != (3, 12), reason="CPython 3.12 only"),
    # Every child of this module starts on one worker, one after another (D8).
    pytest.mark.xdist_group(name="docstring_drop_children"),
]

#: Prints, as one JSON object: the help text of ``kirocrew`` and ``kirocrew gateway``,
#: every catalog descriptor, the docstring of each KEEP module, and whether an
#: ordinary module and one of its functions still have theirs.
_CHILD = """\
import contextlib, importlib, io, json, pkgutil, sys
if sys.argv[1] == "drop":
    from kiro_crew.docstring_drop import install
    install()
from kiro_crew import docstring_drop

def run_help(argv):
    out = io.StringIO()
    sys.argv = ["kirocrew", *argv]
    from kiro_crew.cli import main
    with contextlib.redirect_stdout(out), contextlib.suppress(SystemExit):
        main()
    return out.getvalue()

import kiro_crew.mcp_tools.catalog as catalog
tools = {}
for info in sorted(pkgutil.iter_modules(catalog.__path__), key=lambda m: m.name):
    mod = importlib.import_module(f"{catalog.__name__}.{info.name}")
    if hasattr(mod, "schemas"):
        tools[info.name] = mod.schemas()
import kiro_crew.channels as plain
print(json.dumps({
    "help": run_help(["--help"]),
    "gateway_help": run_help(["gateway", "--help"]),
    "tools": tools,
    "keep": {name: importlib.import_module(name).__doc__ for name in sorted(docstring_drop.KEEP)},
    "plain_module_doc": bool(plain.__doc__),
    "plain_function_doc": bool(plain.channel_readiness.__doc__),
}, sort_keys=True, default=repr))
"""


@pytest.fixture(scope="module")
def children() -> dict[str, dict]:
    deadline = time.monotonic() + default_timeout()
    out = {}
    for mode in ("plain", "drop"):
        res = subprocess.run(
            [sys.executable, "-c", _CHILD, mode],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=deadline - time.monotonic(),  # flake-ok: one deadline for both children
        )
        assert res.returncode == 0, res.stderr
        out[mode] = json.loads(res.stdout.splitlines()[-1])
    return out


def test_help_and_tool_descriptors_are_unchanged(children: dict[str, dict]) -> None:
    plain, drop = children["plain"], children["drop"]
    assert plain["help"] and plain["gateway_help"] and plain["tools"]
    assert drop["help"] == plain["help"]
    assert drop["gateway_help"] == plain["gateway_help"]
    assert drop["tools"] == plain["tools"]


def test_keep_modules_keep_their_docstrings(children: dict[str, dict]) -> None:
    for name, doc in children["drop"]["keep"].items():
        assert doc and doc == children["plain"]["keep"][name], name


def test_an_ordinary_module_loses_its_docstrings(children: dict[str, dict]) -> None:
    assert children["plain"]["plain_module_doc"] and children["plain"]["plain_function_doc"]
    assert not children["drop"]["plain_module_doc"]
    assert not children["drop"]["plain_function_doc"]


_SAMPLE = '''\
"""Module text."""
X = "Another value."


def doc_only():
    """Function text."""
    return 1


def doc_is_also_a_value():
    """Same text."""
    return "Same text."


def no_doc():
    return "a value"


class Thing:
    """Class text."""

    def method(self):
        """Method text."""
        return Thing.__qualname__


class Twin:
    """Twin text."""

    LABEL = "Twin text."
'''


def test_strip_drops_docstrings_and_keeps_every_value(tmp_path) -> None:
    import importlib.util

    src = tmp_path / "sample.py"
    src.write_text(_SAMPLE, encoding="utf-8")
    loader = docstring_drop._Loader("sample", str(src))
    spec = importlib.util.spec_from_file_location("sample", src, loader=loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    ns = vars(module)
    assert ns["__doc__"] == "" and ns["X"] == "Another value."
    assert ns["doc_only"].__doc__ is None and ns["doc_only"]() == 1
    # The text is also returned, so the constant is a value and stays.
    assert ns["doc_is_also_a_value"]() == "Same text."
    assert ns["no_doc"]() == "a value"
    assert ns["Thing"].__doc__ == docstring_drop.CLASS_TEXT and ns["Thing"].__qualname__ == "Thing"
    assert ns["Thing"].method.__doc__ is None and ns["Thing"]().method() == "Thing"
    # A class docstring that is also a class attribute's value stays.
    assert ns["Twin"].LABEL == "Twin text." and ns["Twin"].__doc__ == "Twin text."


def test_keep_lists_every_module_that_reads_its_own_docstring() -> None:
    """A module that hands ``__doc__`` to argparse keeps it: the list is complete."""
    import pathlib

    import kiro_crew

    root = pathlib.Path(kiro_crew.__file__).parent
    readers = set()
    for path in root.rglob("*.py"):
        if "builtin_skills" in path.parts or "dashboard_templates" in path.parts:
            continue  # run as scripts, never imported into the gateway
        text = path.read_text(encoding="utf-8")
        if "__doc__" not in text:
            continue
        for node in ast.walk(ast.parse(text)):
            if (
                isinstance(node, ast.Name)
                and node.id == "__doc__"
                and isinstance(node.ctx, ast.Load)
            ):
                rel = path.relative_to(root.parent).with_suffix("")
                readers.add(".".join(rel.parts))
    assert readers == set(docstring_drop.KEEP)
