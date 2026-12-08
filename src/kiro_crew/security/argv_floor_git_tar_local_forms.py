"""Recognise a command line made wholly of a few local file-operation forms.

The git/tar-to-self floor reads a line twice, as written and lowered, and refuses
it when the two readings disagree on their frames (``_git_tar_read``).  A long value
in a same-line variable can make them disagree on a line that runs neither git nor
tar.  This module answers one question for that refusal: is EVERY part of the line
one of the forms below?  A yes means the line starts no transport, whatever its
variables hold, because the only programs it can run are the ones named here.

The forms, each a whole command ended by ``;``, a newline or the end of the line:

* ``cd <path>``
* ``NAME=<path>`` on its own
* ``mkdir [-p] <path>...`` and ``touch <path>...``
* ``ls [<path>...] | xargs -I{} echo <arg>...`` (``-i{}`` and ``cp`` too)

A path is plain path characters, with ``$NAME`` / ``${NAME}`` of a name an earlier
assignment of the line set.  ``{}`` is read only in the arguments of the ``xargs``
child.  Anything else fails: a quote, a ``:``, a substitution, ``&&``, a group, a
redirection, any other program, an option word, an empty command before a ``;``, a
name that changes how the shell finds or loads a command.  A name whose value the
shell computes (``RANDOM``) only changes an argument, so it is not on that list.

shortcut: a fixed list, so an ordinary line with one more program keeps the refusal;
widen it only with a form whose every program is local, never with a general reader.
"""

from __future__ import annotations

import re

#: Longer lines are not read: the answer stays "not recognised".
_LOCAL_FORM_MAX_LINE = 4096

#: Every character a recognised line may hold.  No ``:``, quote, backslash, backtick,
#: parenthesis, ``&``, ``<`` or ``>``, so no host:path word and no nested command.
_LOCAL_FORM_CHARS_RE = re.compile(r"[A-Za-z0-9._/\-${}=| \t\n;]*")
_LOCAL_FORM_ASSIGNMENT_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=[A-Za-z0-9._/][A-Za-z0-9._/-]*")
_LOCAL_FORM_REFERENCE_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")
_LOCAL_FORM_PATH_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._/-"
)

#: A ``;`` with no command before it: the shell rejects the line.
_LOCAL_FORM_EMPTY_COMMAND_RE = re.compile(r"(?:^|[;\n])[ \t]*;")

#: Names whose value changes how the shell finds, reads or loads a command (lowered).
_LOCAL_FORM_OWNED_NAMES = frozenset(
    ("ifs", "path", "env", "cdpath", "globignore", "shellopts", "bashopts", "ps4")
)
_LOCAL_FORM_OWNED_PREFIXES = ("bash_", "ld_", "dyld_")


def _is_known_local_line(line: str) -> bool:
    """True if every command of *line* is one of this module's local forms."""
    if len(line) > _LOCAL_FORM_MAX_LINE or _LOCAL_FORM_CHARS_RE.fullmatch(line) is None:
        return False
    if _LOCAL_FORM_EMPTY_COMMAND_RE.search(line) is not None:
        return False
    names: "set[str]" = set()
    lowered: "set[str]" = set()

    def is_path(word: str, marker: bool = False) -> bool:
        if not word or word.startswith("-"):
            return False
        at = 0
        while at < len(word):
            reference = _LOCAL_FORM_REFERENCE_RE.match(word, at)
            if reference is not None:
                if (reference.group(1) or reference.group(2)) not in names:
                    return False
                at = reference.end()
            elif marker and word.startswith("{}", at):
                at += 2
            elif word[at] in _LOCAL_FORM_PATH_CHARS:
                at += 1
            else:
                return False
        return True

    seen = False
    for command in re.split(r"[;\n]", line):
        words = command.split()  # blanks and tabs only: the line holds no other space
        if not words:
            continue
        seen = True
        head, rest = words[0], words[1:]
        assignment = _LOCAL_FORM_ASSIGNMENT_RE.fullmatch(head) if not rest else None
        if assignment is not None:
            name = assignment.group(1).lower()
            if name in lowered or name in _LOCAL_FORM_OWNED_NAMES:
                return False
            if name.startswith(_LOCAL_FORM_OWNED_PREFIXES):
                return False
            names.add(assignment.group(1))
            lowered.add(name)
        elif head == "cd":
            if len(rest) != 1 or not is_path(rest[0]):
                return False
        elif head in ("mkdir", "touch"):
            if head == "mkdir" and rest[:1] == ["-p"]:
                rest = rest[1:]
            if not rest or not all(map(is_path, rest)):
                return False
        elif head == "ls" and rest.count("|") == 1:
            pipe = rest.index("|")
            child = rest[pipe + 1 :]
            if not all(map(is_path, rest[:pipe])) or len(child) < 4 or child[0] != "xargs":
                return False
            if child[1] not in ("-I{}", "-i{}") or child[2] not in ("echo", "cp"):
                return False
            if not all(is_path(word, marker=True) for word in child[3:]):
                return False
        else:
            return False
    return seen
