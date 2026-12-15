"""Read file names out of a git patch the way ``git apply`` reads them.

A list of names is read with ``-z``, which prints every name verbatim. A patch has
no such mode. Its ``diff --git``, ``---`` and ``+++`` lines C-quote a name that holds
a control character, a double quote or a backslash, and with ``core.quotePath`` on
(git's default) a byte above 0x7f too: ``"b/caf\\303\\251.py"``. An unquoted name
that holds a space is followed by a TAB on the ``---`` and ``+++`` lines. And a name
can itself hold `` b/``, so the ``diff --git a/<old> b/<new>`` line does not split at
the first or the last one.

Stdlib only, so every script under ``scripts/`` and ``.github/scripts/`` can use it.
"""

from __future__ import annotations

import os
import re

#: The variables that set git's global pathspec mode. git refuses
#: ``--literal-pathspecs`` beside the glob or icase one (exit 128), and the literal or
#: noglob one makes a pattern such as ``*.py`` match nothing.
_PATHSPEC_MODES = frozenset(
    {"GIT_LITERAL_PATHSPECS", "GIT_GLOB_PATHSPECS", "GIT_NOGLOB_PATHSPECS", "GIT_ICASE_PATHSPECS"}
)


#: Config that changes what git prints, pinned to the form these readers parse.
SAFE_CONFIG = (
    "color.ui=never",
    "color.diff=never",
    "color.grep=never",
    "core.quotePath=true",
    "diff.noprefix=false",
    "diff.srcPrefix=a/",
    "diff.dstPrefix=b/",
    "diff.mnemonicPrefix=false",
    "diff.relative=false",
    "diff.context=3",
    "diff.ignoreSubmodules=none",
    "diff.interHunkContext=0",
    "diff.renames=true",
    "diff.renameLimit=1000",
    "diff.suppressBlankEmpty=false",
    "i18n.logOutputEncoding=UTF-8",
    "log.follow=false",
    "log.showSignature=false",
    "status.renames=true",
    "status.renameLimit=1000",
)
#: Subcommands that print a patch or a diff's names, and so take ``_PATCH_OPTIONS``.
_PATCH_COMMANDS = frozenset({"diff", "log", "show", "diff-tree", "diff-index", "diff-files"})
#: No external diff or text converter. Every gitlink listed, which a
#: ``submodule.<name>.ignore`` in the diffed tree's own ``.gitmodules`` hides past the
#: ``diff.ignoreSubmodules`` pin. And the hunks git prints with no ``diff.algorithm``
#: set, as CI's checkout has none.
_PATCH_OPTIONS = (
    "--no-ext-diff",
    "--no-textconv",
    "--ignore-submodules=none",
    "--diff-algorithm=myers",
    "--indent-heuristic",
)
#: Variables that point git at another repository, index or object store. A hook or
#: launcher can export them for its own checkout; these readers mean the one they run in.
_RELOCATION_VARS = frozenset(
    {
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_COMMON_DIR",
        "GIT_DIR",
        "GIT_INDEX_FILE",
        "GIT_NAMESPACE",
        "GIT_OBJECT_DIRECTORY",
        "GIT_WORK_TREE",
    }
)
_GLOBAL_WITH_VALUE = frozenset({"-C", "-c", "--git-dir", "--work-tree"})


def git_argv(*args: str) -> list[str]:
    """``git`` with *args*, its output config pinned (``SAFE_CONFIG``), and
    ``_PATCH_OPTIONS`` for a patch subcommand. Every git call whose output a script
    parses is built here; ``git_env`` is its environment."""
    pinned = [part for setting in SAFE_CONFIG for part in ("-c", setting)]
    words = list(args)
    at = 0
    while at < len(words) and words[at].startswith("-"):
        at += 2 if words[at] in _GLOBAL_WITH_VALUE else 1
    if at < len(words) and words[at] in _PATCH_COMMANDS:
        words[at + 1 : at + 1] = _PATCH_OPTIONS
    return ["git", *pinned, *words]


def git_env(environ: dict[str, str] | None = None) -> dict[str, str]:
    """*environ* (this process's by default) for ``git_argv``: no pathspec mode, under
    which git refuses a literal pathspec or reads a pattern as a name; no
    ``GIT_DIFF_OPTS``, which outranks a ``--unified=0`` on the command line; no
    ``_RELOCATION_VARS``, which would read another repository; and no ``GIT_TRACE*``,
    which can write trace lines into the stdout parsed. The caller's ``GIT_CONFIG_*``
    entries stay: a ``-c`` pin outranks them, and they can carry a
    ``safe.directory`` git needs to read the checkout at all."""
    source = os.environ if environ is None else environ
    dropped = _PATHSPEC_MODES | _RELOCATION_VARS | {"GIT_DIFF_OPTS"}
    return {k: v for k, v in source.items() if k not in dropped and not k.startswith("GIT_TRACE")}


# The escapes git's quote_c_style writes for a single letter; every other byte it
# quotes is three octal digits.
_LETTER_ESCAPES = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92}
_OCTAL = re.compile(r"[0-3][0-7]{2}")


def unquote(name: str) -> str:
    """The name git spells as *name*: a C-quoted spelling decoded, any other as it is.

    The decoded bytes are read as UTF-8 with replacement, as the callers read git's
    own output, so a quoted name compares equal to the same name printed raw.
    """
    if len(name) < 2 or not (name.startswith('"') and name.endswith('"')):
        return name
    body = name[1:-1]
    out = bytearray()
    at = 0
    while at < len(body):
        char = body[at]
        if char != "\\":
            out += char.encode("utf-8", "surrogateescape")
            at += 1
            continue
        letter = body[at + 1 : at + 2]
        if letter in _LETTER_ESCAPES:
            out.append(_LETTER_ESCAPES[letter])
            at += 2
        elif _OCTAL.fullmatch(body[at + 1 : at + 4]):
            out.append(int(body[at + 1 : at + 4], 8))
            at += 4
        else:
            raise ValueError(f"not a name git quoted: {name!r}")
    return out.decode("utf-8", "replace")


_LETTER_OF = {code: letter for letter, code in _LETTER_ESCAPES.items()}


#: Besides the ASCII controls: DEL, and the code points str.splitlines() also ends a
#: line at. Each is printed as the octal UTF-8 bytes git writes for it.
_LINE_BREAKING = frozenset("\x7f\x85\u2028\u2029")


def shown(name: str) -> str:
    """*name* for a line of output: C-quoted as git quotes it when it holds a
    control character or a code point that ends a line (``_LINE_BREAKING``), or
    starts with a double quote, which a reader would take for a quoted spelling;
    else as it is.

    Every name a script prints goes through this, so a name is never more than
    one line of output and never starts a line of its own; matching keeps the raw
    name. Any other name is printed as it is, so a printed
    test path is still the path pytest is given.
    """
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


def _quoted_prefix(text: str) -> str | None:
    """The C-quoted name *text* starts with, quotes included, or None."""
    if not text.startswith('"'):
        return None
    at = 1
    while at < len(text):
        if text[at] == "\\":
            at += 2
        elif text[at] == '"':
            return text[: at + 1]
        else:
            at += 1
    return None


def header_path(line: str) -> str | None:
    """The path a ``--- a/<path>`` or ``+++ b/<path>`` line names; None for /dev/null.

    A quoted name is unquoted. An unquoted one ends at a TAB, which git writes after
    a name that holds a space; a TAB inside a name is always quoted.
    """
    rest = line[len("+++ ") :].rstrip("\n")
    quoted = _quoted_prefix(rest)
    name = unquote(quoted) if quoted is not None else rest.split("\t", 1)[0]
    if name == "/dev/null":
        return None
    return name[2:] if name.startswith(("a/", "b/")) else name


def diff_git_path(line: str) -> str | None:
    """The path a ``diff --git a/<path> b/<path>`` line names, or None.

    git prints the same path on both halves unless the file was renamed or copied,
    and a rename names its new path on a ``rename to`` line instead. So the line is
    split where its two halves agree, which a path holding `` b/`` does not confuse.
    None when the halves differ.
    """
    names = line[len("diff --git ") :].rstrip("\n")
    quoted = _quoted_prefix(names)
    if quoted is not None:
        old = unquote(quoted)
        new_text = names[len(quoted) + 1 :]
        new = unquote(new_text)
    else:
        middle = len(names) // 2
        if names[middle : middle + 1] != " ":
            return None
        old, new = names[:middle], names[middle + 1 :]
    if old.startswith("a/") and new.startswith("b/") and old[2:] == new[2:]:
        return new[2:]
    return None
