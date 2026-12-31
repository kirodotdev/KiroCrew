"""argv[0] resolution and the batch-launcher guard shared by the scripts' command runners.

Stdlib only, and loaded by path (the scripts directory is not a package).

Two problems a bare ``subprocess.run(["gh", ...])`` has on Windows:

* CreateProcess appends only ``.exe`` when it searches PATH, so a ``gh.cmd`` /
  ``git.cmd`` launcher (scoop, npm, corporate shims) is invisible to it although
  every shell finds it. ``shutil.which`` honors PATHEXT.
* A bare name is searched in the CURRENT DIRECTORY first, and these scripts run
  inside a checked-out repository, so a checkout carrying its own ``gh.exe``
  would win the lookup. ``which`` is therefore asked about each ABSOLUTE PATH
  entry by name, never about the bare name, which keeps both the current
  directory and relative PATH entries out of the search.

Launching a ``.cmd``/``.bat`` file makes cmd.exe the real parser of the argument
list, and cmd.exe expands metacharacters inside arguments (CVE-2024-24576,
"BatBadBut"). Arguments here carry values read from GitHub and the checkout
(branch names, jq programs, PR bodies), so when the resolved target is a batch
launcher, any argument holding a cmd.exe metacharacter is refused rather than
passed through.
"""

import os
import re
import shutil

# What cmd.exe expands inside an argument when it runs a .cmd/.bat file.
CMD_META = '^&|<>%!"\r\n'

# Config that changes what git prints, pinned on each git call whose output a
# script parses (``git_output``). The same set as ``scripts/git_names.SAFE_CONFIG``;
# a test keeps the copies equal, since these scripts load alone.
GIT_OUTPUT_CONFIG = (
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
_PATCH_COMMANDS = frozenset({"diff", "log", "show", "diff-tree", "diff-index", "diff-files"})
# The same options as ``scripts/git_names._PATCH_OPTIONS``: no external diff or text
# converter, every gitlink listed whatever the diffed tree's ``.gitmodules`` ignores,
# and the hunks git prints with no ``diff.algorithm`` set.
_PATCH_OPTIONS = [
    "--no-ext-diff",
    "--no-textconv",
    "--ignore-submodules=none",
    "--diff-algorithm=myers",
    "--indent-heuristic",
]
# Variables that point git at another repository, index or object store, as a hook
# or launcher exports them for its own checkout.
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


def git_output(args):
    """``["git", <-c pins>, *args[1:]]`` for an ``args`` that starts with ``git``, with
    ``_PATCH_OPTIONS`` for a patch subcommand."""
    words = list(args[1:])
    if words and words[0] in _PATCH_COMMANDS:
        words[1:1] = _PATCH_OPTIONS
    return ["git"] + [p for setting in GIT_OUTPUT_CONFIG for p in ("-c", setting)] + words


def git_output_env(environ):
    """*environ* without the pathspec modes, under which git refuses a literal
    pathspec or reads a pattern as a name; without ``GIT_DIFF_OPTS``, which outranks
    a ``--unified`` on the command line; without ``_RELOCATION_VARS``, which would
    read another repository; and without ``GIT_TRACE*``, which can write into the
    stdout parsed. ``GIT_CONFIG_*`` entries stay: a ``-c`` pin outranks them, and they
    can carry a ``safe.directory`` git needs."""
    return {
        k: v
        for k, v in environ.items()
        if not k.endswith("_PATHSPECS")
        and k != "GIT_DIFF_OPTS"
        and k not in _RELOCATION_VARS
        and not k.startswith("GIT_TRACE")
    }


# The bytes git's quote_c_style writes as a backslash and one letter; any other byte
# it quotes is written as three octal digits.
C_LETTER_ESCAPES = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92}
_C_OCTAL_ESCAPE = re.compile(r"[0-3][0-7]{2}")


def git_unquoted_bytes(name):
    """The bytes of the name git C-quoted as *name*, or None when *name* is not
    wrapped in double quotes or holds an escape git does not write.

    The one decoder of git's quoted names in these scripts; each caller decodes the
    bytes the way it reads the rest of git's output. A character outside an escape
    is encoded back with surrogateescape, the inverse of how the callers decode."""
    if len(name) < 2 or not (name.startswith('"') and name.endswith('"')):
        return None
    body, out, at = name[1:-1], bytearray(), 0
    while at < len(body):
        if body[at] != "\\":
            out += body[at].encode("utf-8", "surrogateescape")
            at += 1
        elif body[at + 1 : at + 2] in C_LETTER_ESCAPES:
            out.append(C_LETTER_ESCAPES[body[at + 1]])
            at += 2
        elif _C_OCTAL_ESCAPE.fullmatch(body[at + 1 : at + 4]):
            out.append(int(body[at + 1 : at + 4], 8))
            at += 4
        else:
            return None
    return bytes(out)


# Shell conventions for "could not run": 127 not found, 126 refused to execute.
RC_NOT_FOUND = 127
RC_REFUSED = 126


def which(name):
    """``name`` from PATH's absolute entries only (PATHEXT applied), or None.

    PATHEXT is applied here: before Python 3.12, ``shutil.which`` adds no
    PATHEXT suffix to a name with a directory part.
    """
    names = [name]
    if os.name == "nt":
        exts = [e for e in (os.environ.get("PATHEXT") or ".COM;.EXE;.BAT;.CMD").split(";") if e]
        if not name.lower().endswith(tuple(e.lower() for e in exts)):
            names = [name + e for e in exts]
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        if entry and os.path.isabs(entry):
            for candidate in names:
                found = shutil.which(os.path.join(entry, candidate))
                if found:
                    return found
    return None


def resolve(args):
    """Vet a command before it is spawned.

    Returns ``(argv, None)`` with argv[0] replaced by the resolved executable, or
    ``(None, (rc, "", message))`` -- the ``(returncode, stdout, stderr)`` shape
    every runner returns -- when it must not be spawned: rc 127 when argv[0] is
    not found on PATH's absolute entries, rc 126 when it resolves to a batch
    launcher and an argument carries a cmd.exe metacharacter. An argv[0] that
    already names a path (it contains a directory part) is used as given; only
    a bare name is looked up.
    """
    name = str(args[0])
    exe = name if os.path.dirname(name) else which(name)
    if exe is None:
        return None, (RC_NOT_FOUND, "", "{}: not found on PATH".format(name))
    rest = [str(a) for a in args[1:]]
    if exe.lower().endswith((".cmd", ".bat")) and any(ch in a for a in rest for ch in CMD_META):
        return None, (
            RC_REFUSED,
            "",
            "{}: refusing batch-file launch with cmd.exe metacharacters in arguments".format(name),
        )
    return [exe] + rest, None
