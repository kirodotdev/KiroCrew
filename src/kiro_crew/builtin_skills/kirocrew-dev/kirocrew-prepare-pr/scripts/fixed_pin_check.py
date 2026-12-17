#!/usr/bin/env python3
"""A BLOCKING finding a disposition marks `fixed in <sha>` comes with a test.

Reviewers ask for "a test of the exact case" on fixed findings more than on any
other disposition. This script checks the part a machine can see: between the head
the finding was raised on (the disposition's ``head=``) and the fix sha, some test
file changed that reaches the flagged file's module. A test reaches it when its file
name holds the module's stem, or its text names the dotted module
(``kiro_crew.a.b``), or an import line names the stem. Whether that test drives the
finding's exact input, caller and branch stays a reviewer's call.

shortcut: "reaches the module" is a name and import match, not a call graph; a test
that exercises the module through another entry point is reported unpinned and the
disposition says why. Upgrade when a coverage map per test exists.

Usage:  python3 fixed_pin_check.py --disposition-file FILE
Git runs in the current directory, which must hold the judged head and the fix sha.
Nothing is read from GitHub.
Exit:   0 pinned, or nothing to check | 3 fixed but not pinned | 2 environment error
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import os
import re
import subprocess
import sys

NOT_PINNED = 3

FIX_SHA_RE = re.compile(r"^\s*>\s*\**fixed\**\s+in\s+`?([0-9a-f]{7,40})\b", re.I | re.M)
PY_IMPORT_RE = r"^\s*(?:from|import)\s[^\n]*\b{}\b"
TS_IMPORT_RE = r"""\bfrom\s+['"][^'"]*/{}(?:\.[a-z]+)?['"]"""


class _NoBytecodeSourceLoader(importlib.machinery.SourceFileLoader):
    def set_data(self, path, data, *, _mode=0o666):
        return None


def _load_sibling(filename):
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), filename)
    name = "_prepare_pr_" + filename[:-3].lstrip("_")
    loader = _NoBytecodeSourceLoader(name, path)
    spec = importlib.util.spec_from_loader(name, loader)
    if spec is None:  # pragma: no cover - defensive
        raise RuntimeError("cannot import kirocrew-prepare-pr sibling: " + path)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def is_test(path):
    """A Python or frontend test file by this repo's layout and naming."""
    name = path.rsplit("/", 1)[-1]
    dirs = path.split("/")[:-1]
    return (
        bool(dirs and dirs[0] in ("test", "tests"))
        or any(d in ("test", "tests", "__tests__") for d in dirs)
        or name.startswith("test_")
        or name.endswith("_test.py")
        or ".test." in name
        or ".spec." in name
    )


def module_names(path):
    """(stem, dotted module or "") for a flagged file."""
    name = path.rsplit("/", 1)[-1]
    stem = name.split(".", 1)[0]
    dotted = ""
    if path.startswith("src/") and path.endswith(".py"):
        dotted = path[len("src/") : -len(".py")].replace("/", ".")
        if dotted.endswith(".__init__"):
            dotted = dotted[: -len(".__init__")]
    return stem, dotted


def reaches(flagged, test_path, test_text):
    """Whether a test file (path and text at the fix sha) reaches ``flagged``'s module."""
    stem, dotted = module_names(flagged)
    if stem in ("__init__", "index", ""):
        stem = flagged.rsplit("/", 2)[-2] if "/" in flagged else stem
    if stem and stem.lower() in test_path.rsplit("/", 1)[-1].lower():
        return True
    if dotted and dotted in test_text:
        return True
    if not stem:
        return False
    pattern = PY_IMPORT_RE if test_path.endswith(".py") else TS_IMPORT_RE
    return re.search(pattern.format(re.escape(stem)), test_text, re.M) is not None


def fixed_findings(body, contract, candidates):
    """(judged head, fix sha, [flagged path, ...]) for a `fixed in` disposition, else None.

    A finding's span is ``span_hash(path, "<reviewer>/BLOCKING")``, so the flagged
    path is recovered by hashing ``candidates`` (the paths at the fix sha) rather
    than by reading the lane's comment, which the lane rewrites on every head.
    """
    record = contract.parse_disposition_record({"body": body})
    if not record or record.get("malformed") or not record["head"]:
        return None
    if contract.declared_outcome(body) != "fixed":
        return None
    m = FIX_SHA_RE.search(body)
    if not m:
        return None
    spans = set(record["spans"])
    reviewers = contract.disposition_reviewer_names(
        record["target"], dict(contract.DEFAULT_MARKER_BINDINGS)
    )
    paths = sorted(
        p
        for p in candidates(m.group(1))
        if any(contract.span_hash(p, "{}/BLOCKING".format(r)) in spans for r in reviewers)
    )
    return record["head"], m.group(1), paths


def _git(*args):
    done = subprocess.run(
        ["git", "-c", "core.quotePath=false", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return done.returncode, done.stdout


def unpinned(head, fix, paths):
    """The flagged paths no test changed in ``head..fix`` reaches; raises on a git failure."""
    # shortcut: a tree diff, so a rebase between head and fix also counts main's
    # test changes; upgrade to the PR's own commits if that admits false passes.
    rc, out = _git("diff", "--name-only", "-z", "--no-renames", head, fix)
    if rc != 0:
        raise RuntimeError("git diff {}..{} failed; fetch both commits first".format(head, fix))
    tests = [p for p in out.split("\0") if p and is_test(p)]
    texts = {}
    for t in tests:
        rc, text = _git("show", "{}:{}".format(fix, t))
        texts[t] = text if rc == 0 else ""
    return [p for p in paths if not any(reaches(p, t, texts[t]) for t in tests)]


def tree_paths(sha):
    rc, out = _git("ls-tree", "-r", "-z", "--name-only", sha)
    if rc != 0:
        raise RuntimeError("git ls-tree {} failed; fetch the fix commit first".format(sha))
    return [p for p in out.split("\0") if p]


def main(argv):
    args = dict(zip(argv[1::2], argv[2::2]))
    if "--disposition-file" not in args:
        print(__doc__)
        return 2
    with open(args["--disposition-file"], encoding="utf-8") as fh:
        body = fh.read()
    contract = _load_sibling("_review_contract.py")
    try:
        found = fixed_findings(body, contract, tree_paths)
        if not found or not found[2]:
            print("No file-level BLOCKING finding marked fixed: nothing to check.")
            return 0
        head, fix, paths = found
        missing = unpinned(head, fix, paths)
    except RuntimeError as exc:
        print("fixed_pin_check: {}".format(exc), file=sys.stderr)
        return 2
    if not missing:
        print(
            "Pinned: a test changed in {}..{} reaches {}.".format(
                head[:12], fix[:12], ", ".join(paths)
            )
        )
        return 0
    for path in missing:
        stem, dotted = module_names(path)
        print(
            "FIXED BUT NOT PINNED: {} -- no test changed between {} and {} names `{}`{}. "
            "Add a test that drives the finding's exact case, or say in the "
            "disposition why none can.".format(
                path, head[:12], fix[:12], stem, " or imports `{}`".format(dotted) if dotted else ""
            )
        )
    return NOT_PINNED


if __name__ == "__main__":
    sys.exit(main(sys.argv))
