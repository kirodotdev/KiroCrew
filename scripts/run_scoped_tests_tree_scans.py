"""Which backend tests guard the whole source tree, read from a test file's own text.

``scripts/run_scoped_tests.py`` selects the tests related to a diff. A ratchet or
boundary guard (``test_hooks_composition_contract.py``'s "nothing but the facade
imports an owner") fails on a new file anywhere under ``src/``, a file whose path
and module it never names, so no per-file selection reaches it. This module tells
such a guard from its text, and says when a diff needs the guards at all. The
runner walks the test trees and reads each file; this module only judges one text
at a time. It uses the standard library only and imports nothing from the runner,
which imports it at load time, for the reason ``run_scoped_tests_facades.py``
gives.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

# A whole-tree guard reads `src/` through one of source_corpus's tree readers,
# walks a root that names `src` or a package module's `__file__`, or declares itself one with the
# `tree_scan_*` xdist group the suite gives every tree-scanning module (a guard
# that hands its walk to a helper module is found only that way).
_TREE_READER = re.compile(
    r"\b(iter_source_texts|source_texts|iter_candidate_sources|candidate_sources|"
    r"parsed_candidates|repo_files|repo_files_named|src_root)\b"
)
_TREE_WALK = re.compile(r"\.rglob\(|\bos\.walk\(|\.glob\(\s*[\"']\*\*")
_SRC_ROOT_NAME = re.compile(
    r"[\"']src[\"']|\b_?SRC(?:_ROOT|_DIR)?\b|\bsrc_dir\b|[\"']kiro_crew[\"']|\w\.__file__\b"
)
_TREE_SCAN_GROUP = re.compile(r"xdist_group\(\s*name\s*=\s*[\"']tree_scan")


def scans_the_whole_tree(text: str) -> bool:
    """Whether the test file holding *text* guards the whole source tree."""
    return bool(
        _TREE_SCAN_GROUP.search(text)
        or ("source_corpus" in text and _TREE_READER.search(text))
        or (_TREE_WALK.search(text) and _SRC_ROOT_NAME.search(text))
    )


def needs_tree_scans(paths: Iterable[str]) -> bool:
    """Whether a diff of *paths* can break a whole-tree guard: only a change under ``src/`` can."""
    return any(path.startswith("src/") for path in paths)
