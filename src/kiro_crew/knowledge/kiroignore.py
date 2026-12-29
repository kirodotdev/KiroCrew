"""``.kiroignore`` -- per-project exclusion rules for knowledge folder scans.

A folder source otherwise has no way to honour the project's own notion of what
is generated: registering a directory holding several projects pulls whole
``cdk.out`` / coverage / lockfile trees into the Library at LLM cost, and the
only other remedy is that source's own ``ignore_patterns``. A
``.kiroignore`` file at the SOURCE ROOT moves that decision into the project,
where it can be committed and reviewed.

Syntax is a deliberate SUBSET of gitignore. Supported:

* ``#`` comments and blank lines; a leading ``\\#`` or ``\\!`` escapes the marker
* trailing ``/`` -- matches directories only
* leading ``/`` -- anchors the pattern at the source root
* any other embedded ``/`` -- also anchors at the root (gitignore's rule); a
  pattern with no separator matches that basename at any depth
* ``*`` (any run of non-separator characters), ``?`` (one non-separator),
  ``**`` -- crosses separators ONLY when it is a complete path segment: the
  ``**/`` prefix, a ``/**`` suffix, or a bare ``**``. A ``**`` that is not
  segment-aligned on both sides (``logs/**txt``, ``a**b``, ``a**/b``) is treated
  as two ordinary ``*`` and stays within a single segment.
* ``!`` negation -- among the rules that match a given path, the LAST one wins
* trailing whitespace is stripped

Deliberately NOT supported, so a reader is never misled about the fidelity:

* ``[a-z]`` character classes -- the brackets are matched literally
* backslash escapes other than a leading ``\\#`` / ``\\!``
* nested ``.kiroignore`` files in subdirectories -- root only
* a rule file that is a symlink or hardlink resolving OUTSIDE the source root,
  including one pointing at a protected file. The read is gated (see
  ``_read_rule_file``), so sharing one rule file across roots by symlink is
  ignored rather than followed; copy the file into each root instead.
* re-including a path underneath an excluded DIRECTORY. As in git, once a
  directory is excluded nothing inside it can be negated back in; the walk
  prunes the directory and never descends it.

``.gitignore`` is deliberately NOT read as a fallback. A folder scan treats a
file that stops being discovered as DELETED and archives its indexed items, so
honouring ``.gitignore`` implicitly would, on the next sweep, drop already
indexed documents out of every existing folder source whose root happens to be a
repository -- silent data loss the user never asked for. Creating a
``.kiroignore`` is an explicit act, so the same removal is the intent.
"""

from __future__ import annotations

import codecs
import hashlib
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

KIROIGNORE_FILENAME = ".kiroignore"

# A rule file is hand-written config, so these ceilings only exist to stop a
# pathological or accidentally-huge file (a committed log renamed by mistake)
# from costing memory and regex-compile time on every scan.
MAX_FILE_BYTES = 64 * 1024
MAX_RULES = 1000


@dataclass(frozen=True)
class _Rule:
    regex: re.Pattern[str]
    dir_only: bool
    negated: bool


def _translate(pattern: str) -> str:
    """Convert one glob body (no leading/trailing ``/``) to a regex fragment."""
    out: list[str] = []
    # Index in ``out`` of the last ``*``, while only literals and ``?`` have followed it.
    star = -1
    i, n = 0, len(pattern)
    while i < n:
        if pattern.startswith("**/", i) and (i == 0 or pattern[i - 1] == "/"):
            # A ``**`` that forms a COMPLETE leading path segment (left-bounded by
            # ``/`` or the start, right-bounded by the ``/`` it consumes) matches
            # zero or more path segments. A ``**/`` that is NOT segment-aligned on
            # the left (``a**/b``) is not this form -- it falls through so each
            # ``*`` degrades to the within-segment ``[^/]*``. Adjacent ones
            # (``**/**/``) match what one matches, so they share one group: a
            # second would let the engine try every split of the path between them.
            if out[-1:] != ["(?:[^/]+/)*"]:
                out.append("(?:[^/]+/)*")
            star = -1
            i += 3
        elif pattern.startswith("**", i) and (i == 0 or pattern[i - 1] == "/") and i + 2 == n:
            # A ``**`` that forms a COMPLETE path segment -- left-bounded by ``/``
            # or the start AND right-bounded by the end of the pattern (a bare
            # ``**`` or a segment-final ``logs/**``) -- crosses separators and
            # matches everything below that point. A ``**`` that starts a segment
            # without ending one (``logs/**txt``, ``**a``, ``a/**b``) is NOT this
            # form: it falls through so each ``*`` degrades to the within-segment
            # ``[^/]*`` and cannot cross a separator.
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            # A ``*`` and the fixed text up to the next ``*`` (literals and ``?``)
            # become one atomic lazy group, ``(?>[^/]*?<text>)``, as in
            # ``fnmatch.translate``: the shortest run that reaches the text never
            # loses a match, and stars that cannot backtrack against each other
            # keep matching linear in the name. The last ``*`` stays greedy;
            # adjacent stars (``a**b``) are one.
            if star < 0 or star < len(out) - 1:
                if star >= 0:
                    out[star:] = [f"(?>[^/]*?{''.join(out[star + 1:])})"]
                star = len(out)
                out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return "".join(out)


def _compile(line: str) -> _Rule | None:
    """Compile one raw ``.kiroignore`` line, or ``None`` if it carries no rule."""
    # Trailing whitespace is not significant; escaped trailing spaces are out of
    # scope (documented), so this strip is unconditional.
    line = line.rstrip()
    if not line or line.lstrip().startswith("#"):
        return None

    negated = False
    if line.startswith("!"):
        negated = True
        line = line[1:]
    elif line.startswith("\\#") or line.startswith("\\!"):
        line = line[1:]
    if not line:
        return None

    dir_only = line.endswith("/")
    body = line[:-1] if dir_only else line
    # gitignore anchors any pattern carrying a separator anywhere other than as
    # its trailing character (already removed above); everything else matches
    # that basename at any depth. A leading "/" only anchors -- it is not part
    # of the pattern to match.
    anchored = "/" in body
    body = body.lstrip("/")
    if not body:
        return None
    prefix = "" if anchored else "(?:[^/]+/)*"
    try:
        regex = re.compile(f"^{prefix}{_translate(body)}$")
    except re.error:
        # One unusable pattern must not cost the whole file.
        logger.debug("Ignoring unusable .kiroignore pattern: %r", line)
        return None
    return _Rule(regex=regex, dir_only=dir_only, negated=negated)


class KiroIgnore:
    """Compiled ``.kiroignore`` rule set, matched against root-relative paths."""

    def __init__(self, rules: list[_Rule]) -> None:
        self._rules = rules

    def __bool__(self) -> bool:
        return bool(self._rules)

    def is_ignored(self, rel_path: str, *, is_dir: bool) -> bool:
        """True when *rel_path* (``/``-separated, relative to the source root) is excluded.

        Every ancestor directory is tested too, so a rule that excludes a
        directory excludes its whole subtree even when the walk reaches a file
        inside it directly.
        """
        if not self._rules or not rel_path or rel_path == ".":
            return False
        parts = [p for p in rel_path.split("/") if p and p != "."]
        for depth in range(1, len(parts) + 1):
            candidate = "/".join(parts[:depth])
            # Every prefix shorter than the full path is a directory by construction.
            if self._match(candidate, is_dir=is_dir or depth < len(parts)):
                return True
        return False

    def _match(self, path: str, *, is_dir: bool) -> bool:
        """Last matching rule wins, which is what makes ``!`` negation work."""
        result = False
        for rule in self._rules:
            if rule.dir_only and not is_dir:
                continue
            if rule.regex.match(path):
                result = not rule.negated
        return result


def _read_rule_file(path: Path, root: str | os.PathLike[str]) -> bytes | None:
    """Read the rule file through the centralized guarded-read helper.

    A source root is chosen by whoever registers the folder, so ``.kiroignore``
    is an attacker-influenceable path and must not be read with a bare ``open``.
    ``hooks.safe_read_file_bytes_nolink`` is the repo's hardened read, and each
    of its three guarantees matters for a rule file:

    * the RESOLVED target is screened by ``is_sensitive_path``, so a
      ``.kiroignore`` that is a symlink to a protected file (``~/.aws/credentials``
      and friends) is refused instead of having its lines parsed -- and logged --
      as ignore patterns;
    * ``within_root`` pins the OPENED descriptor's real path inside the source
      root, so a symlink or hardlink pointing out of the tree is refused even
      when its target is not itself classified sensitive. A rule file is project
      config; it has no reason to resolve outside the project it describes;
    * the open precedes the validation (``O_NOFOLLOW``, then ``fstat`` on the
      descriptor), so the inode validated is the inode read. That leaves no
      check-then-open window, and it puts the size ceiling on the bytes actually
      read rather than on a ``stat`` of a path that may not still be the same
      file.

    Returns the bytes, or ``None`` when the read is refused -- which the caller
    treats as "no exclusions", the same degradation as a malformed file.

    ``hooks`` is imported here rather than at module scope so the matcher itself
    stays stdlib-only, and the heavy module is pulled in only when a rule file
    actually exists.
    """
    from kiro_crew.hooks import safe_read_file_bytes_nolink

    # A file over MAX_FILE_BYTES raises ``FileTooLargeError``, which :func:`load`
    # reports on its own, apart from a refused read.
    return safe_read_file_bytes_nolink(str(path), str(root), max_bytes=MAX_FILE_BYTES)


#: Digests of rule files whose refused read has been logged: a sweep reads the file
#: again every pass, and one warning per file says all there is to say. Bounded by
#: :data:`_REFUSAL_REPORTED_MAX`; past it the set starts over (a file warns again).
_REFUSAL_REPORTED: set[bytes] = set()
_REFUSAL_REPORTED_MAX = 256


def _first_report(path: Path, kind: str) -> bool:
    """Record that *path* was warned about for *kind*; whether this is the first time.

    Each kind (``size``, ``refused``) is its own record, so a file that warned once
    for its size still warns when a later read of it is refused.
    """
    key = hashlib.sha256(f"{kind}\0{path}".encode("utf-8", "surrogatepass")).digest()[:16]
    if key in _REFUSAL_REPORTED:
        return False
    if len(_REFUSAL_REPORTED) >= _REFUSAL_REPORTED_MAX:
        _REFUSAL_REPORTED.clear()
    _REFUSAL_REPORTED.add(key)
    return True


def _report_refused(path: Path) -> None:
    """Log once that *path* exists but its read was refused, so its rules do not apply."""
    if not _first_report(path, "refused"):
        return
    logger.warning(
        "%r exists but could not be read safely (a link, a file outside the folder, "
        "or a protected file), so its rules are not applied", path)


def load(root: str | os.PathLike[str]) -> KiroIgnore | None:
    """Load ``<root>/.kiroignore``, or ``None`` when there is nothing to apply.

    Never raises: the file is user-authored and read on every sweep, so an
    unreadable, oversized, undecodable, or guard-refused one degrades to "no
    extra exclusions" rather than failing the scan. A single unusable pattern is
    dropped and the rest of the file still applies.
    """
    try:
        path = Path(root) / KIROIGNORE_FILENAME
        # Existence fast path only, NOT the security gate: this runs on every
        # sweep and the common case is that no rule file exists. ``is_file()``
        # follows symlinks, so what may actually be read is decided by the
        # guarded read below.
        if not path.is_file():
            return None
        from kiro_crew.hooks import FileTooLargeError

        try:
            raw = _read_rule_file(path, root)
        except FileTooLargeError:
            if _first_report(path, "size"):
                logger.warning("Ignoring %s: larger than %d bytes", path, MAX_FILE_BYTES)
            return None
        if raw is None:
            _report_refused(path)
            return None
        # errors="replace" so a stray non-UTF-8 byte costs one pattern, not the
        # file; utf-8-sig so a BOM (Notepad) does not spoil the first pattern.
        # Windows PowerShell 5.1's Out-File and ``>`` write UTF-16 with a BOM;
        # read as UTF-8 every rule would be NUL-interleaved and match nothing.
        if raw[:2] in (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE):
            text = raw.decode("utf-16", errors="replace")
        else:
            text = raw.decode("utf-8-sig", errors="replace")
        if "\x00" in text:
            # No rule can contain NUL; this is BOM-less UTF-16 or a binary
            # file, and its rules will match nothing. Say so instead of
            # silently indexing everything the user meant to exclude.
            logger.warning(
                "%s in %s contains NUL characters, so its rules match nothing; "
                "save it as UTF-8", KIROIGNORE_FILENAME, root)
    except Exception:
        logger.debug("Could not read %s in %s", KIROIGNORE_FILENAME, root, exc_info=True)
        return None

    rules: list[_Rule] = []
    try:
        for line in text.splitlines():
            rule = _compile(line)
            if rule is not None:
                rules.append(rule)
            if len(rules) >= MAX_RULES:
                logger.warning(
                    "Truncating %s at %d rules", KIROIGNORE_FILENAME, MAX_RULES)
                break
    except Exception:
        logger.debug("Could not parse %s in %s", KIROIGNORE_FILENAME, root, exc_info=True)
        return None
    return KiroIgnore(rules) if rules else None
