#!/usr/bin/env python3
"""Build the unified diff an AI review lane reads, with pure-removal bodies omitted.

A pull request that deletes a large tree (a built-in app's copy, say) produces a
diff that is mostly removed lines, and every review lane that caps its diff fails
closed past a byte cap (2,500,000, set in each lane's workflow). A deleted file has
no behaviour left to judge line by line, so this prints
``git diff --no-color <range>`` with three differences:

* each whole-file deletion (``--diff-filter=D``, so never a rename, a copy or a
  type change) keeps its git header, through ``+++ /dev/null``, and its body is
  replaced by one stub line naming the path and its removed-line count from
  ``git diff --numstat`` (``-`` for a binary file);
* in a locale catalog (a file matching ``website/src/i18n/locales/*.json``), each
  hunk that removes lines and adds none is replaced by one stub line naming the
  path and its removed-line count, and the key paths those hunks remove are listed
  once at the top, names only, never values. A hunk with even one added line keeps
  its full body;
* each image, video or audio file keeps its git header and gets one stub line in
  place of its body, so a reviewer of code is never sent a picture, a clip or the
  bytes of one that git rendered as text. A file is media only when git lists it
  as added or modified in place (``--diff-filter=AM``, so its two sides name one
  path and it is never a rename, a copy or a type change), its path has a
  ``MEDIA_EXTENSIONS`` extension, and the blob its ``index`` line names as the new
  side holds a NUL byte in its first 8,000 bytes, where git's own binary probe
  stops: every real image, clip and sound holds one there, and no source file does,
  while a NUL past that point leaves git rendering text hunks, which stay. Any other file under a media name keeps its body, and so does a
  section with no new blob to read or one git cannot read. The file is still
  listed as changed. An SVG is not in the set: it is XML that can carry script.

One line at the top says how many bodies were omitted, per rule. Every other file
keeps every hunk, removed lines included, and with nothing to omit the output is
exactly git's.

A catalog hunk is stubbed only when the catalog before the change (the blob its
``index`` line names) parses as a JSON object, the hunk's lines are that blob's
lines at the numbers its header gives, and each run of removed lines is whole,
consecutive members of one object, so the key list names every key the hunk
removes. Anything else keeps the hunk's body.

Every git call that renders or counts content reads attributes from the base
commit (``git --attr-source=<base-commit>``), never from the checkout. A git too
old for that option renders the patch with ``--text --no-textconv --no-ext-diff``
instead, and says so on stderr.

A deletion on a security-relevant path keeps its whole body, so the removal of a
guard is read rather than summarized. That set is not a list of this module's own.
It is the union of:

* ``SENSITIVE_GLOBS`` in ``.github/scripts/sensitive_change_review.py``, the paths
  Sensitive Change Review gates (``*`` crosses ``/``, as ``fnmatch`` has it);
* the ``SCOPE-SURFACE`` array in ``.github/workflows/security-scope-review.yml``,
  the surface Security Scope Review arms on (git pathspecs, read with the same
  one-quoted-entry-per-line contract the fork scope lane extracts);
* ``KEPT_BEYOND_THE_GATE_LISTS`` below, which names only what neither gate covers.

Both gate lists are read with git from ``--base-commit`` (the base commit) and
parsed, never imported or executed, so a pull request cannot narrow the set that
decides which of its own deletions get read. A catalog on that set keeps every
hunk too, and a media file on it keeps its body. When either list cannot be read,
nothing is omitted.

The lanes run this file from its base-commit blob, never from the checkout: the
checkout holds the change under review, and the program that decides which of
its lines a reviewer reads must not be one that change can edit.

Usage: review_diff.py --base-commit <base-sha> <range>   (the patch is written to stdout)
Exit codes: 0 the patch was written, 2 git could not produce it or bad arguments.
"""

from __future__ import annotations

import argparse
import ast
import fnmatch
import functools
import json
import re
import subprocess
import sys
from typing import Callable, Mapping, NamedTuple, Optional, Sequence

GLOBS_SOURCE = ".github/scripts/sensitive_change_review.py"
GLOBS_NAME = "SENSITIVE_GLOBS"
SURFACE_SOURCE = ".github/workflows/security-scope-review.yml"
SURFACE_BEGIN = "SCOPE-SURFACE-BEGIN"
SURFACE_END = "SCOPE-SURFACE-END"
# The fork scope lane's own extraction rule: one single-quoted pathspec per line.
_SURFACE_ENTRY = re.compile(r"^\s*'([^']+)'\s*$")

#: Security-relevant paths that neither gate list names, matched like
#: ``SENSITIVE_GLOBS``. These are only for keeping a file's body here: adding
#: them to ``SENSITIVE_GLOBS`` would widen what Sensitive Change Review demands.
KEPT_BEYOND_THE_GATE_LISTS: tuple[str, ...] = (
    # The command floor, the tool gates, secret scrubbing and redaction. Sensitive
    # Change Review gates only the OS sandbox, but a deletion here still removes a
    # guard, so a reviewer reads it whole.
    "src/kiro_crew/security/*",
    "src/kiro_crew/secrets/*",
    "src/kiro_crew/log_redaction.py",
    "src/kiro_crew/snapshot_redact.py",
    "src/kiro_crew/apps/scrub_sdk.py",
    "src/kiro_crew/hooks.py",
    "src/kiro_crew/hook_runtime/*",
    "src/kiro_crew/deny_guidance.py",
    "src/kiro_crew/platform/security_authority.py",
    "src/kiro_crew/agent_sdk/tool_gate.py",
    "src/kiro_crew/acp_tool_gate.py",
    "src/kiro_crew/builtin_skills/security-conductor/rules-of-engagement.json",
    "src/kiro_crew/builtin_skills/security-conductor/golden-paths.json",
    "src/kiro_crew/security_posture.py",
    "src/kiro_crew/security_posture_*.py",
    "src/kiro_crew/computer_use/gate.py",
    "src/kiro_crew/dashboard/handlers/*redaction*.py",
    # The route access tables: which route is labelled what, and which requests
    # token auth lets through untouched.
    "src/kiro_crew/dashboard/route_access.py",
    "src/kiro_crew/dashboard/token_auth*.py",
    # The evaluators that read the keystone policy files (security_policy.json,
    # profiles/, admission_policy.json). The keystone path list itself lives
    # under src/kiro_crew/security/, listed above.
    "src/kiro_crew/platform/governance*",
    "src/kiro_crew/platform/admission.py",
    # The CI gates and review rules: deleting one whole removes a check.
    ".github/workflows/*",
    ".github/scripts/*",
    ".github/actions/*",
    ".github/review-prompts/*",
    ".github/CODEOWNERS",
    "scripts/check_*.py",
    "semgrep/*",
    "AUTOSDE.yaml",
    "website/AUTOSDE.yaml",
    # The tests AGENTS.md names as the pins of its security invariants and gates.
    "test/test_sandbox_governance_mask.py",
    "test/test_denied_commands_security.py",
    "test/test_security_gate_liveness.py",
    "test/test_mcp_cron_security_scripts.py",
    "test/test_cloud_config.py",
    "test/test_flake_pattern_ratchet.py",
)

#: Image, video and audio file extensions, matched without regard to case. A code
#: review reads no media, so a file with one keeps its header and a stub line, but
#: only when git lists it as added or modified on one path, its new bytes hold a NUL
#: byte in the first ``BINARY_PROBE_BYTES``, its path is not security-relevant and the
#: gate lists could be read: the name alone never hides a line. SVG is left out on
#: purpose: it is text that can run script, so a reviewer reads it. Fonts and archives
#: are not media.
MEDIA_EXTENSIONS: tuple[str, ...] = (
    "png", "jpg", "jpeg", "gif", "webp", "bmp", "ico", "icns", "tif", "tiff",
    "avif", "heic", "psd",
    "mp4", "m4v", "mov", "webm", "mkv", "avi", "wmv", "flv",
    "mp3", "wav", "ogg", "flac", "m4a", "aac",
)  # fmt: skip
# Each extension as the end of a lower-cased raw path.
_MEDIA_SUFFIXES = tuple(b"." + e.encode("ascii") for e in MEDIA_EXTENSIONS)

#: Starts every line this module adds, so no reader can take one for diff content.
MARKER = b"[review-diff]"

# git's C-style path quoting (``quote_c_style`` with ``core.quotePath`` on, git's
# default): these bytes get a letter escape, every other control byte, DEL and
# every byte >= 0x80 an octal one.
_LETTER_ESCAPES = {
    0x07: b"a",
    0x08: b"b",
    0x09: b"t",
    0x0A: b"n",
    0x0B: b"v",
    0x0C: b"f",
    0x0D: b"r",
    0x22: b'"',
    0x5C: b"\\",
}
# A file's section of a patch begins at a line starting "diff --git ". No other
# patch line can: every hunk line starts with " ", "+", "-" or "\".
_SECTION_START = re.compile(rb"(?m)^(?=diff --git )")
# Where a section's header ends and its body begins.
_BODY_START = (b"@@ ", b"Binary files ", b"GIT binary patch")

#: The locale catalogs whose removal-only hunks are stubbed: each JSON file directly
#: in this directory, as the shell glob ``website/src/i18n/locales/*.json`` has it.
CATALOG_DIR = "website/src/i18n/locales/"
_CATALOG_PATH = re.escape(CATALOG_DIR.encode("ascii")) + rb"[^/]+\.json"
# A catalog's section names it on both sides: never a rename, a copy or a new path.
_CATALOG_HEADER = re.compile(rb"diff --git a/(" + _CATALOG_PATH + rb") b/(" + _CATALOG_PATH + rb")")
# A hunk begins at a line starting "@@ ". No other body line can: every hunk line
# starts with " ", "+", "-" or "\".
_HUNK_START = re.compile(rb"(?m)^(?=@@ )")
_HUNK_HEADER = re.compile(rb"@@ -([0-9]+)(?:,([0-9]+))? \+([0-9]+)(?:,([0-9]+))? @@")
# The blobs the section's old and new sides are, as git abbreviates them.
_INDEX_LINE = re.compile(rb"(?m)^index ([0-9a-f]+)\.\.([0-9a-f]+)(?: [0-7]+)?$")
_JSON_WS = " \t\n\r"
_JSON_SCALAR = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][-+]?[0-9]+)?|true|false|null")


class GitError(Exception):
    """git could not produce what was asked for."""


class Rendering(NamedTuple):
    """The git options that decide how content is rendered and counted."""

    #: Options before the git subcommand.
    prefix: tuple[str, ...]
    #: Options for the patch.
    patch: tuple[str, ...]
    #: Options for the deletion counts.
    counts: tuple[str, ...]


class KeptPaths(NamedTuple):
    """The security-relevant paths whose body stays in the diff."""

    #: ``fnmatch`` globs, where ``*`` also matches ``/``.
    globs: tuple[str, ...]
    #: git pathspecs with no magic: a file, or a directory and all below it.
    pathspecs: tuple[str, ...]

    def keeps(self, path: str) -> bool:
        if any(fnmatch.fnmatchcase(path, glob) for glob in self.globs):
            return True
        for spec in self.pathspecs:
            root = spec.rstrip("/")
            if path == root or path.startswith(root + "/"):
                return True
        return False


class CatalogMember(NamedTuple):
    """One ``"key": value`` member of a JSON object, placed in the catalog's text."""

    #: The keys from the root to this member, each spelled as between its quotes.
    path: tuple[str, ...]
    #: Offset of the enclosing object's ``{``, which every sibling shares.
    parent: int
    #: Its position among those siblings.
    index: int
    #: Offset of the key's opening quote.
    start: int
    #: Offset just past the member: past its trailing comma when it has one.
    end: int
    #: Whether a comma follows it.
    comma: bool


class Removal(NamedTuple):
    """What a hunk that removes lines and adds none shows of the file before it."""

    #: Each run of consecutive removed lines, as 1-based inclusive line numbers.
    runs: tuple[tuple[int, int], ...]
    #: Every line the hunk shows, context and removed, with its line number.
    lines: tuple[tuple[int, bytes], ...]

    @property
    def removed(self) -> int:
        return sum(last - first + 1 for first, last in self.runs)


def sensitive_globs_from_source(text: str) -> tuple[str, ...]:
    """``SENSITIVE_GLOBS`` out of the gate's source, parsed and never executed."""
    for node in ast.parse(text).body:
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            name, value = node.target.id, node.value
        elif (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
        ):
            name, value = node.targets[0].id, node.value
        else:
            continue
        if name != GLOBS_NAME or value is None:
            continue
        globs = ast.literal_eval(value)
        if isinstance(globs, (tuple, list)) and globs and all(isinstance(g, str) for g in globs):
            return tuple(globs)
    raise ValueError(f"{GLOBS_NAME} is not a non-empty literal sequence of strings")


def surface_from_workflow(text: str) -> tuple[str, ...]:
    """The pathspecs between the ``SCOPE-SURFACE`` sentinels of the scope lane."""
    inside = False
    entries: list[str] = []
    for line in text.splitlines():
        if SURFACE_BEGIN in line:
            inside = True
            continue
        if SURFACE_END in line:
            inside = False
            continue
        match = _SURFACE_ENTRY.match(line) if inside else None
        if match:
            entries.append(match.group(1))
    if not entries:
        raise ValueError(f"no pathspec between {SURFACE_BEGIN} and {SURFACE_END}")
    return tuple(entries)


def kept_paths_from_sources(sensitive_source: str, surface_workflow: str) -> KeptPaths:
    return KeptPaths(
        globs=sensitive_globs_from_source(sensitive_source) + KEPT_BEYOND_THE_GATE_LISTS,
        pathspecs=surface_from_workflow(surface_workflow),
    )


def quote_path(name: bytes) -> bytes:
    """``name`` as git prints it in a patch header."""
    if not any(b < 0x20 or b >= 0x7F or b in _LETTER_ESCAPES for b in name):
        return name
    out = bytearray(b'"')
    for b in name:
        if b in _LETTER_ESCAPES:
            out += b"\\" + _LETTER_ESCAPES[b]
        elif b < 0x20 or b >= 0x7F:
            out += b"\\%03o" % b
        else:
            out.append(b)
    out += b'"'
    return bytes(out)


def same_path_header(path: bytes) -> bytes:
    """The first line of the section for a file whose two sides both name ``path``."""
    return b"diff --git " + quote_path(b"a/" + path) + b" " + quote_path(b"b/" + path)


def _git(args: Sequence[str], cwd: Optional[str], env: Optional[Mapping[str, str]]) -> bytes:
    """Run git, returning its stdout. Its stderr goes to ours, as a bare `git diff` does."""
    proc = subprocess.run(["git", *args], cwd=cwd, env=env, stdout=subprocess.PIPE)
    if proc.returncode != 0:
        raise GitError(f"git {' '.join(args)} exited {proc.returncode}")
    return proc.stdout


def _warn(message: str) -> None:
    print(f"::warning::review_diff: {message}", file=sys.stderr)


def attr_source_supported(
    base_commit: str, cwd: Optional[str] = None, env: Optional[Mapping[str, str]] = None
) -> bool:
    """Whether this git reads attributes from ``base_commit`` (``--attr-source``)."""
    proc = subprocess.run(
        [
            "git",
            f"--attr-source={base_commit}",
            "rev-parse",
            "--verify",
            "-q",
            f"{base_commit}^{{commit}}",
        ],
        cwd=cwd,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return proc.returncode == 0


def rendering(
    base_commit: str, cwd: Optional[str] = None, env: Optional[Mapping[str, str]] = None
) -> Rendering:
    """Attributes from the base commit, or, where git cannot, every file as text."""
    if attr_source_supported(base_commit, cwd, env):
        return Rendering((f"--attr-source={base_commit}",), (), ())
    _warn(
        "this git cannot read attributes from the base commit (--attr-source); "
        "rendering the patch with --text --no-textconv --no-ext-diff"
    )
    return Rendering(
        (), ("--text", "--no-textconv", "--no-ext-diff"), ("--no-textconv", "--no-ext-diff")
    )


def _kept_paths(
    base_commit: str,
    render: Rendering,
    cwd: Optional[str],
    env: Optional[Mapping[str, str]],
) -> Optional[KeptPaths]:
    try:
        globs_text = _git([*render.prefix, "show", f"{base_commit}:{GLOBS_SOURCE}"], cwd, env)
        surface_text = _git([*render.prefix, "show", f"{base_commit}:{SURFACE_SOURCE}"], cwd, env)
        return kept_paths_from_sources(globs_text.decode("utf-8"), surface_text.decode("utf-8"))
    except (GitError, SyntaxError, TypeError, UnicodeDecodeError, ValueError) as exc:
        _warn(
            f"the security-relevant path lists at {base_commit} could not be read ({exc}); "
            "omitting no body"
        )
        return None


def _listed_files(
    rng: str,
    diff_filter: str,
    render: Rendering,
    cwd: Optional[str],
    env: Optional[Mapping[str, str]],
) -> dict[bytes, str]:
    """Each raw path ``--diff-filter`` lists and its removed-line count (``-`` if binary).

    The same porcelain ``git diff`` with the same rename detection as the patch, so a
    file git pairs as a rename or a copy is ``R`` or ``C`` here, a type change is
    ``T``, and none of them is listed by a ``D`` or an ``AM`` filter.
    """
    pick = f"--diff-filter={diff_filter}"
    args = ["diff", "--no-color", *render.counts, "--numstat", "-z", pick, rng]
    out = _git([*render.prefix, *args], cwd, env)
    removed: dict[bytes, str] = {}
    for record in out.split(b"\0"):
        if not record:
            continue
        _added, gone, path = record.split(b"\t", 2)
        removed[path] = gone.decode("ascii")
    return removed


def _is_deletion(section: bytes) -> bool:
    for line in section.split(b"\n")[1:]:
        if line.startswith(b"deleted file mode "):
            return True
        if line.startswith((b"--- ",) + _BODY_START):
            return False
    return False


def _cut(section: bytes, note: bytes) -> bytes:
    """``section`` cut to its header, then ``note``."""
    header: list[bytes] = []
    for line in section.split(b"\n"):
        if line.startswith(_BODY_START):
            break
        header.append(line)
    while header and not header[-1]:
        header.pop()
    return b"\n".join(header + [note]) + b"\n"


def _stub(section: bytes, path: bytes, removed: str) -> bytes:
    """``section`` cut to its header, then one line naming what was dropped."""
    return _cut(
        section,
        b"%s body omitted: %s was deleted whole (removed lines: %s)"
        % (MARKER, quote_path(path), removed.encode("ascii")),
    )


def _skip_ws(text: str, i: int) -> int:
    while i < len(text) and text[i] in _JSON_WS:
        i += 1
    return i


def _string_end(text: str, i: int) -> int:
    if text[i : i + 1] != '"':
        raise ValueError(f"no string at offset {i}")
    # Strict: a raw control character in a string is refused, as json.loads does.
    return json.decoder.scanstring(text, i + 1)[1]


def _value_end(
    text: str, i: int, path: tuple[str, ...], members: Optional[list[CatalogMember]]
) -> int:
    """Offset just past the JSON value at ``i``, recording its object members.

    ``members`` is None inside an array: an element's keys are not key paths, so a
    run of removed lines inside one finds no member and keeps its body.
    """
    char = text[i : i + 1]
    if char == "{":
        return _object_end(text, i, path, members)
    if char == "[":
        i = _skip_ws(text, i + 1)
        if text[i : i + 1] == "]":
            return i + 1
        while True:
            i = _skip_ws(text, _value_end(text, i, path, None))
            if text[i : i + 1] == "]":
                return i + 1
            if text[i : i + 1] != ",":
                raise ValueError(f"no ',' or ']' at offset {i}")
            i = _skip_ws(text, i + 1)
    if char == '"':
        return _string_end(text, i)
    match = _JSON_SCALAR.match(text, i)
    if match is None:
        raise ValueError(f"no JSON value at offset {i}")
    return match.end()


def _object_end(
    text: str, opened: int, path: tuple[str, ...], members: Optional[list[CatalogMember]]
) -> int:
    i = _skip_ws(text, opened + 1)
    if text[i : i + 1] == "}":
        return i + 1
    index = 0
    while True:
        start = i
        key_end = _string_end(text, start)
        key_path = path + (text[start + 1 : key_end - 1],)
        colon = _skip_ws(text, key_end)
        if text[colon : colon + 1] != ":":
            raise ValueError(f"no ':' at offset {colon}")
        value_end = _value_end(text, _skip_ws(text, colon + 1), key_path, members)
        i = _skip_ws(text, value_end)
        comma = text[i : i + 1] == ","
        if members is not None:
            end = i + 1 if comma else value_end
            members.append(CatalogMember(key_path, opened, index, start, end, comma))
        if not comma:
            if text[i : i + 1] != "}":
                raise ValueError(f"no ',' or '}}' at offset {i}")
            return i + 1
        i = _skip_ws(text, i + 1)
        index += 1


def catalog_members(text: str) -> list[CatalogMember]:
    """Every object member of the JSON object ``text``, in source order.

    Raises ValueError (or RecursionError) when ``text`` is not one JSON object.
    """
    members: list[CatalogMember] = []
    i = _skip_ws(text, 0)
    if text[i : i + 1] != "{":
        raise ValueError("the catalog is not a JSON object")
    end = _skip_ws(text, _object_end(text, i, (), members))
    if end != len(text):
        raise ValueError(f"text after the catalog's object at offset {end}")
    members.sort(key=lambda member: member.start)
    return members


def removal_of(hunk: bytes) -> Optional[Removal]:
    """What ``hunk`` removes, when it removes lines, adds none and counts its lines right."""
    lines = hunk.split(b"\n")
    if lines[-1] == b"":
        lines.pop()
    header = _HUNK_HEADER.match(lines[0]) if lines else None
    if header is None:
        return None
    number = int(header[1])
    old_count = 1 if header[2] is None else int(header[2])
    new_count = 1 if header[4] is None else int(header[4])
    runs: list[tuple[int, int]] = []
    shown: list[tuple[int, bytes]] = []
    context = 0
    for line in lines[1:]:
        tag = line[:1]
        if tag == b"\\":
            continue  # "\ No newline at end of file" counts no line
        if tag not in (b" ", b"-"):
            return None
        if tag == b" ":
            context += 1
        elif runs and runs[-1][1] == number - 1:
            runs[-1] = (runs[-1][0], number)
        else:
            runs.append((number, number))
        shown.append((number, line[1:]))
        number += 1
    removal = Removal(tuple(runs), tuple(shown))
    if not runs or context + removal.removed != old_count or context != new_count:
        return None
    return removal


def removed_keys(
    text: str, members: Sequence[CatalogMember], lo: int, hi: int
) -> Optional[list[str]]:
    """The key paths ``text[lo:hi]`` holds, when it is whole consecutive sibling members.

    Whole means nothing in the range but those members and whitespace, and the
    object stays valid without them: a last member carries no comma, so it may go
    only with every sibling before it.
    """
    inside = [member for member in members if lo <= member.start < hi]
    if not inside:
        return None
    top = [member for member in inside if member.parent == inside[0].parent]
    whole = (
        not text[lo : top[0].start].strip(_JSON_WS)
        and top[-1].end <= hi
        and not text[top[-1].end : hi].strip(_JSON_WS)
        and [m.index for m in top] == list(range(top[0].index, top[0].index + len(top)))
        and (top[-1].comma or top[0].index == 0)
    )
    return [".".join(member.path) for member in inside] if whole else None


def stub_catalog_hunks(
    section: bytes, path: str, read_before: Callable[[], bytes]
) -> tuple[bytes, int, set[str]]:
    """``section`` with each hunk that removes whole catalog entries and adds none stubbed.

    ``read_before`` returns the catalog before the change, and is called only when a
    hunk removes lines and adds none. Returns the section, how many hunks were
    stubbed and the key paths they remove. Fails toward MORE content: a hunk that
    adds a line, shows lines the catalog does not hold, or removes anything but
    whole entries keeps its body, and so does every hunk when the catalog cannot be
    read or is not a JSON object.
    """
    header, *hunks = _HUNK_START.split(section)
    removals = [removal_of(hunk) for hunk in hunks]
    if not any(removals):
        return section, 0, set()
    try:
        before = read_before()
        text = before.decode("utf-8")
        members = catalog_members(text)
    except (GitError, RecursionError, UnicodeDecodeError, ValueError) as exc:
        _warn(f"{path} could not be read before the change ({exc}); no hunk of it is omitted")
        return section, 0, set()
    before_lines = before.split(b"\n")
    starts = [0] + [match.end() for match in re.finditer("\n", text)]
    out = [header]
    stubbed = 0
    keys: set[str] = set()
    for hunk, removal in zip(hunks, removals):
        found: Optional[list[str]] = None
        if removal is not None and all(
            0 < number <= len(before_lines) and before_lines[number - 1] == line
            for number, line in removal.lines
        ):
            found = []
            for first, last in removal.runs:
                hi = starts[last] if last < len(starts) else len(text)
                run_keys = removed_keys(text, members, starts[first - 1], hi)
                if run_keys is None:
                    found = None
                    break
                found += run_keys
        if found is None:
            if removal is not None:
                _warn(f"a removal-only hunk of {path} is not whole entries and keeps its body")
            out.append(hunk)
            continue
        out.append(
            b"%s hunk omitted: %s removes lines and adds none (removed lines: %d)\n"
            % (MARKER, quote_path(path.encode("utf-8")), removal.removed)
        )
        stubbed += 1
        keys.update(found)
    return b"".join(out), stubbed, keys


def _catalog_path(first_line: bytes) -> Optional[str]:
    """The catalog a section's ``diff --git`` line names on both sides, else None."""
    match = _CATALOG_HEADER.fullmatch(first_line)
    if match is None or match[1] != match[2]:
        return None
    return match[1].decode("utf-8", "surrogateescape")


def _blob_before(section: bytes, cwd: Optional[str], env: Optional[Mapping[str, str]]) -> bytes:
    """The blob a section's ``index`` line names as its old side."""
    index = _INDEX_LINE.search(_HUNK_START.split(section, maxsplit=1)[0])
    if index is None:
        raise GitError("its section has no index line")
    return _git(["cat-file", "blob", index[1].decode("ascii")], cwd, env)


#: How far git looks for a NUL byte before it calls a file binary. A NUL past this
#: point leaves git rendering text hunks, and a section with text hunks is code to read.
BINARY_PROBE_BYTES = 8000


def _new_side_has_nul(section: bytes, cwd: Optional[str], env: Optional[Mapping[str, str]]) -> bool:
    """Whether the blob a section's ``index`` line names as its new side holds a NUL byte
    within the first ``BINARY_PROBE_BYTES``, as git's own binary probe reads it."""
    index = _INDEX_LINE.search(_HUNK_START.split(section, maxsplit=1)[0])
    # The all-zero id, a deleted file's new side, names no blob.
    if index is None or not index[2].strip(b"0"):
        return False
    try:
        blob = _git(["cat-file", "blob", index[2].decode("ascii")], cwd, env)
        return b"\0" in blob[:BINARY_PROBE_BYTES]
    except GitError as exc:
        _warn(f"a media file's new side could not be read ({exc}); its body is kept")
        return False


def _deletion_summary(count: int) -> bytes:
    if count == 1:
        what = b"1 whole-file deletion below shows only its git header"
    else:
        what = b"%d whole-file deletions below show only their git header" % count
    return (
        b"%s %s and a stub line naming the path and its removed-line count "
        b'("-" for a binary file), not its removed lines. Every deletion on a '
        b"security-relevant path, and every change no %s line names, is shown in full.\n"
        % (MARKER, what, MARKER)
    )


def _catalog_summary(count: int, keys: set[str]) -> bytes:
    catalogs = b"the locale catalogs (%s*.json)" % CATALOG_DIR.encode("ascii")
    if count == 1:
        what = b"1 hunk in %s below removes lines and adds none, so it shows" % catalogs
    else:
        what = b"%d hunks in %s below remove lines and add none, so each shows" % (count, catalogs)
    summary = (
        b"%s %s only a stub line naming the path and its removed-line count, not its removed "
        b'lines. Every key path removed is listed once on the "removed key" lines that '
        b"follow, names only, never values. A catalog hunk that adds a line, and every change "
        b"no %s line names, is shown in full.\n" % (MARKER, what, MARKER)
    )
    return summary + b"".join(
        b"%s removed key: %s\n" % (MARKER, key.encode("utf-8")) for key in sorted(keys)
    )


def _media_summary(count: int) -> bytes:
    if count == 1:
        what = b"1 image, video or audio file below shows only its git header and a stub line"
    else:
        what = (
            b"%d image, video or audio files below show only their git header and a stub line"
            % count
        )
    return b"%s %s, not its contents. A code review reads no media.\n" % (MARKER, what)


def _summary(omitted: int, stubbed: int, keys: set[str], media: int = 0) -> bytes:
    return (
        (_deletion_summary(omitted) if omitted else b"")
        + (_catalog_summary(stubbed, keys) if stubbed else b"")
        + (_media_summary(media) if media else b"")
    )


def build(
    rng: str,
    base_commit: str,
    cwd: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
) -> bytes:
    """The review diff for ``rng``: git's patch with pure-removal bodies omitted."""
    render = rendering(base_commit, cwd, env)
    patch = _git([*render.prefix, "diff", "--no-color", *render.patch, rng], cwd, env)
    kept = _kept_paths(base_commit, render, cwd, env)
    deleted: dict[bytes, str] = {}
    changed: dict[bytes, str] = {}
    if kept is not None:
        try:
            deleted = _listed_files(rng, "D", render, cwd, env)
        except (UnicodeDecodeError, ValueError) as exc:
            _warn(f"could not read the deleted-file list ({exc}); omitting no deletion body")
        try:
            changed = _listed_files(rng, "AM", render, cwd, env)
        except (UnicodeDecodeError, ValueError) as exc:
            _warn(
                f"could not read the added and modified file list ({exc}); omitting no media body"
            )
    omit = {
        same_path_header(path): (path, removed)
        for path, removed in deleted.items()
        if kept is not None and not kept.keeps(path.decode("utf-8", "surrogateescape"))
    }
    media_paths = {
        same_path_header(path): path
        for path in changed
        if path.lower().endswith(_MEDIA_SUFFIXES)
        and kept is not None
        and not kept.keeps(path.decode("utf-8", "surrogateescape"))
    }
    sections: list[bytes] = []
    omitted = stubbed = media = 0
    keys: set[str] = set()
    for section in _SECTION_START.split(patch):
        first_line = section.split(b"\n", 1)[0]
        hit = omit.get(first_line)
        catalog = _catalog_path(first_line)
        if hit is not None and _is_deletion(section):
            sections.append(_stub(section, *hit))
            omitted += 1
        elif first_line in media_paths and _new_side_has_nul(section, cwd, env):
            sections.append(
                _cut(
                    section,
                    b"%s body omitted: %s is an image, video or audio file"
                    % (MARKER, quote_path(media_paths[first_line])),
                )
            )
            media += 1
        elif catalog is not None and kept is not None and not kept.keeps(catalog):
            read_before = functools.partial(_blob_before, section, cwd, env)
            section, count, removed = stub_catalog_hunks(section, catalog, read_before)
            sections.append(section)
            stubbed += count
            keys |= removed
        else:
            sections.append(section)
    if omitted < len(omit):
        # Fails toward MORE content: an unmatched deletion keeps its whole body.
        _warn(f"{len(omit) - omitted} deleted file(s) not found in the patch keep their body")
    if not omitted and not stubbed and not media:
        return patch
    return _summary(omitted, stubbed, keys, media) + b"".join(sections)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Print the review diff for RANGE, pure-removal bodies omitted."
    )
    parser.add_argument(
        "--base-commit",
        required=True,
        help="the base commit the security-relevant path lists are read from",
    )
    parser.add_argument("range", help="the git diff range, such as <merge-base>..<head>")
    args = parser.parse_args(argv)
    for value in (args.base_commit, args.range):
        if not value or value.startswith("-"):
            print(f"::error::review_diff: not a revision: {value!r}", file=sys.stderr)
            return 2
    try:
        out = build(args.range, args.base_commit)
    except GitError as exc:
        print(f"::error::review_diff: {exc}", file=sys.stderr)
        return 2
    sys.stdout.buffer.write(out)
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
