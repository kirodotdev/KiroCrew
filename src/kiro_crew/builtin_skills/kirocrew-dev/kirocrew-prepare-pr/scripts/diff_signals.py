#!/usr/bin/env python3
"""diff_signals.py - change-signal inventory for the description-reconcile step.

Lists changed files by status vs the base branch and flags notable structural
signals so the PR body can be checked for completeness against what the diff
actually does. Stdlib only; portable across OSes.

With ``--check-body`` it also reads the PR body the skill writes --
``<git-dir>/prepare-pr-body.md``, with ``<git-dir>`` from
``git rev-parse --absolute-git-dir`` -- and checks it:

* **Accounting (hard).** Every changed *area* -- the unit the ``PR Scope`` step of ``pr-policy.yml`` counts,
  a module directory for ``src/kiro_crew/`` and ``website/src/``, the top-level
  component elsewhere -- must be named somewhere in the body, by the area itself,
  by a changed file's path (or a ``dir/file`` tail of it), or by a changed file's
  bare name when that name is unique in the diff and not generic. A name counts
  only on a token boundary (``src/kiro_crew/chat`` is not named by
  ``src/kiro_crew/chat_runner.py``, ``test`` is not named by ``## Tests``). An area
  the body never names is a change a reviewer is not told about; that is exit 20.
  The body path is fixed, not an argument: the script reads exactly one file,
  inside git's own directory, so there is nothing to point at anything else.
  Unknown arguments are an error (exit 2).
* **Length (hard).** The prose of ``## What changed`` -- fenced blocks, table rows
  and image lines excluded -- is counted against ``WORD_LIMIT``, the length the
  contract's "three short paragraphs at most" come to. Over it is exit 21. The
  accounting check already guarantees nothing is hidden, so a cap cannot cut a
  true fact -- only a restated one: the body says what changed for the reader
  and why; the diff is the evidence. Table rows there are bounded too, by
  ``TABLE_ROW_LIMIT`` -- the "eight rows" ceiling ``references/body-picture.md``
  sets for a picture -- so a recital cannot move into a table to dodge the count.
  A body with no ``## What changed`` section is left to the template check below.
* **Template (hard).** The repo's own ``.github/scripts/pr-description-check.sh``
  -- the script CI's PR Hygiene runs -- is read from ``origin/<base>``, never from
  the checkout, so a branch cannot weaken its own check, and run on the body.
  A failure prints that script's message; that is exit 22. A base without the
  script (another repo) skips it silently.
* **Sibling sweep (advisory until CI enforces it).** On a ``fix``/``revert`` title (the
  branch's first commit subject) the body's ``## Sibling sweep`` section is judged by
  ``.github/scripts/sibling_list_check.py``, also read from ``origin/<base>``. While CI's
  step is in warn mode the findings print and the exit stays 0; once the script turns red
  for this pull request, the same findings are exit 23. A base without the script skips it.

* **Proof line (advisory until CI enforces it).** On a ``fix`` title (the branch's first
  commit subject) the body's ``Proof:`` line must sit inside ``## Tests``.
  ``.github/scripts/proof_line_check.py``, also read from ``origin/<base>``, judges it, and
  compares it with ``<git-dir>/prepare-pr-prove.json`` -- the record ``prove.py`` writes --
  for the same tree, so a stale or invented line fails here though CI cannot see the
  record. While CI's step is in warn mode the findings print and the exit stays 0; once the
  script turns red for this pull request the same findings are exit 24. A base without the
  script skips it.

* **Gate proof (advisory).** A ``Gate proof:`` line in the body is a claim that
  ``pre_push_gate.py`` ran. It is checked against ``<git-dir>/prepare-pr-gate-proof.json``
  for HEAD's tree; a line the proof contradicts, or that has no proof behind it, is exit
  25. A body with no such line never fails: the proof is optional.

* **Pattern harvest.** On a ``fix``/``revert`` title the body needs a
  ``## Pattern harvest`` heading and a ``Rule candidate:`` or ``Not generalizable:``
  line, the rule CI's PR Hygiene step enforces inline in ``pr-hygiene.yml`` (so there is
  no script to run from the base). A miss prints CI's message and is exit 26. The
  three ``HARVEST_*`` patterns are that step's; a test fails if the workflow's change.

* **Real-machine verification.** When the base's PR template carries a
  ``## Real-machine verification`` section, the body's section must hold one of the two
  forms testing-conventions defines: an ``N/A -- <why>`` line, or a ``Machine:``,
  ``Before (...):``, ``After (...):`` and ``Cleanup:`` line each, every one with a value.
  A missing or empty section, the template's comment left as it is (or uncommented with
  its ``<...>`` slots unfilled), or a "Not run" note is exit 27. Whether the
  output really shows red then green is the reviewers' call; this checks only that the
  run was recorded. A base whose template has no such section skips it.

* **Adopted app wheel copy (hard).** ``.github/scripts/adopted_wheel_copy_check.py``, read
  from ``origin/<base>``, runs with the inputs PR Hygiene gives it: the change's
  name-status, the pin table at the merge base, the base tip and HEAD, the base tip and
  the body, every file path in them relative to the repository root. Any failure it
  reports prints CI's message and is exit 28: a pinned app's wheel copy changed with no
  ``App repo:`` line, a pin row added or changed with no ``Wheel-copy base:`` line or one
  the wheel copy has moved past, or a file added to a wheel copy core deleted. A base
  without the script skips it. On Windows, a Git batch launcher also warns and skips the
  local check; CI still runs it.

* **Take-away readers (hard).** ``.github/scripts/take_away_check.py``, read from
  ``origin/<base>``, gets the merge-base diff PR Hygiene gives it. A diff that hides,
  deletes, tightens or migrates something needs ``Reader:`` lines under
  ``## Backwards compatibility``; none is exit 29.

* **Evidence names this head (advisory until CI enforces it).**
  ``.github/scripts/pr_evidence_check.py``, read from ``origin/<base>``, compares the
  ``Before``/``After`` shas, the first frame's ``head`` caption and the status of an RFC
  with the history of HEAD, so run it after the commit the body describes. While CI's
  step is in warn mode the findings print and the exit stays 0; after that they are
  exit 30.

* **Screenshot evidence (hard).** The ``Screenshot Evidence`` step of ``pr-policy.yml``
  is inline in the workflow, so its path list and its three patterns are copied here and
  a test fails when the workflow's change. A visual frontend change whose body has no
  frame and no justified ``<!-- no-visual-delta -->`` marker is exit 31. The
  ``no-screenshots`` label cannot be seen from here.

The first two skip a base without the script, and warn and skip when the script cannot
run on this machine; CI still runs it.

A branch title git cannot read is exit 2 from the three checks that need it (sibling
sweep, proof line, Pattern harvest), never a skip or an exemption.

All checks run and print before any exit; when several breach, the lowest code wins.

Size and age signals are printed, never an exit code. ``! SIZE`` appears at
``SIZE_HINT_FILES`` changed files and says more at ``SIZE_STOP_FILES``, where CI's
``PR Size`` check (``.github/scripts/pr_size.py``) wants an owner's approval once it
is enforced. ``--age`` adds ``! AGE`` from ``gh pr view`` when the pull request has
been open ``AGE_HOURS`` hours; it is opt-in because it is the one call that leaves
the machine.

Usage:  python3 diff_signals.py [base-branch] [--check-body] [--age]
Exit:   0 printed / body passes | 20 unaccounted area(s) | 21 What changed too long |
        22 template sections missing | 23 Sibling sweep missing or malformed (when enforced) |
        24 Proof line missing, malformed or stale (when enforced) |
        25 a Gate proof: line the recorded proof contradicts |
        26 Pattern harvest heading or line missing on a fix/revert |
        27 Real-machine verification section missing, empty or not filled in |
        28 PR Hygiene's adopted-app wheel-copy check fails |
        29 a take-away diff without its Reader: lines |
        30 evidence that is a placeholder or names another head (when enforced) |
        31 a visual frontend change with no frame and no justified waiver |
        2 environment error
"""

import argparse
import importlib.machinery
import importlib.util
import ntpath
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone

# Each signal reads one field of every record in the change's name-status listing. A
# "path" pattern is searched in each path a record names, both paths of a rename, so
# ``^`` is where a path starts. A "status" pattern must match a record's whole status:
# its letter and any similarity score.
SIGNALS = [
    (
        "path",
        r"(^|/)(package\.json|requirements.*\.txt|Cargo\.toml|go\.mod|pom\.xml|"
        r"build\.gradle|setup\.(py|cfg)|pyproject\.toml)",
        "dependency/manifest changed - call out added/removed deps",
    ),
    (
        "path",
        r"(^|/)(package-lock\.json|yarn\.lock|Cargo\.lock|poetry\.lock|go\.sum)",
        "lockfile changed",
    ),
    ("path", r"(migrations?/|(^|/)migrate)", "database/migration change"),
    ("path", r"(^|/)\.github/workflows/", "CI workflow changed"),
    ("status", r"D", "files DELETED - call out removals"),
    ("status", r"R[0-9]*", "files RENAMED/moved"),
    (
        "path",
        r"(Dockerfile|\.tf$|\.ya?ml$|\.toml$|\.ini$|(^|/)config)",
        "config/infra file changed",
    ),
]

# Three short paragraphs at most, with room for a cross-cutting change; what it
# stops is the 800-word per-file recital. SKILL.md's PR description contract
# states the same number next to its paragraph rule; a test keeps the two equal.
WORD_LIMIT = 500

# Table rows (header and |---| separator not counted) allowed in What changed,
# summed over every table there. references/body-picture.md's "eight rows is the
# ceiling" for a picture; a test keeps the two equal.
TABLE_ROW_LIMIT = 8

# Size and age signals. Printed, never an exit code. A test keeps these equal to the
# thresholds in .github/scripts/pr_size.py, which is what CI's PR Size check judges
# (files, not lines: a 5,000-line split is usually fine, a change across hundreds of
# files is not).
SIZE_HINT_FILES = 150
SIZE_STOP_FILES = 250
AGE_HOURS = 168

# git prints every path with forward slashes, on every OS. These helpers split
# and join git's own output, never filesystem paths, so the separator is git's.
GIT_SEP = "/"

# The one body file --check-body reads, relative to `git rev-parse --absolute-git-dir`.
BODY_FILENAME = "prepare-pr-body.md"

# CI's template check, read from origin/<base> by --check-body.
TEMPLATE_CHECK = ".github/scripts/pr-description-check.sh"
# Windows, where the ``bash`` on PATH may be the WSL launcher instead of a shell.
IS_WINDOWS = os.name == "nt"

# CI's Sibling sweep check, read from origin/<base> by --check-body.
SIBLING_CHECK = ".github/scripts/sibling_list_check.py"

# CI's Proof line check, read from origin/<base> by --check-body, and the record
# prove.py writes for it to compare against (inside the git directory).
PROOF_CHECK = ".github/scripts/proof_line_check.py"
PROVE_RECORD = "prepare-pr-prove.json"

# CI's adopted-app wheel-copy check, read from origin/<base> by --check-body, and the
# pin table it reads at the merge base, the base tip and the head.
ADOPTED_CHECK = ".github/scripts/adopted_wheel_copy_check.py"
ADOPTION_PINS = "src/kiro_crew/apps/adoption-pins.json"
_WORKFLOW_ERROR = "::error::"

# CI's take-away and evidence checks, read from origin/<base> by --check-body. The first
# loads its git-name parser by path, from the same revision.
TAKE_AWAY_CHECK = ".github/scripts/take_away_check.py"
TAKE_AWAY_NEEDS = ("scripts/git_names.py",)
EVIDENCE_CHECK = ".github/scripts/pr_evidence_check.py"

# CI's Screenshot Evidence step, copied from .github/workflows/pr-policy.yml: the
# pathspecs of its diff, and its patterns (grep -qiE there, re.IGNORECASE per line here,
# with [[:space:]] spelled \s). A test pins each to the workflow.
VISUAL_PATHSPECS = (
    "website/src/components/**",
    "website/src/pages/**",
    "website/src/apps/**",
    ":(glob)website/src/**/*.css",
    "website/index.html",
    ":(exclude)website/src/**/*.test.ts",
    ":(exclude)website/src/**/*.test.tsx",
    ":(exclude)website/src/test/**",
    ":(exclude)website/src/**/*.d.ts",
)
FRAME_RE = r"!\[[^]]*\]\([^)]+\)|<img[\s]|<video[\s]|temp-screenshots/|user-attachments/"
NO_VISUAL_DELTA = "<!-- no-visual-delta -->"
WHY_NO_FRAME_RE = r"why no screenshots?:(\*\*)?[\s]*\**[^*\s]"

# CI's Pattern harvest rule, copied from PR Hygiene in .github/workflows/pr-hygiene.yml
# (grep -qiE there, re.IGNORECASE | re.MULTILINE here). A test pins each to the workflow.
HARVEST_TITLE_RE = r"^(fix|revert)([(!:]|$)"
HARVEST_HEADING_RE = r"^##+ *Pattern harvest"
HARVEST_LINE_RE = r"^ *(Rule candidate|Not generalizable) *:"

# The Real-machine verification section, read from the base's PR template; the
# template's own comment shows the lines. A test pins each label to the template.
PR_TEMPLATE = ".github/PULL_REQUEST_TEMPLATE.md"
RMV_HEADING = "## Real-machine verification"
RMV_LABELS = ("Machine", "Before", "After", "Cleanup")
# A line that starts with the label, in a list item or in bold if need be:
# "- **Before (main ab12):** `cmd` -> x". Text between the label and its colon (the sha)
# is allowed, and the value may sit on the same line or on the lines below it.
_RMV_FIELD_RE = re.compile(
    r"^[ \t]*(?:[-*+][ \t]+)?\**({})\b[^:\n]*:(.*)$".format("|".join(RMV_LABELS))
)
_RMV_NA_RE = re.compile(r"\AN/A[ \t]*(?:--|\u2014|\u2013|:)", re.IGNORECASE)
_HTML_COMMENT_RE = re.compile(r"<!--.*?(?:-->|\Z)", re.DOTALL)
# The template's "<EC2 type or your computer>" slots: a value made only of these, with
# no word left beside them, was copied out of the comment and never filled in.
_RMV_PLACEHOLDER_RE = re.compile(r"<[^<>\n]*>")
# What a closed, non-empty fenced block reads as: a value, never a label or a heading.
_RMV_FENCE_MARK = "[fenced block]"

# Bare file names that appear in many places at once; naming one of these does
# not tell the reader WHICH one changed, so it never satisfies the accounting.
GENERIC_BASENAMES = {
    "__init__.py",
    "index.ts",
    "index.tsx",
    "index.js",
    "index.html",
    "SKILL.md",
    "README.md",
    "conftest.py",
    "package.json",
    "types.ts",
    "utils.ts",
    "utils.py",
}


def run(args, env=None):
    """Run a command; return (returncode, stdout, stderr). argv[0] is vetted by ``_tool_argv``."""
    argv, refused = _tool_argv().resolve(args)
    if refused:
        return refused
    try:
        if "-z" in args:
            # Bytes, decoded here: text mode turns a CR inside a name into a newline.
            raw = subprocess.run(argv, capture_output=True, env=env)
            stderr = raw.stderr.decode("utf-8", "replace")
            return raw.returncode, raw.stdout.decode("utf-8", "replace"), stderr
        p = subprocess.run(
            argv, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env
        )
        return p.returncode, p.stdout, p.stderr
    except OSError as exc:
        return 127, "", "{}: {}".format(args[0], exc)


def parse_git(args):
    """``run`` for a git call whose output is parsed: the pinned output config of
    ``_tool_argv.git_output``, in an environment that cannot undo it."""
    tool = _tool_argv()
    return run(tool.git_output(args), env=tool.git_output_env(os.environ))


def err(msg):
    sys.stderr.write(msg + "\n")


def remote_ref(base):
    """The ref the remote base lives at.  The short ``origin/<base>`` resolves a
    local branch, tag or other ref of that name first, and git only warns."""
    return _base_ref().ORIGIN_REFS + base


def area_of(path):
    """The reviewer-sized unit a path belongs to; mirrors the PR Scope awk in pr-policy.yml.

    ``src/kiro_crew/a/b/c.py`` -> ``src/kiro_crew/a``; ``website/src/a/b.ts`` ->
    ``website/src/a``; anything else -> its first path component (a top-level file
    is its own area).

    One deliberate difference from the workflow: it excludes
    ``src/kiro_crew/_vendor/**`` and ``temp-screenshots/**`` from its line COUNT,
    while this accounting keeps them. A stray vendor or screenshot edit is exactly
    the kind of change a body should have to name.
    """
    parts = path.split(GIT_SEP)
    if len(parts) >= 3 and (parts[:2] == ["src", "kiro_crew"] or parts[:2] == ["website", "src"]):
        return GIT_SEP.join(parts[:3])
    return parts[0]


def size_signal(file_count):
    """The ``! SIZE`` line for a diff of ``file_count`` files, or None under the hint."""
    if file_count >= SIZE_STOP_FILES:
        return (
            "! SIZE: {} files (CI's PR Size limit is {}) - an owner approves with "
            "`/pr-size approve: <reason>`; or split along a seam, or land it today".format(
                file_count, SIZE_STOP_FILES
            )
        )
    if file_count >= SIZE_HINT_FILES:
        return (
            "! SIZE: {} files (hint at {}, PR Size limit {}) - split along a seam "
            "or land it today".format(file_count, SIZE_HINT_FILES, SIZE_STOP_FILES)
        )
    return None


def hours_open(created_at, now):
    """Whole hours from an ISO-8601 ``created_at`` (``Z`` suffix allowed) to ``now``."""
    text = created_at.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    created = datetime.fromisoformat(text)
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    return max(0, int((now - created).total_seconds() // 3600))


def age_signal(hours):
    """The ``! AGE`` line for a pull request open ``hours`` hours, or None."""
    if hours >= AGE_HOURS:
        return (
            "! AGE: open {} h ({}+ days) - merge, split or close; waiting for review "
            "is not your fault, so ask an owner which".format(hours, AGE_HOURS // 24)
        )
    return None


def pr_created_at():
    """``createdAt`` of this branch's pull request, or None (no gh, no PR, no network)."""
    rc, out, _ = run(["gh", "pr", "view", "--json", "createdAt", "--jq", ".createdAt"])
    return out.strip() if rc == 0 and out.strip() else None


def git_unquoted(name):
    """The name git prints as ``name``: a C-quoted spelling decoded, any other as it is.

    git quotes a name holding a control character (a TAB among them, so name-status
    columns still split on TAB), a double quote, a backslash or, with core.quotePath
    on as it is by default, a non-ASCII byte: ``"src/caf\\303\\251.py"``.
    """
    raw = _tool_argv().git_unquoted_bytes(name)
    return name if raw is None else raw.decode("utf-8", "replace")


#: Besides the ASCII controls: DEL, and the code points str.splitlines() also ends a
#: line at. Each is printed as the octal UTF-8 bytes git writes for it.
_LINE_BREAKING = frozenset("\x7f\x85\u2028\u2029")


def shown(name):
    """*name* for a line of output: ``scripts/git_names.shown``, copied because the
    skill's scripts load alone (a test keeps the two equal). C-quoted as git quotes
    it when it holds a control character or a code point that ends a line, or starts
    with a double quote, else as it is."""
    if not name.startswith('"') and not any(ord(c) < 0x20 or c in _LINE_BREAKING for c in name):
        return name
    letters = {code: letter for letter, code in _tool_argv().C_LETTER_ESCAPES.items()}
    out = []
    for c in name:
        code = ord(c)
        if code in letters:
            out.append("\\" + letters[code])
        elif code < 0x20 or c in _LINE_BREAKING:
            out.extend("\\{:03o}".format(byte) for byte in c.encode("utf-8"))
        else:
            out.append(c)
    return '"' + "".join(out) + '"'


def changed_paths(name_status):
    """Paths touched by a ``git diff --name-status`` listing (renames give both sides)."""
    paths: list[str] = []
    for line in name_status.split("\n"):  # not splitlines: a name can hold U+2028
        cols = line.split("\t")
        if len(cols) < 2:
            continue
        paths.extend(git_unquoted(c) for c in cols[1:] if c)
    return paths


def name_status_records(listing):
    """``(status, [path, ...])`` for each record of a ``git diff --name-status -z`` listing.

    ``-z`` prints every name as it is, never C-quoted, so a name holding a TAB, a
    newline or a non-ASCII byte arrives whole. A rename or copy record names its old
    path and then its new one; every other record names one path.
    """
    fields = listing.split("\0")
    records: list[tuple[str, list[str]]] = []
    at = 0
    while at < len(fields) and fields[at]:
        width = 2 if fields[at].startswith(("R", "C")) else 1
        records.append((fields[at], fields[at + 1 : at + 1 + width]))
        at += 1 + width
    return records


def raised_signals(records):
    """The message of each ``SIGNALS`` entry that a name-status record raises, in table order.

    A path is searched on its own, without ``re.MULTILINE``: in a name that holds a
    newline, ``^`` still means the start of the path.
    """
    raised: list[str] = []
    for field, pattern, message in SIGNALS:
        if field == "status":
            hit = any(re.fullmatch(pattern, status) for status, _ in records)
        else:
            hit = any(
                re.search(pattern, path, re.IGNORECASE) for _, paths in records for path in paths
            )
        if hit:
            raised.append(message)
    return raised


def _named(needle, body):
    """True when ``needle`` occurs in ``body`` as a whole path token.

    A path character may precede it (``a/b/c`` names ``b/c``) and a ``/`` may follow
    it (a deeper path inside an area still names the area), but a word, dot or
    dash character on either side means a different name that merely shares a
    prefix or suffix (a sentence-ending ``.`` after it is fine): ``src/kiro_crew/chat`` is not named by
    ``src/kiro_crew/chat_runner.py``, ``chat.py`` is not named by ``mychat.py`` or
    ``chat.py.bak``, and the area ``test`` is not named by the heading ``Tests``.
    """
    pattern = r"(?<![\w.-])" + re.escape(needle) + r"(?![\w-]|\.\w)"
    return re.search(pattern, body) is not None


def _path_tails(path):
    """Every ``dir/.../file`` suffix of a path that still carries a directory."""
    parts = path.split(GIT_SEP)
    return [GIT_SEP.join(parts[i:]) for i in range(len(parts) - 1)]


def unaccounted_areas(paths, body):
    """Areas of ``paths`` the body never names. Returns [(area, [paths...]), ...]."""
    by_area: dict[str, list[str]] = {}
    for p in paths:
        by_area.setdefault(area_of(p), []).append(p)
    basename_counts: dict[str, int] = {}
    for p in paths:
        b = os.path.basename(p)
        basename_counts[b] = basename_counts.get(b, 0) + 1

    missing = []
    for area in sorted(by_area):
        files = by_area[area]
        if _named(area, body):
            continue
        named = False
        for p in files:
            # A body may name a control-character file in the spelling git prints.
            if _named(shown(p), body) or any(_named(tail, body) for tail in _path_tails(p)):
                named = True
                break
            b = os.path.basename(p)
            if b not in GENERIC_BASENAMES and basename_counts[b] == 1 and _named(b, body):
                named = True
                break
        if not named:
            missing.append((area, files))
    return missing


class _NoBytecodeSourceLoader(importlib.machinery.SourceFileLoader):
    """Load shipped source normally while suppressing cache writes."""

    def get_code(self, fullname):
        path = self.get_filename(fullname)
        return self.source_to_code(self.get_data(path), path)

    def set_data(self, path, data, *, _mode=0o666):
        return None


_SIBLINGS: dict = {}


def _sibling(filename, name):
    """A module beside this script, loaded once without bytecode writes."""
    if filename not in _SIBLINGS:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), filename)
        loader = _NoBytecodeSourceLoader(name, path)
        spec = importlib.util.spec_from_loader(loader.name, loader)
        if spec is None:  # pragma: no cover - defensive
            raise RuntimeError("cannot import kirocrew-prepare-pr sibling: " + path)
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)
        _SIBLINGS[filename] = module
    return _SIBLINGS[filename]


def _review_contract():
    """The shared contract module beside this script (the one fence reader), loaded once."""
    return _sibling("_review_contract.py", "_prepare_pr_diff_signals_contract")


def _tool_argv():
    """The shared argv[0] resolver and batch-launcher guard, loaded once."""
    return _sibling("_tool_argv.py", "_prepare_pr_diff_signals_tool_argv")


def _base_ref():
    """How a base argument is read, the same in every prepare-pr script, loaded once."""
    return _sibling("_base_ref.py", "_prepare_pr_diff_signals_base_ref")


def _what_changed_unfenced(body):
    """The ``## What changed`` section with fenced blocks removed, or None if absent."""
    m = re.search(r"^## +What changed[^\n]*\n(.*?)(?=^## |\Z)", body, re.MULTILINE | re.DOTALL)
    if not m:
        return None
    return _review_contract().drop_fenced_blocks(m.group(1))


_TABLE_SEPARATOR = re.compile(r"^\|?[ \t]*:?-+:?[ \t]*(\|[ \t]*:?-+:?[ \t]*)*\|?[ \t]*$")


def what_changed_table_rows(body):
    """Table rows in ``## What changed``, outside fences; headers and separators excluded.

    Each ``|---|`` separator marks the row above it as a header. Returns None when
    the body has no such section.
    """
    section = _what_changed_unfenced(body)
    if section is None:
        return None
    rows = 0
    for line in section.splitlines():
        s = line.strip()
        if not s.startswith("|"):
            continue
        if _TABLE_SEPARATOR.match(s):
            rows -= 1  # the line above was the header, not a row
        else:
            rows += 1
    return max(rows, 0)


def what_changed_prose(body):
    """The ``## What changed`` section with fences, table rows and image lines removed.

    Returns None when the body has no such section (template absent or renamed).
    """
    section = _what_changed_unfenced(body)
    if section is None:
        return None
    kept = []
    for line in section.splitlines():
        s = line.strip()
        if s.startswith("|") or s.startswith("!["):
            continue
        if s.startswith("<!--") and s.endswith("-->"):
            continue
        kept.append(line)
    return "\n".join(kept)


def word_count(text):
    return len(text.split())


def body_path(gitdir):
    """The one file ``--check-body`` reads: ``BODY_FILENAME`` inside the git directory."""
    return os.path.join(gitdir, BODY_FILENAME)


def check_body(body, name_status, word_limit=WORD_LIMIT):
    """Run both checks; print findings; return the exit code (0, 20 or 21)."""
    print()
    print("=== Body check ===")
    missing = unaccounted_areas(changed_paths(name_status), body)
    for area, files in missing:
        print("UNACCOUNTED {} - body names none of:".format(shown(area)))
        for f in files:
            print("    " + shown(f))
    prose = what_changed_prose(body)
    too_long = False
    if prose is None:
        # The template check (exit 22) already fails this body; not a second gate.
        print("WARN: no '## What changed' section found - length check skipped")
    else:
        rows = what_changed_table_rows(body)
        if rows > TABLE_ROW_LIMIT:
            too_long = True
            print(
                "TOO MANY ROWS: What changed has {} table rows (limit {}) - a picture shows "
                "only the delta; move the walkthrough out, the diff is the evidence".format(
                    rows, TABLE_ROW_LIMIT
                )
            )
        n = word_count(prose)
        if n > word_limit:
            too_long = True
            print(
                "TOO LONG: What changed is {} words of prose (limit {}) - compress: say what "
                "changed for the reader and why; the diff is the evidence".format(n, word_limit)
            )
        else:
            print("What changed: {} words of prose (limit {})".format(n, word_limit))
    if missing:
        print(
            "{} unaccounted area(s): name the change in the body, or drop it from the diff".format(
                len(missing)
            )
        )
        return 20
    print("every changed area is named in the body")
    if too_long:
        return 21
    return 0


def gate_proof_check(body, gitdir):
    """Return 25 when a ``Gate proof:`` line in ``body`` contradicts the recorded proof, else 0.

    ``pre_push_gate.py`` owns the proof format, so it is loaded from beside this script.
    Without a ``Gate proof:`` line, or without that script, there is nothing to contradict.
    """
    if "Gate proof:" not in body:
        return 0
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pre_push_gate.py")
    previous, sys.dont_write_bytecode = sys.dont_write_bytecode, True  # no __pycache__ here
    try:
        spec = importlib.util.spec_from_file_location("pre_push_gate", path)
        if spec is None or spec.loader is None:
            raise ImportError(path)
        gate = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gate)
    except (AttributeError, ImportError, OSError, SyntaxError):
        return 0
    finally:
        sys.dont_write_bytecode = previous
    tree = run(["git", "rev-parse", "HEAD:"])[1].strip()
    problem = gate.contradiction(body, gitdir, tree)
    if problem:
        print("GATE PROOF: {} - fix the line or delete it; the proof is optional".format(problem))
        return 25
    return 0


def branch_title(base):
    """The branch's first commit subject (the PR title CI checks), or None when git fails.

    No ``%`` here, and ``HEAD:`` rather than ``HEAD^{tree}`` for the tree: ``_tool_argv``
    refuses a cmd.exe metacharacter in any argument when git is a batch launcher. A
    failed read is an environment error to each check, never a pass.
    ``--no-show-signature``: under ``log.showSignature`` a signed commit's
    verification lines come first, where the subject is read.
    """
    rng = remote_ref(base) + "..HEAD"
    argv = ["git", "log", "--no-show-signature", "--reverse", "--no-decorate", "--pretty=oneline"]
    rc, out, stderr = run([*argv, rng])
    if rc != 0:
        err("ERROR: cannot read the branch's first commit subject: " + stderr.strip())
        return None
    lines = out.splitlines()
    return lines[0].partition(" ")[2].strip() if lines else ""


def harvest_problem(title, body):
    """CI's Pattern harvest message for ``title``/``body``, or None when it passes."""
    flags = re.IGNORECASE | re.MULTILINE
    if not re.search(HARVEST_TITLE_RE, title, re.IGNORECASE):
        return None
    if not re.search(HARVEST_HEADING_RE, body, flags):
        return "Fix/revert PRs must carry a '## Pattern harvest' section."
    if not re.search(HARVEST_LINE_RE, body, flags):
        return "The Pattern harvest section must contain a 'Rule candidate:' or 'Not generalizable:' line."
    return None


def harvest_check(body, base):
    """Apply CI's Pattern harvest rule to ``body``; return 0, 26, or 2 (title unreadable)."""
    title = branch_title(base)
    if title is None:
        return 2
    problem = harvest_problem(title, body)
    if problem:
        print("PATTERN HARVEST: " + problem)
        return 26
    return 0


def real_machine_problem(body):
    """What is wrong with ``body``'s Real-machine verification section, or None.

    HTML comments and the lines of fenced blocks (an unclosed one to the end of the
    body) are dropped first, so the template's commented example lines, or a label or
    heading quoted in a fence, never count as a record. Each field needs a value of its
    own, on its line or the lines below, where a closed fenced block of output counts;
    a label with nothing but blanks or template placeholders after it is not filled in.
    """
    contract = _review_contract()
    kept = []
    fence = None
    fenced_text = False
    for line in contract.split_lines(body):
        if fence is None:
            fence = contract.fence_opening(line)
            if fence is None:
                kept.append(line)
            fenced_text = False
        elif contract.is_closing_fence(line, fence[0], fence[1]):
            # A closed block's lines never count as labels or headings, but its text is
            # the value of the label above it (pasted terminal output).
            if fenced_text:
                kept.append(_RMV_FENCE_MARK)
            fence = None
        else:
            fenced_text = fenced_text or bool(line.strip())
    text = _HTML_COMMENT_RE.sub("", "\n".join(kept))
    m = re.search(
        r"^ {0,3}" + re.escape(RMV_HEADING) + r"[^\n]*\n?(.*?)(?=^ {0,3}#{1,2}[ \t]|\Z)",
        text,
        re.IGNORECASE | re.MULTILINE | re.DOTALL,
    )
    if not m:
        return "no '{}' section".format(RMV_HEADING)
    section = m.group(1).strip()
    if not section:
        return "the section is empty"

    def filled(value):
        return re.search(r"\w", _RMV_PLACEHOLDER_RE.sub("", value)) is not None

    na = _RMV_NA_RE.match(section)
    if na:
        return None if filled(section[na.end() :]) else "the N/A line gives no reason"
    values: dict[str, str] = {}
    label = None
    for line in section.splitlines():
        field = _RMV_FIELD_RE.match(line)
        if field:
            label = field.group(1)
            values[label] = values.get(label, "") + field.group(2)
        elif label:
            values[label] += "\n" + line
    missing = [label for label in RMV_LABELS if label not in values]
    if missing:
        return "no {} line".format(", ".join(label + ":" for label in missing))
    empty = [label for label in RMV_LABELS if not filled(values[label])]
    if empty:
        return "nothing after {}".format(", ".join(label + ":" for label in empty))
    return None


def real_machine_check(body, base):
    """Return 27 when the body's Real-machine verification section is not filled in, else 0.

    Applies only when the base's PR template carries the section; another repo skips it.
    """
    rc, template, _ = run(["git", "show", "{}:{}".format(remote_ref(base), PR_TEMPLATE)])
    if rc != 0 or not re.search(
        r"^" + re.escape(RMV_HEADING), template, re.IGNORECASE | re.MULTILINE
    ):
        return 0
    problem = real_machine_problem(body)
    if problem is None:
        return 0
    print(
        "REAL-MACHINE VERIFICATION: {} - run the loop in testing-conventions "
        "(Real-machine verification) and record Machine, Before, After and Cleanup, or "
        "write 'N/A -- <what in the diff runs nothing>'. No machine to run it on is a "
        "question for the user, not a 'Not run' line".format(problem)
    )
    return 27


def _bash_from_absolute_path():
    """Resolve bash without searching the current directory or relative PATH entries."""
    if not IS_WINDOWS:
        return _tool_argv().which("bash"), False
    launcher_dirs = {
        ntpath.normcase(ntpath.normpath(path))
        for path in (
            ntpath.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32"),
            ntpath.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WindowsApps"),
        )
    }
    exts = [ext for ext in (os.environ.get("PATHEXT") or ".COM;.EXE;.BAT;.CMD").split(";") if ext]
    launcher_found = False
    for entry in os.environ.get("PATH", "").split(";"):
        if not entry or not ntpath.isabs(entry):
            continue
        is_launcher_dir = ntpath.normcase(ntpath.normpath(entry)) in launcher_dirs
        for ext in exts:
            found = shutil.which(ntpath.join(entry, "bash" + ext))
            if not found:
                continue
            if is_launcher_dir:
                launcher_found = True
                break
            return found, launcher_found
    return None, launcher_found


class _GitBatchLauncherError(OSError):
    """Git resolved to a batch launcher that a base-ref script must not start."""


def _checkout_script_env(top, gitdir, **values):
    """Environment for a base-ref script whose nested git must never come from the checkout.

    PATH is the resolved git's directory, then the inherited absolute entries (a git
    shim may start other programs); the Python child writes UTF-8, as it is decoded.
    """
    tool = _tool_argv()
    git_argv, refused = tool.resolve(["git"])
    if refused:
        raise OSError(refused[2])
    git_path = os.path.abspath(git_argv[0])
    if os.name == "nt" and git_path.lower().endswith((".cmd", ".bat")):
        raise _GitBatchLauncherError("git resolved to a batch launcher")
    if os.name == "nt" and not git_path.lower().endswith(".exe"):
        raise OSError("git did not resolve to an executable .exe file")
    inherited = os.environ.get("PATH", "").split(os.pathsep)
    search = [os.path.dirname(git_path)] + [d for d in inherited if d and os.path.isabs(d)]
    return dict(
        tool.git_output_env(os.environ),
        GIT_DIR=os.path.abspath(gitdir),
        GIT_WORK_TREE=os.path.abspath(top),
        PATH=os.pathsep.join(search),
        PYTHONIOENCODING="utf-8",
        **values,
    )


def _inside_work_tree(path, top):
    """Whether ``path`` resolves to ``top`` or one of its descendants."""
    resolved_path = os.path.normcase(os.path.realpath(path))
    resolved_top = os.path.normcase(os.path.realpath(top))
    try:
        return os.path.commonpath([resolved_path, resolved_top]) == resolved_top
    except ValueError:
        return False


def template_check(body, base):
    """Run the base ref's ``TEMPLATE_CHECK`` on ``body``; return 0 or 22.

    Absent on the base (another repo) is a silent skip.
    """
    rc, script, _ = run(["git", "show", "{}:{}".format(remote_ref(base), TEMPLATE_CHECK)])
    if rc != 0:
        return 0
    bash, wsl_launcher = _bash_from_absolute_path()
    if not bash:
        if wsl_launcher:
            print(
                "WARN: only the WSL bash launcher is on PATH - template check skipped; CI still runs it"
            )
        else:
            print("WARN: bash not found - template check skipped; CI still runs it")
        return 0
    with tempfile.TemporaryDirectory() as tmp:
        script_path = os.path.join(tmp, "check.sh")
        out_path = os.path.join(tmp, "out")
        with open(script_path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(script)
        env = dict(os.environ, PR_BODY=body, PR_DRAFT="false", GITHUB_OUTPUT=out_path)
        env.setdefault("GITHUB_REPOSITORY", "")
        try:
            subprocess.run([bash, script_path], cwd=tmp, env=env, capture_output=True)
            with open(out_path, encoding="utf-8", errors="replace") as fh:
                out = fh.read()
        except OSError as exc:
            print("WARN: cannot run {} ({}) - template check skipped".format(TEMPLATE_CHECK, exc))
            return 0
    if "conclusion=failure" not in out.splitlines():
        print("PR template: required sections present")
        return 0
    m = re.search(r"^title=(.*)$", out, re.MULTILINE)
    print("TEMPLATE: " + (m.group(1) if m else "the body fails " + TEMPLATE_CHECK))
    # The summary's bullets name what is missing; its prose addresses a PR page.
    for line in out.splitlines():
        if line.startswith("- "):
            print("    " + line)
    return 22


def sibling_check(body, base):
    """Run the base ref's ``SIBLING_CHECK`` on ``body``; return 0, 23, or 2 (title unreadable).

    The script prints its findings and exits 1 only when it is enforcing, so a
    warn-mode finding is shown here and never stops the loop. Absent on the base
    (another repo, or before the check landed) is a silent skip.
    """
    rc, script, _ = run(["git", "show", "{}:{}".format(remote_ref(base), SIBLING_CHECK)])
    if rc != 0:
        return 0
    # The pull request title is the squash message of a one-commit branch; with the
    # permitted second (mechanical) commit it is still the first commit's subject.
    title = branch_title(base)
    if title is None:
        return 2
    merge_base = run(["git", "merge-base", remote_ref(base), "HEAD"])[1].strip()
    head = run(["git", "rev-parse", "HEAD"])[1].strip()
    top = run(["git", "rev-parse", "--show-toplevel"])[1].removesuffix("\n")
    gitdir = run(["git", "rev-parse", "--absolute-git-dir"])[1].removesuffix("\n")
    if not (title and merge_base and head and top and gitdir):
        print(
            "WARN: cannot resolve HEAD, the merge-base, the work tree root or the git "
            "directory - sibling sweep check skipped"
        )
        return 0
    try:
        env = _checkout_script_env(
            top,
            gitdir,
            PR_TITLE=title,
            PR_BODY=body,
            MERGE_BASE=merge_base,
            HEAD_SHA=head,
        )
    except OSError as exc:
        print("WARN: cannot run {} ({}) - sibling sweep check skipped".format(SIBLING_CHECK, exc))
        return 0
    env.pop("GITHUB_ACTIONS", None)  # plain lines here, not workflow annotations
    env.pop("PR_CREATED_AT", None)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            script_path = os.path.join(tmp, "sibling_list_check.py")
            with open(script_path, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(script)
            # The script's git drops GIT_DIR and finds the repository from its cwd. Windows
            # searches the cwd for a program before PATH, so there it is this folder via a
            # gitfile; elsewhere the work tree root, where safe.directory trust applies.
            cwd = top
            if IS_WINDOWS:
                with open(os.path.join(tmp, ".git"), "w", encoding="utf-8", newline="\n") as fh:
                    fh.write("gitdir: {}\n".format(os.path.abspath(gitdir)))
                cwd = tmp
            p = subprocess.run(
                [sys.executable, script_path],
                cwd=cwd,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
    except OSError as exc:  # the temp folder, a write, or the child's start
        print("WARN: cannot run {} ({}) - sibling sweep check skipped".format(SIBLING_CHECK, exc))
        return 0
    for line in p.stdout.splitlines():
        print(line)
    if p.returncode == 1:
        return 23
    if p.returncode != 0:
        print("WARN: {} could not run ({}) - skipped".format(SIBLING_CHECK, p.stderr.strip()))
    return 0


def proof_check(body, base, gitdir):
    """Run the base ref's ``PROOF_CHECK`` on ``body``; return 0, 24, or 2 (title unreadable).

    The script prints its findings and exits 1 only when it is enforcing, so a
    warn-mode finding is shown here and never stops the loop. Absent on the base
    (another repo, or before the check landed) is a silent skip.
    """
    rc, script, _ = run(["git", "show", "{}:{}".format(remote_ref(base), PROOF_CHECK)])
    if rc != 0:
        return 0
    # The pull request title is the squash message of a one-commit branch; with the
    # permitted second (mechanical) commit it is still the first commit's subject.
    title = branch_title(base)
    if title is None:
        return 2
    tree = run(["git", "rev-parse", "HEAD:"])[1].strip()
    if not (title and tree):
        print("WARN: cannot resolve HEAD - proof line check skipped")
        return 0
    with tempfile.TemporaryDirectory() as tmp:
        script_path = os.path.join(tmp, "proof_line_check.py")
        with open(script_path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(script)
        env = dict(
            os.environ,
            PR_TITLE=title,
            PR_BODY=body,
            TREE_ID=tree,
            PROVE_RECORD=os.path.join(gitdir, PROVE_RECORD),
            PYTHONIOENCODING="utf-8",
        )
        env.pop("GITHUB_ACTIONS", None)  # plain lines here, not workflow annotations
        env.pop("PR_CREATED_AT", None)
        try:
            p = subprocess.run(
                [sys.executable, script_path],
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
        except OSError as exc:
            print("WARN: cannot run {} ({}) - proof line check skipped".format(PROOF_CHECK, exc))
            return 0
    for line in p.stdout.splitlines():
        print(line)
    if p.returncode == 1:
        return 24
    if p.returncode != 0:
        print("WARN: {} could not run ({}) - skipped".format(PROOF_CHECK, p.stderr.strip()))
    return 0


def _pins_bytes(top, revision):
    """The bytes of ``ADOPTION_PINS`` at ``revision``, as CI copies them undecoded for
    the check's own UTF-8 read, or b"" when that revision has no such table."""
    listed = parse_git(["git", "-C", top, "ls-tree", "--name-only", revision, "--", ADOPTION_PINS])
    if listed[0] != 0:
        # An unreadable tree is not an absent table: the check would pass unpinned.
        raise OSError("git ls-tree {}: {}".format(revision, listed[2].strip()))
    if not listed[1].strip():
        return b""
    tool = _tool_argv()
    spec = "{}:{}".format(revision, ADOPTION_PINS)
    argv, refused = tool.resolve(["git", "-C", top, "show", spec])
    if refused:
        raise OSError(refused[2])
    blob = subprocess.run(argv, capture_output=True, env=tool.git_output_env(os.environ))
    if blob.returncode != 0:
        stderr = blob.stderr.decode("utf-8", "replace").strip()
        raise OSError("git show {}: {}".format(spec, stderr))
    return blob.stdout


def adopted_wheel_copy_check(body, base):
    """Run the base ref's ``ADOPTED_CHECK`` as PR Hygiene does; return 0, 28 or 2.

    The same inputs as the workflow step: the merge base to HEAD name-status without
    renames, the pin table at the merge base, the base tip and HEAD (an empty file for a
    revision without one), ``BASE_TIP`` and ``PR_BODY``. Absent on the base (another
    repo, or before the check landed) is a silent skip. A Git batch launcher on Windows
    warns and skips this local check because the child must not start it; CI still runs
    the check.

    Every path the step and the script name is relative to the repository root, as on
    the runner. When the script runs, it starts from its extracted directory with git
    pinned to the repository, so its nested program lookup never starts in the checkout.
    """
    rc, script, stderr = run(["git", "show", "{}:{}".format(remote_ref(base), ADOPTED_CHECK)])
    if rc != 0:
        # --full-tree: ls-tree reads a path relative to the current directory.
        listed = parse_git(
            ["git", "ls-tree", "--full-tree", "--name-only", remote_ref(base), "--", ADOPTED_CHECK]
        )
        if listed[0] == 0 and not listed[1].strip():
            return 0  # absent on the base
        err(
            "ERROR: cannot read {} from {}: {}".format(
                ADOPTED_CHECK, remote_ref(base), stderr.strip()
            )
        )
        return 2
    merge_base = run(["git", "merge-base", remote_ref(base), "HEAD"])[1].strip()
    tip = run(["git", "rev-parse", remote_ref(base)])[1].strip()
    head = run(["git", "rev-parse", "HEAD"])[1].strip()
    top = run(["git", "rev-parse", "--show-toplevel"])[1].removesuffix("\n")
    gitdir = run(["git", "rev-parse", "--absolute-git-dir"])[1].removesuffix("\n")
    if not (merge_base and tip and head and top and gitdir):
        err(
            "ERROR: cannot resolve HEAD, the base tip, the merge-base, the work tree root "
            "or the git directory for " + ADOPTED_CHECK
        )
        return 2
    try:
        env = _checkout_script_env(top, gitdir, PR_BODY=body, BASE_TIP=tip)
    except _GitBatchLauncherError:
        print(
            "WARN: git resolved to a batch launcher - adopted-app wheel-copy check "
            "skipped; CI still runs it"
        )
        return 0
    except OSError as exc:
        err("ERROR: cannot resolve git for {}: {}".format(ADOPTED_CHECK, exc))
        return 2
    rc, changes, stderr = parse_git(
        ["git", "-C", top, "diff", "--name-status", "--no-renames", merge_base, head]
    )
    if rc != 0:
        err("ERROR: cannot list the change for {}: {}".format(ADOPTED_CHECK, stderr.strip()))
        return 2
    try:
        pin_blobs = [_pins_bytes(top, rev) for rev in (merge_base, tip, head)]
    except OSError as exc:
        err("ERROR: cannot read {} for {}: {}".format(ADOPTION_PINS, ADOPTED_CHECK, exc))
        return 2
    try:
        with tempfile.TemporaryDirectory() as tmp:
            if _inside_work_tree(tmp, top):
                err(
                    "ERROR: cannot run {} from a temporary directory inside the work tree: "
                    "{}".format(ADOPTED_CHECK, os.path.realpath(tmp))
                )
                return 2
            script_path = os.path.join(tmp, "adopted_wheel_copy_check.py")
            names = ("changes", "pins-0", "pins-1", "pins-2")
            files = [os.path.join(tmp, name) for name in names]
            for path, text in ((script_path, script), (files[0], changes)):
                with open(path, "w", encoding="utf-8", newline="\n") as fh:
                    fh.write(text)
            for path, blob in zip(files[1:], pin_blobs):
                with open(path, "wb") as fh:
                    fh.write(blob)
            p = subprocess.run(
                [sys.executable, script_path, *files],
                cwd=tmp,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
    except OSError as exc:  # the temp folder, an input write, or the child's start
        err("ERROR: cannot run {} ({})".format(ADOPTED_CHECK, exc))
        return 2
    for line in p.stdout.splitlines():
        if line.startswith(_WORKFLOW_ERROR):
            line = "ADOPTED APP: " + line[len(_WORKFLOW_ERROR) :]
        print(line)
    if p.returncode == 0:
        return 0
    if p.returncode == 1:
        # CI fails the step on any exit 1, a traceback included, so this does too.
        if p.stderr.strip():
            err(p.stderr.strip())
        return 28
    err("ERROR: {} exited {}: {}".format(ADOPTED_CHECK, p.returncode, p.stderr.strip()))
    return 2


def _base_script(names, base, args=(), **values):
    """Run the base ref's ``names[0]`` outside the checkout; ``(rc, stdout, stderr)``, or None.

    ``names`` are written under a temporary folder at their repository paths, so a script
    that loads a sibling by path finds that same revision of it. ``args`` maps a file
    name to the bytes the script is given in that file. None is a skip: the base has no
    such script (silent), or this machine cannot run it (a WARN line).
    """
    texts = {}
    for name in names:
        rc, text, _ = run(["git", "show", "{}:{}".format(remote_ref(base), name)])
        if rc != 0:
            return None
        texts[name] = text
    top = run(["git", "rev-parse", "--show-toplevel"])[1].removesuffix("\n")
    gitdir = run(["git", "rev-parse", "--absolute-git-dir"])[1].removesuffix("\n")
    try:
        if not (top and gitdir):
            raise OSError("no work tree root or git directory")
        env = _checkout_script_env(top, gitdir, **values)
        env.pop("GITHUB_ACTIONS", None)  # plain lines here, not workflow annotations
        env.pop("PR_CREATED_AT", None)
        with tempfile.TemporaryDirectory() as tmp:
            blobs = {name: text.encode("utf-8") for name, text in texts.items()}
            for name, blob in (*blobs.items(), *args):
                path = os.path.join(tmp, *name.split(GIT_SEP))
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "wb") as fh:
                    fh.write(blob)
            # As in sibling_check: a script's own git finds the repository from its cwd,
            # and Windows searches the cwd for a program before PATH.
            cwd = top
            if IS_WINDOWS:
                with open(os.path.join(tmp, ".git"), "w", encoding="utf-8", newline="\n") as fh:
                    fh.write("gitdir: {}\n".format(os.path.abspath(gitdir)))
                cwd = tmp
            p = subprocess.run(
                [sys.executable, os.path.join(tmp, *names[0].split(GIT_SEP))]
                + [os.path.join(tmp, name) for name, _ in args],
                cwd=cwd,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
    except OSError as exc:
        print("WARN: cannot run {} ({}) - skipped; CI still runs it".format(names[0], exc))
        return None
    return p.returncode, p.stdout, p.stderr


def _merge_base_and_head(base):
    """Two shas, or None after a WARN line."""
    merge_base = run(["git", "merge-base", remote_ref(base), "HEAD"])[1].strip()
    head = run(["git", "rev-parse", "HEAD"])[1].strip()
    if merge_base and head:
        return merge_base, head
    print("WARN: cannot resolve HEAD or the merge-base - this check is skipped; CI still runs it")
    return None


def take_away_check(body, base):
    """Run the base ref's ``TAKE_AWAY_CHECK`` on the diff PR Hygiene gives it; 0 or 29."""
    shas = _merge_base_and_head(base)
    if shas is None:
        return 0
    # The workflow step's own command, kept as bytes: decoding in text mode turns a CR
    # inside an added line into a new line, which the script would read as one.
    tool = _tool_argv()
    argv, refused = tool.resolve(
        ["git", "-c", "diff.renameLimit=1000", "diff", "--text", "--no-color", "--no-ext-diff"]
        + ["--no-textconv", "--find-renames", "--src-prefix=a/", "--dst-prefix=b/", *shas]
    )
    try:
        if refused:
            raise OSError(refused[2])
        # From the root: diff.relative would shorten the paths of a subdirectory's run.
        top = run(["git", "rev-parse", "--show-toplevel"])[1].removesuffix("\n")
        diff = subprocess.run(
            argv, capture_output=True, env=tool.git_output_env(os.environ), cwd=top or None
        )
        if diff.returncode != 0:
            raise OSError(diff.stderr.decode("utf-8", "replace").strip())
    except OSError as exc:
        print("WARN: git diff failed ({}) - take-away check skipped; CI still runs it".format(exc))
        return 0
    done = _base_script(
        (TAKE_AWAY_CHECK,) + TAKE_AWAY_NEEDS, base, (("take-away.diff", diff.stdout),), PR_BODY=body
    )
    if done is None:
        return 0
    return _report("TAKE-AWAY: ", TAKE_AWAY_CHECK, done, 29)


def evidence_check(body, base):
    """Run the base ref's ``EVIDENCE_CHECK`` on ``body`` for HEAD; return 0 or 30."""
    shas = _merge_base_and_head(base)
    if shas is None:
        return 0
    done = _base_script((EVIDENCE_CHECK,), base, PR_BODY=body, MERGE_BASE=shas[0], HEAD_SHA=shas[1])
    if done is None:
        return 0
    return _report("", EVIDENCE_CHECK, done, 30)


def _report(label, name, done, code):
    """Print a base script's output; its exit 1 is ``code``, any other failure a WARN."""
    rc, stdout, stderr = done
    for line in stdout.splitlines():
        if line.startswith(_WORKFLOW_ERROR):
            line = label + line[len(_WORKFLOW_ERROR) :]
        print(line)
    if rc not in (0, 1) or (rc == 1 and not stdout.strip()):
        print("WARN: {} could not run ({}) - skipped".format(name, stderr.strip()))
        return 0
    return code if rc else 0


def screenshot_problem(body):
    """What CI's Screenshot Evidence step says about ``body`` on a visual change, or None."""
    lines = body.split("\n")
    if any(re.search(FRAME_RE, line, re.IGNORECASE) for line in lines):
        return None
    if NO_VISUAL_DELTA not in body:
        return (
            "a user-visible frontend surface changed and the body has no screenshot or "
            "recording. Attach one, or add {} with a '**Why no screenshot:** <reason>' "
            "line".format(NO_VISUAL_DELTA)
        )
    if any(re.search(WHY_NO_FRAME_RE, line, re.IGNORECASE) for line in lines):
        return None
    return "{} needs a '**Why no screenshot:** <reason>' line beside it".format(NO_VISUAL_DELTA)


def screenshot_check(body, base):
    """Apply CI's Screenshot Evidence step to ``body``; return 0 or 31."""
    top = run(["git", "rev-parse", "--show-toplevel"])[1].removesuffix("\n")
    rng = remote_ref(base) + "...HEAD"
    rc, changed, stderr = parse_git(
        ["git", "-C", top or ".", "diff", "--name-only", "-z", rng, "--", *VISUAL_PATHSPECS]
    )
    if rc != 0:
        print("WARN: git diff failed ({}) - screenshot check skipped".format(stderr.strip()))
        return 0
    visual = [name for name in changed.split("\0") if name]
    problem = screenshot_problem(body) if visual else None
    if problem is None:
        return 0
    print("SCREENSHOTS: {} (first of {}: {})".format(problem, len(visual), visual[0]))
    return 31


def parse_args(argv):
    ap = argparse.ArgumentParser(add_help=False)
    ap.add_argument("base", nargs="?", default="")
    ap.add_argument("--check-body", action="store_true")
    ap.add_argument("--age", action="store_true")
    return ap.parse_args(argv[1:])


def main(argv):
    # A name the output encoding cannot spell is printed escaped, not a crash.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    try:
        args = parse_args(argv)
    except SystemExit:
        return 2

    if run(["git", "rev-parse", "--is-inside-work-tree"])[0] != 0:
        err("ERROR: not inside a git repository (or git not found).")
        return 2

    base = _base_ref().base_branch(args.base)
    if not base:
        # The full target: ``--short`` prints ``remotes/origin/<base>`` once
        # another ref named ``origin/<base>`` makes the short name ambiguous.
        sym = run(["git", "symbolic-ref", "--quiet", "refs/remotes/origin/HEAD"])[1].strip()
        base = sym[len(remote_ref("")) :] if sym.startswith(remote_ref("")) else ""
    if not base:
        base = "main"

    if run(["git", "rev-parse", "--verify", "--quiet", remote_ref(base)])[0] != 0:
        remote, _, branch = base.partition("/")
        if (
            branch
            and run(["git", "rev-parse", "--verify", "--quiet", "refs/remotes/" + base])[0] == 0
        ):
            # A remote ref (upstream/main from a fork clone): no fetch from origin brings it.
            err(
                "ERROR: {0} is a ref of the remote {1}; pass the branch name instead: {2}. "
                "The base is always read from origin/{2}, so in a fork clone sync your "
                "fork's {2} with upstream first (CONTRIBUTING.md).".format(base, remote, branch)
            )
        else:
            err("ERROR: origin/{0} not found - run: git fetch origin {0}".format(base))
        return 2

    body = gitdir = None
    if args.check_body:
        gitdir = run(["git", "rev-parse", "--absolute-git-dir"])[1].removesuffix("\n")
        if not gitdir:
            err("ERROR: git rev-parse --absolute-git-dir returned nothing")
            return 2
        path = body_path(gitdir)
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                body = fh.read()
        except OSError as exc:
            err("ERROR: cannot read body file {}: {}".format(path, exc))
            return 2

    rng = remote_ref(base) + "...HEAD"
    print("=== Change vs origin/{} ===".format(base))
    stat = parse_git(["git", "diff", "--stat", rng])[1].rstrip().splitlines()
    print(stat[-1] if stat else "(no changes)")
    print()
    print("=== Files (name-status) ===")
    listing = parse_git(["git", "diff", "--name-status", rng])[1]
    ns = listing.rstrip("\n")
    print(ns if ns else "(no changes vs base)")
    print()
    print("=== Signals (verify the PR body accounts for each) ===")
    any_flag = False
    # The listing above is printed as git prints it, an unusual name quoted for the
    # screen; the signals read the same change with every name as it is.
    records = name_status_records(parse_git(["git", "diff", "--name-status", "-z", rng])[1])
    for message in raised_signals(records):
        print("! " + message)
        any_flag = True
    # One name-status row per changed file (a rename is one row), the count GitHub
    # reports as changed_files and PR Size judges.
    size_line = size_signal(len([row for row in ns.splitlines() if row.strip()]))
    if size_line:
        print(size_line)
        any_flag = True
    if args.age:
        created = pr_created_at()
        try:
            age_line = (
                age_signal(hours_open(created, datetime.now(timezone.utc))) if created else None
            )
        except ValueError:  # a createdAt that is not a timestamp is no signal
            age_line = None
        if age_line:
            print(age_line)
            any_flag = True
    if not any_flag:
        print("(no notable structural signals - still describe the behavior changes)")

    if body is not None:
        # Only the line breaks are cut: a last name can itself end in a space.
        rc = check_body(body, listing.rstrip("\n"))
        tpl = template_check(body, base)
        # Evaluated before the return: every check prints, then the lowest code wins.
        sibling = sibling_check(body, base)
        proof = proof_check(body, base, gitdir)
        gate_proof = gate_proof_check(body, gitdir)
        harvest = harvest_check(body, base)
        machine = real_machine_check(body, base)
        adopted = adopted_wheel_copy_check(body, base)
        take_away = take_away_check(body, base)
        evidence = evidence_check(body, base)
        shots = screenshot_check(body, base)
        found = (rc, tpl, sibling, proof, gate_proof, harvest, machine, adopted)
        return next((code for code in (*found, take_away, evidence, shots) if code), 0)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
