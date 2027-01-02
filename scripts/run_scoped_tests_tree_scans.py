"""Which tests guard the whole source tree, read from a test file's own text.

``scripts/run_scoped_tests.py`` selects the tests related to a diff. A ratchet or
boundary guard (``test_hooks_composition_contract.py``'s "nothing but the facade
imports an owner") fails on a new file anywhere under ``src/``, a file whose path
and module it never names, so no per-file selection reaches it. This module tells
such a guard from its text, and :func:`lists_a_directory` tells the vitest
form of it, a spec that lists a ``website/`` directory. The runner walks the test trees, reads each file and
decides when a diff needs the guards; this module only judges one text at a time.
It uses the standard library only and imports nothing from the runner, which
imports it at load time, for the reason ``run_scoped_tests_facades.py`` gives.
"""

from __future__ import annotations

import re


def _pattern(before: str, literal: str, after: str = "") -> re.Pattern[str]:
    """*before*, *literal* and *after*, written to start with *literal*.

    ``re`` looks for a leading literal directly. A leading ``\\b`` or an alternation makes
    it try every character, which takes 20 times as long, and these are asked of every test.
    """
    return re.compile(f"{literal}(?<={before}{literal}){after}")


# A whole-tree guard reads `src/` through one of source_corpus's tree readers,
# walks a root that names `src` or a package module's `__file__`, or declares itself one with the
# `tree_scan_*` xdist group the suite gives every tree-scanning module (a guard
# that hands its walk to a helper module is found only that way).
_TREE_READER = re.compile(
    r"\b(iter_source_texts|source_texts|iter_candidate_sources|candidate_sources|"
    r"parsed_candidates|repo_files|repo_files_named|src_root|texts_with|tests_naming|"
    r"names_patched_in_tests)\b"
)
_TREE_WALKS = (
    re.compile(r"\.rglob\("),
    _pattern(r"\b", r"os\.walk\("),
    re.compile(r"\.glob\(\s*[\"']\*\*"),
)
_SRC_ROOT_NAMES = (
    _pattern("[\"']", "src", "[\"']"),
    _pattern(r"\b", "SRC", r"(?:_ROOT|_DIR)?\b"),
    _pattern(r"\b", "_SRC", r"(?:_ROOT|_DIR)?\b"),
    _pattern(r"\b", "src_dir", r"\b"),
    _pattern("[\"']", "kiro_crew", "[\"']"),
    _pattern(r"\w", r"\.__file__", r"\b"),
)
_TREE_SCAN_GROUP = re.compile(r"xdist_group\(\s*name\s*=\s*[\"']tree_scan")


def _one_of(patterns: tuple[re.Pattern[str], ...], text: str) -> bool:
    return any(pattern.search(text) for pattern in patterns)


def scans_the_whole_tree(text: str) -> bool:
    """Whether the test file holding *text* guards the whole source tree."""
    return bool(
        _TREE_SCAN_GROUP.search(text)
        or ("source_corpus" in text and _TREE_READER.search(text))
        or (_one_of(_TREE_WALKS, text) and _one_of(_SRC_ROOT_NAMES, text))
    )


# A frontend spec that lists a directory (node's fs readers or a glob, Vite's
# `import.meta.glob` included) reads files it does not name, as
# `settingsConfigKey.test.ts` reads every `.tsx` under `website/src`. A spec that
# reads one named file is not one: the related set reaches it by that name.
_DIRECTORY_LISTINGS = (
    _pattern(r"\b", "readdir", r"(?:Sync)?\("),
    _pattern(r"\b", "opendir", r"(?:Sync)?\("),
    _pattern(r"\b", "glob", r"(?:Sync|by)?\("),
    _pattern(r"\b", r"import\.meta\.glob", r"\b"),
    _pattern("[\"']", "fast-glob", "[\"']"),
    _pattern("[\"']", "tinyglobby", "[\"']"),
)
_NODE_FS = re.compile(r"[\"'](?:node:)?fs(?:/promises)?[\"']")
# The module specifiers a spec imports, mocks or loads, for its helper modules.
_MODULE_SPECIFIERS = tuple(
    _pattern(r"\b", word, r"\s*\(?\s*[\"']([^\"'\n]+)[\"']")
    for word in ("from", "import", "mock", "require")
)


def lists_a_directory(text: str) -> bool:
    """Whether the frontend spec holding *text* reads files it does not name."""
    return _one_of(_DIRECTORY_LISTINGS, text)


def is_a_directory_listing_helper(text: str) -> bool:
    """Whether the frontend test helper holding *text* reads files it does not name.

    A helper must also import node's ``fs``: a browser module cannot, so a comment
    in product code that mentions ``import.meta.glob`` does not make it a helper.
    """
    return lists_a_directory(text) and bool(_NODE_FS.search(text))


def module_specifiers(text: str) -> list[str]:
    """Every module specifier *text* imports, mocks or requires."""
    return [found for pattern in _MODULE_SPECIFIERS for found in pattern.findall(text)]
