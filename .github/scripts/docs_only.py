#!/usr/bin/env python3
"""Docs-only scope: is a pull request's diff nothing but prose documentation?

A PR that changes only prose docs cannot change what the builds or CodeQL
judge, and only some tests read docs, so CI skips its matrix, the builds and
CodeQL for it and PR Readiness counts CodeQL as not applicable. The Opus and
GPT review lanes still run: they enforce blocking review rules that judge
prose. Every consumer asks this one
script, so the CI side that skips a lane and the readiness side that excuses it
cannot disagree about which PRs qualify:

* ``ci.yml`` (the ``changes`` job), ``build.yml`` and ``codeql.yml`` skip
  their heavy jobs on ``true``;
* ``pr-readiness.yml`` reads its own default-branch copy, so a PR cannot
  change the rule it is judged by, and excuses the lanes that skip.

Prose docs are exactly these paths:

    docs/**/*.md
    website/docs/**/*.md
    README.md            (repository root only)
    CONTRIBUTING.md      (repository root only)

Anything else, including a script or an asset under ``docs/``, means the diff
is NOT docs-only. A rename counts both its old and its new path, so moving code
into ``docs/`` is not docs-only either.

Markdown under ``src/`` is package data, not prose: ``setup.cfg``
(``[options.package_data]``) and ``MANIFEST.in`` ship it in the wheel, and
product code reads it at run time (``src/kiro_crew/docs/*.md`` through
``mcp_guide.search_docs`` and the tips catalog). A change to it changes what
Build Wheel produces, and can fail a test that reaches the page through product
code and so names no doc, which ``readers`` cannot find. No doc tree lies under
``src/``, so such a change runs everything.

Usage:
    docs_only.py classify [--expect-files N] < input
        stdin is either newline-separated paths (``git diff --name-only
        --no-renames``) or, with ``--expect-files``, the JSON body of the
        ``compare`` REST endpoint. ``--expect-files`` is the PR's
        ``changed_files``: a compare listing of any other length (truncated,
        or a head that moved) is not trusted. Prints ``docs_only=true`` or
        ``docs_only=false`` for $GITHUB_OUTPUT and the reason on stderr.
        Every input it cannot read prints ``false``: the failure direction is
        "run everything", never a skip.
    docs_only.py readers PATH...
        Prints the test files that could read one of the changed docs, one per
        line: backend ``test_*.py`` files under every ``[tool:pytest]
        testpaths`` root of ``setup.cfg`` (``test`` when that cannot be read)
        and frontend ``website/src/**`` ``*.test.ts(x)`` files that name a
        changed doc's file name, carry any ``.md`` string literal (``"*.md"``,
        ``suffix == ".md"``, ``endswith(".md")``, ``"README.md"``) or name
        ``source_corpus``, plus test files importing a helper module under
        those roots that does any of these.
        Electron specs are not selected because Docs Contract Tests runs the
        whole Electron suite.
        Best-effort and over-broad in the safe direction; main's push CI still
        runs every suite. A reader whose name cannot be listed one per line
        (a line break, outer whitespace, not normal POSIX form) prints nothing
        and exits 3, naming the file and the ``ci-full-run`` label.

Exit 0 = answer printed; 2 = usage error; 3 = a reader cannot be listed.
"""

from __future__ import annotations

import configparser
import json
import os
import re
import sys
from pathlib import PurePosixPath

# The compare endpoint lists at most 300 files; a larger PR is never excused.
MAX_FILES = 250


# None under ``src/``: what ships in the package is not prose (module doc).
_DOC_TREES = ("docs/", "website/docs/")
_ROOT_DOCS = frozenset({"README.md", "CONTRIBUTING.md"})

# A test can read any doc without naming it: by globbing or filtering on the
# ``.md`` suffix, or by walking the repository through ``source_corpus``. Any
# ``.md`` string literal counts, which over-selects on purpose.
_MD_LITERAL = re.compile(r"""\.md['"]""")
_CORPUS = "source_corpus"
_TEST_DIRS = frozenset({"test", "tests"})


def is_prose_doc(path: str) -> bool:
    """True when ``path`` (repository-relative, ``/``-separated) is a prose doc."""
    if path in _ROOT_DOCS:
        return True
    return path.endswith(".md") and path.startswith(_DOC_TREES)


_LETTER_OF = {7: "a", 8: "b", 9: "t", 10: "n", 11: "v", 12: "f", 13: "r", 34: '"', 92: "\\"}


#: Besides the ASCII controls: DEL, and the code points str.splitlines() also ends a
#: line at. Each is printed as the octal UTF-8 bytes git writes for it.
_LINE_BREAKING = frozenset("\x7f\x85\u2028\u2029")


def shown(name: str) -> str:
    """*name* for a line of output: ``scripts/git_names.shown``, copied because the
    sparse checkouts that run this file hold ``.github/scripts`` alone (a test
    keeps the two equal)."""
    if not name.startswith('"') and not any(ord(c) < 0x20 or c in _LINE_BREAKING for c in name):
        return name
    out = []
    for c in name:
        code = ord(c)
        if code in _LETTER_OF:
            out.append("\\" + _LETTER_OF[code])
        elif code < 0x20 or c in _LINE_BREAKING:
            out.extend("\\{:03o}".format(byte) for byte in c.encode("utf-8"))
        else:
            out.append(c)
    return '"' + "".join(out) + '"'


def classify(paths: list[str]) -> tuple[bool, str]:
    """Decide docs-only for a list of changed paths; returns (answer, reason)."""
    if not paths:
        return False, "no changed paths"
    if len(paths) > 2 * MAX_FILES:
        return False, f"{len(paths)} paths is more than this check reads"
    other = sorted({p for p in paths if not is_prose_doc(p)})
    if other:
        listed = ", ".join(shown(p) for p in other[:5])
        listed += " ..." if len(other) > 5 else ""
        return False, f"{len(other)} non-doc path(s): {listed}"
    return True, f"all {len(set(paths))} changed path(s) are prose docs"


def paths_from_compare(body: str, expect_files: int) -> tuple[list[str], str]:
    """Paths of a ``compare`` response, or ([], reason) when it cannot be trusted."""
    if expect_files < 1 or expect_files > MAX_FILES:
        return [], f"changed_files={expect_files} is outside 1..{MAX_FILES}"
    try:
        files = json.loads(body).get("files")
    except (ValueError, AttributeError):
        return [], "compare response is not JSON"
    if not isinstance(files, list) or len(files) != expect_files:
        got = len(files) if isinstance(files, list) else "no"
        return [], f"compare listed {got} file(s), the PR has {expect_files}"
    paths = []
    for entry in files:
        if not isinstance(entry, dict) or not isinstance(entry.get("filename"), str):
            return [], "compare entry without a filename"
        paths.append(entry["filename"])
        if isinstance(entry.get("previous_filename"), str):
            paths.append(entry["previous_filename"])
    return paths, ""


def _listable(rel: str) -> bool:
    """Whether *rel* comes back unchanged from its line of the readers list: one
    ``str.splitlines`` line, no outer whitespace, its normal POSIX form.

    The same rule as ``listable`` in ``scripts/ci_test_selection_enforce.py``, kept
    here because PR Readiness and CodeQL check out this file without ``scripts/``.
    """
    return rel.splitlines() == [rel] and rel == rel.strip() and PurePosixPath(rel).as_posix() == rel


def _repo_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _walk(root: str, top: str, keep) -> list[str]:
    found = []
    for dirpath, dirnames, filenames in os.walk(os.path.join(root, top)):
        dirnames[:] = [d for d in dirnames if d not in {"node_modules", "__pycache__"}]
        for name in filenames:
            if keep(name):
                found.append(
                    os.path.relpath(os.path.join(dirpath, name), root).replace(os.sep, "/")
                )
    return sorted(found)


def _backend_roots(root: str) -> list[str]:
    """The pytest ``testpaths`` roots from ``setup.cfg``, or ``["test"]``."""
    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read(os.path.join(root, "setup.cfg"), encoding="utf-8")
        value = parser.get("tool:pytest", "testpaths", fallback="")
    except (configparser.Error, UnicodeDecodeError):
        value = ""
    roots = [p.strip("/") for p in value.split() if p.strip("/")]
    return roots or ["test"]


def _read(root: str, rel: str) -> str:
    try:
        with open(os.path.join(root, rel), encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def _helper_imports(helpers: list[str]) -> "re.Pattern[str]":
    """An import of one of ``helpers``: by bare name, relative name, or a dotted
    path through a ``test``/``tests`` package."""
    return re.compile(
        r"\b(?:import|from)\s+(?:\.+|(?:[\w.]*\.)?tests?\.)?(?:%s)\b"
        % "|".join(map(re.escape, helpers))
    )


def _imports_one(imports: "re.Pattern[str]", text: str) -> bool:
    """``bool(imports.search(text))``, tried only where a match can start.

    Every match starts with the word ``import`` or ``from``, so the pattern is
    tried at each place the text holds one of them instead of at every
    character, which is what makes it slow on a file that imports no helper.
    """
    for word in ("import", "from"):
        at = text.find(word)
        while at != -1:
            if imports.match(text, at):
                return True
            at = text.find(word, at + 1)
    return False


def readers(changed: list[str], root: str | None = None) -> list[str]:
    """Test files that could read one of ``changed`` docs (see the module doc)."""
    root = root or _repo_root()
    names = sorted({os.path.basename(p) for p in changed if p})
    if not names:
        return []

    def mentions(text: str) -> bool:
        if _MD_LITERAL.search(text) or _CORPUS in text:
            return True
        return any(n in text for n in names)

    backend = sorted(
        {
            rel
            for top in _backend_roots(root)
            for rel in _walk(root, top, lambda n: n.endswith(".py"))
        }
    )
    texts = {rel: _read(root, rel) for rel in backend}
    picked = set()
    helpers = []
    for rel, text in texts.items():
        if not mentions(text):
            continue
        if os.path.basename(rel).startswith("test_"):
            picked.add(rel)
        elif _TEST_DIRS.intersection(rel.split("/")[:-1]):
            # Only modules inside a test directory are helpers; the
            # application code beside an app's tests is not.
            helpers.append(os.path.splitext(os.path.basename(rel))[0])
    # One level of indirection: a helper module that reads a doc is reached
    # through the tests that import it: by bare name, relative name, or a
    # dotted path through a ``test``/``tests`` package.
    if helpers:
        imports = _helper_imports(helpers)
        for rel, text in texts.items():
            if os.path.basename(rel).startswith("test_") and _imports_one(imports, text):
                picked.add(rel)

    frontend = _walk(root, "website/src", lambda n: n.endswith((".test.ts", ".test.tsx")))
    picked.update(rel for rel in frontend if mentions(_read(root, rel)))
    return sorted(picked)


def main(argv: list[str]) -> int:
    if len(argv) >= 2 and argv[1] == "readers":
        found = readers(argv[2:])
        # Docs Contract Tests reads this list one name per line
        # (scripts/ci_file_shards.py), and a docs-only run has no fuller scope to
        # fall back to, so the step fails by name rather than reach pytest split.
        unlistable = [rel for rel in found if not _listable(rel)]
        if unlistable:
            print(
                f"::error::test file {unlistable[0]!r} reads a changed doc, but its name "
                "cannot be listed one per line; rename it, or add the ci-full-run label "
                "and push again to run the full suite",
                file=sys.stderr,
            )
            return 3
        for rel in found:
            print(rel)
        return 0
    if len(argv) < 2 or argv[1] != "classify":
        print(__doc__, file=sys.stderr)
        return 2
    expect = None
    rest = argv[2:]
    if rest:
        if len(rest) != 2 or rest[0] != "--expect-files":
            print(__doc__, file=sys.stderr)
            return 2
        try:
            expect = int(rest[1])
        except ValueError:
            expect = -1
    body = sys.stdin.read()
    if expect is None:
        paths = [line.strip() for line in body.splitlines() if line.strip()]
        reason = ""
    else:
        paths, reason = paths_from_compare(body, expect)
    if reason:
        answer = False
    else:
        answer, reason = classify(paths)
    print(f"docs_only={'true' if answer else 'false'}")
    print(f"docs-only scope: {'true' if answer else 'false'} ({reason})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
