#!/usr/bin/env python3
"""A BLOCKING finding a disposition marks `fixed in <sha>` comes with a test.

Reviewers ask for "a test of the exact case" on fixed findings more than on any
other disposition. This script checks the part a machine can see: between the head
the finding was raised on (the disposition's ``head=``) and the fix sha, some test
file was added or edited that reaches the flagged file's module. A test reaches it
when its file name holds the module's stem, or, for Python, one of its imports binds
the dotted module. "Is a test" is ``prove.py``'s rule and "what a file imports" is
``green_age.py``'s, loaded here, so the three scripts read both the same way. Whether
that test drives the finding's exact input, caller and branch stays a reviewer's call.

shortcut: "reaches the module" is a name and import match, not a call graph, and a
frontend test counts only by file name; a test that exercises the module another way
is reported unpinned and the disposition says why. Upgrade when a per-test coverage
map exists.

Usage:  python3 fixed_pin_check.py --disposition-file FILE [--github OWNER/REPO]
Without --github, git runs in the current directory, which must hold the judged head
and the fix sha. With it, the two commits are read through the GitHub API with gh
(compare, tree and contents), so the disposition workflow never fetches PR code.
Exit:   0 pinned, or nothing to check | 3 fixed but not pinned | 2 environment error
"""

from __future__ import annotations

import base64
import importlib.machinery
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import PurePosixPath
from urllib.parse import quote

NOT_PINNED = 3

# The two quoted outcome shapes `_review_rounds.declared_outcome` reads:
# `> fixed in <sha>` (bold allowed) and `> Outcome: fixed in <sha>`.
FIX_SHA_RE = re.compile(
    r"^\s*>\s*(?:\*{0,2}Outcome\*{0,2}:\*{0,2}\s*)?\**fixed\**\s+in\s+`?([0-9a-f]{7,40})\b",
    re.I | re.M,
)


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


_prove = _load_sibling("prove.py")
_green_age = _load_sibling("green_age.py")


def is_test(path):
    """A Python or frontend test file, by ``prove.py``'s own two rules."""
    return _prove.is_test_path(path) or _prove.is_frontend_test_path(path)


def module_names(path):
    """(file stem, dotted module or "") for a flagged file."""
    pure = PurePosixPath(path)
    stem = pure.name.split(".", 1)[0]
    if stem in ("__init__", "index") and len(pure.parts) > 1:
        stem = pure.parts[-2]
    dotted = sorted(_green_age.dotted_module_paths([path]))
    return stem, (dotted[0] if dotted else "")


def reaches(flagged, test_path, test_text):
    """Whether a test file (path and text at the fix sha) reaches ``flagged``'s module."""
    stem, dotted = module_names(flagged)
    if stem and stem.lower() in PurePosixPath(test_path).name.lower():
        return True
    if not dotted or not test_path.endswith(".py"):
        return False
    return dotted in _green_age.imported_modules(test_text, test_path)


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


def _run(args):
    done = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace")
    return done.returncode, done.stdout


class GitRepo:
    """The two commits, read from the git repository in the current directory."""

    def _git(self, *args):
        return _run(["git", "-c", "core.quotePath=false", *args])

    def tree(self, sha):
        rc, out = self._git("ls-tree", "-r", "-z", "--name-only", sha)
        if rc != 0:
            raise RuntimeError("git ls-tree {} failed; fetch the fix commit first".format(sha))
        return [p for p in out.split("\0") if p]

    def added_or_modified(self, head, fix):
        rc, out = self._git(
            "diff", "--name-only", "-z", "--no-renames", "--diff-filter=AM", head, fix
        )
        if rc != 0:
            raise RuntimeError("git diff {}..{} failed; fetch both commits first".format(head, fix))
        return [p for p in out.split("\0") if p]

    def text(self, sha, path):
        rc, out = self._git("show", "{}:{}".format(sha, path))
        return out if rc == 0 else ""


class GitHubRepo:
    """The two commits, read through the GitHub API, so no PR code is fetched."""

    def __init__(self, repo):
        self.repo = repo

    def _api(self, route):
        rc, out = _run(["gh", "api", "repos/{}/{}".format(self.repo, route)])
        if rc != 0:
            raise RuntimeError("gh api {} failed".format(route))
        return json.loads(out)

    def _blobs(self, sha):
        data = self._api("git/trees/{}?recursive=1".format(sha))
        if data.get("truncated"):
            raise RuntimeError("the tree of {} is too large to read through the API".format(sha))
        return {e["path"]: e["sha"] for e in data.get("tree", []) if e.get("type") == "blob"}

    def tree(self, sha):
        return sorted(self._blobs(sha))

    def added_or_modified(self, head, fix):
        # The two trees compared blob by blob, as `git diff head fix` does. The
        # compare API diffs from the merge base instead, which after a rebase
        # counts the branch's own older tests as added.
        before, after = self._blobs(head), self._blobs(fix)
        return sorted(p for p, blob in after.items() if before.get(p) != blob)

    def text(self, sha, path):
        try:
            data = self._api("contents/{}?ref={}".format(quote(path), sha))
        except RuntimeError:
            return ""
        return base64.b64decode(data.get("content", "")).decode("utf-8", "replace")


def unpinned(repo, head, fix, paths):
    """The flagged paths no test added or edited in ``head..fix`` reaches.

    A deleted test pins nothing, so only added and modified files count.
    shortcut: a tree diff, so a rebase between head and fix also counts main's test
    changes; upgrade to the PR's own commits if that admits false passes.
    """
    tests = [p for p in repo.added_or_modified(head, fix) if is_test(p)]
    texts = {t: repo.text(fix, t) for t in tests}
    return [p for p in paths if not any(reaches(p, t, texts[t]) for t in tests)]


def main(argv):
    args = dict(zip(argv[1::2], argv[2::2]))
    if "--disposition-file" not in args:
        print(__doc__)
        return 2
    with open(args["--disposition-file"], encoding="utf-8") as fh:
        body = fh.read()
    contract = _load_sibling("_review_contract.py")
    repo = GitHubRepo(args["--github"]) if "--github" in args else GitRepo()
    try:
        found = fixed_findings(body, contract, repo.tree)
        if not found or not found[2]:
            print("No file-level BLOCKING finding marked fixed: nothing to check.")
            return 0
        head, fix, paths = found
        missing = unpinned(repo, head, fix, paths)
    except (RuntimeError, ValueError) as exc:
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
