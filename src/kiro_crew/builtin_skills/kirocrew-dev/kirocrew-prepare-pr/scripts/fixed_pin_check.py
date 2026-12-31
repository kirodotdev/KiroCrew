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

Usage:  python3 fixed_pin_check.py --disposition-file FILE [--github OWNER/REPO [--pr N]]
Without --github, git runs in the current directory, which must hold the judged head
and the fix sha. With it, the two commits are read through the GitHub API with gh
(compare, the PR's file list and contents), so the disposition workflow never fetches
PR code.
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
COMPARE_FILE_CAP = 300
PR_FILE_CAP = 3000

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


def parse_fix(body, contract):
    """(judged head, fix sha, spans, reviewers) for a `fixed in` disposition, else None."""
    record = contract.parse_disposition_record({"body": body})
    if not record or record.get("malformed") or not record["head"]:
        return None
    if contract.declared_outcome(body) != "fixed":
        return None
    m = FIX_SHA_RE.search(body)
    if not m:
        return None
    reviewers = contract.disposition_reviewer_names(
        record["target"], dict(contract.DEFAULT_MARKER_BINDINGS)
    )
    return record["head"], m.group(1), set(record["spans"]), reviewers


def flagged_paths(candidates, spans, reviewers, contract):
    """The ``candidates`` whose ``span_hash(path, "<reviewer>/BLOCKING")`` is a claimed span.

    A span is a hash of the path, so the flagged path is recovered by hashing paths
    rather than by reading the lane's comment, which the lane rewrites on every head.
    A lane that writes the location in backticks has its span hashed from the path
    with the leading backtick ``FINDING_RE`` keeps, so that spelling is tried too.
    """
    return sorted(
        p
        for p in set(candidates)
        if any(
            contract.span_hash(spelling, "{}/BLOCKING".format(r)) in spans
            for r in reviewers
            for spelling in (p, "`" + p)
        )
    )


def _run(args):
    done = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace")
    return done.returncode, done.stdout, done.stderr


class GitRepo:
    """The two commits, read from the git repository in the current directory."""

    capped = False

    def _git(self, *args):
        rc, out, _err = _run(["git", "-c", "core.quotePath=false", *args])
        return rc, out

    def _paths(self, *args):
        rc, out = self._git(*args)
        if rc != 0:
            raise RuntimeError("git {} failed; fetch both commits first".format(args[0]))
        return [p for p in out.split("\0") if p]

    def candidates(self, head, fix):
        """Every path at the judged head or the fix: a flagged file may be deleted or renamed."""
        return self._paths("ls-tree", "-r", "-z", "--name-only", head) + self._paths(
            "ls-tree", "-r", "-z", "--name-only", fix
        )

    def added_or_modified(self, head, fix):
        return self._paths(
            "diff", "--name-only", "-z", "--no-renames", "--diff-filter=AM", head, fix
        )

    def text(self, sha, path):
        rc, out = self._git("show", "{}:{}".format(sha, path))
        if rc != 0:
            raise RuntimeError("git show {}:{} failed".format(sha, path))
        return out


class GitHubRepo:
    """The two commits, read through the GitHub API, so no PR code is fetched.

    No call lists a whole tree: this repository's recursive tree is over the API's
    7 MB limit, so GitHub truncates it.
    """

    def __init__(self, repo, pr=""):
        self.repo = repo
        self.pr = pr
        self.capped = False

    def _api(self, route, paginate=False):
        args = [
            "gh",
            "api",
            *(["--paginate"] if paginate else []),
            "repos/{}/{}".format(self.repo, route),
        ]
        rc, out, err = _run(args)
        if rc != 0:
            if "HTTP 404" in err:
                return None
            raise RuntimeError("gh api {} failed".format(route))
        return json.loads(out) if not paginate else [x for page in _pages(out) for x in page]

    def _compare(self, head, fix):
        data = self._api("compare/{}...{}".format(head, fix))
        if data is None:
            raise RuntimeError("cannot compare {} and {}".format(head, fix))
        files = data.get("files", [])
        self.capped = self.capped or len(files) >= COMPARE_FILE_CAP
        return files

    def _pr_files(self):
        if not self.pr:
            return []
        files = self._api("pulls/{}/files?per_page=100".format(self.pr), paginate=True) or []
        self.capped = self.capped or len(files) >= PR_FILE_CAP
        return files

    def candidates(self, head, fix):
        """The paths the PR and the fix range touch, renamed-from names included."""
        files = self._compare(head, fix) + self._pr_files()
        return [n for f in files for n in (f.get("filename"), f.get("previous_filename")) if n]

    def _blob(self, sha, path):
        data = self._api("contents/{}?ref={}".format(quote(path), sha))
        return data.get("sha") if isinstance(data, dict) else None

    def _changed_at_fix(self, head, fix, path, compared):
        fix_blob = self._blob(fix, path)
        if fix_blob is None and compared:
            raise RuntimeError("{} is missing at {}".format(path, fix))
        return fix_blob is not None and fix_blob != self._blob(head, path)

    def added_or_modified(self, head, fix):
        # The compare and the PR file list diff from a merge base, not the judged head,
        # so they can list the branch's own older files; each test they name is checked
        # blob by blob against the judged head, as `git diff head fix` would.
        kept = ("added", "modified", "renamed", "copied")
        compared = {f["filename"] for f in self._compare(head, fix) if f.get("status") in kept}
        named = compared | {f["filename"] for f in self._pr_files() if f.get("status") in kept}
        return [
            p
            for p in sorted(named)
            if not is_test(p) or self._changed_at_fix(head, fix, p, p in compared)
        ]

    def text(self, sha, path):
        data = self._api("contents/{}?ref={}".format(quote(path), sha))
        if data is None:
            raise RuntimeError("{} is missing at {}".format(path, sha))
        return base64.b64decode(data.get("content", "")).decode("utf-8", "replace")


def _pages(out):
    """``gh api --paginate`` prints one JSON array per page back to back."""
    decoder = json.JSONDecoder()
    pos, pages = 0, []
    text = out.strip()
    while pos < len(text):
        page, pos = decoder.raw_decode(text, pos)
        pages.append(page)
        while pos < len(text) and text[pos].isspace():
            pos += 1
    return pages


def unpinned(repo, head, fix, paths):
    """The flagged paths no test added or edited in ``head..fix`` reaches.

    A deleted test pins nothing, so only added and modified files count. A test
    that cannot be read raises, and so does a file list that came back at its cap,
    so a read failure is never reported as a missing test.
    """
    tests = [p for p in repo.added_or_modified(head, fix) if is_test(p)]
    texts = {t: repo.text(fix, t) for t in tests}
    missing = [p for p in paths if not any(reaches(p, t, texts[t]) for t in tests)]
    if missing and repo.capped:
        raise RuntimeError(
            "a GitHub file list for {}..{} came back at its cap, so a test past it "
            "cannot be ruled out; run the check in a checkout that has both commits".format(
                head[:12], fix[:12]
            )
        )
    return missing


def main(argv):
    args = dict(zip(argv[1::2], argv[2::2]))
    if "--disposition-file" not in args:
        print(__doc__)
        return 2
    with open(args["--disposition-file"], encoding="utf-8") as fh:
        body = fh.read()
    contract = _load_sibling("_review_contract.py")
    repo: GitRepo | GitHubRepo = (
        GitHubRepo(args["--github"], args.get("--pr", "")) if "--github" in args else GitRepo()
    )
    try:
        fix_record = parse_fix(body, contract)
        paths = []
        if fix_record:
            head, fix, spans, reviewers = fix_record
            paths = flagged_paths(repo.candidates(head, fix), spans, reviewers, contract)
        if not paths:
            print("No file-level BLOCKING finding marked fixed: nothing to check.")
            return 0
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
