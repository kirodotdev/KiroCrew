"""Whether a message selects a conditional steering guide in a Bot chat.

On a harness without native steering, a Bot chat's essentials inline a
conditional guide only when the user's text selects it, and otherwise carry a
pointer to the guide (:func:`kiro_crew.member_essential_context.documents_for_member`):
a ``fileMatch`` guide by a path its ``fileMatchPattern`` matches
(:func:`file_match_selected`).

A path is read the way people write one: without a sentence-final ``.`` or a bracket
that closes around it, with any Next.js ``(group)`` or ``[id]`` folder, npm ``@scope``
folder, ``+`` or ``~`` in it, and with a Markdown link's label and target read apart. A
path that starts with ``./``, or with the project's root (as the caller spelled it or
as it resolves) where a path starts, is also matched by its project-relative form; one
whose ``..`` leaves the project has none.

A pattern is a glob, and a ``/**/`` part also matches no folder. The plain
:func:`fnmatch.fnmatchcase` test over ``[\\w./\\\\-]+`` tokens runs first and in
full, so every path it selects is still selected, ``*`` keeps crossing ``/`` and a
lone folder name does not match ``dir/**``.

shortcut: paths are read with ``/`` separators and in the case they are typed, so a
backslash or drive-letter path, or another letter case on a case-insensitive volume,
gets no project-relative form; upgrade when Windows and WSL projects need it.

shortcut: beyond that first test, a pattern over ``_MAX_PATTERN`` characters is not read,
only the first ``_MAX_FOLDER_SKIPS`` ``/**/`` parts may match no folder, and at most
``_MAX_COMPARISONS`` path and glob pairs are compared, each cut logging a warning that
names the pattern; raise a limit if a real guide needs more. ``{a,b}`` stays literal.
"""

from __future__ import annotations

import fnmatch
import functools
import itertools
import logging
import posixpath
import re
from collections.abc import Iterable

logger = logging.getLogger(__name__)

_PATH_CHAR = r"[\w./\\-]"
_PATH_TOKEN = re.compile(_PATH_CHAR + "+")
_WHOLE_CHAR = r"[\w./\\()\[\]@+~-]"
_WHOLE_PATH = re.compile(_WHOLE_CHAR + "+")
_PATH_START = r"(?:^|(?<=[\s\"'`(\[<=:*]))"
_OPENER = {")": "(", "]": "["}
_REPEATED_FOLDERS = re.compile(r"/\*\*(?=/\*\*(?:/|$))")
_FOLDERS = "/**/"
_MAX_PATTERN = 1024
_MAX_FOLDER_SKIPS = 3
_MAX_COMPARISONS = 20_000


def file_match_selected(pattern: str, text: str, project_roots: Iterable[str] = ()) -> bool:
    """Whether a path in *text* matches the glob *pattern*; an empty pattern never matches.

    *project_roots* are the spellings of the project's absolute root that a
    message may use, such as the path the caller named and its resolved form.
    """
    if not pattern:
        return False
    typed = dict.fromkeys(_PATH_TOKEN.findall(text))
    if any(_fnmatch(token, pattern) for token in typed):
        return True
    if len(pattern) > _MAX_PATTERN:
        logger.warning(
            "fileMatchPattern longer than %d characters, read as plain fnmatch: %.80r",
            _MAX_PATTERN,
            pattern,
        )
        return False
    globs = _globs(pattern)
    paths = message_paths(text, tuple(project_roots))
    pairs = itertools.islice(itertools.product(paths, globs), _MAX_COMPARISONS)
    if any(_fnmatch(path, glob) for path, glob in pairs):
        return True
    if len(paths) * len(globs) > _MAX_COMPARISONS:
        logger.warning(
            "fileMatchPattern compared with the first %d path and glob pairs only: %.80r",
            _MAX_COMPARISONS,
            pattern,
        )
    return False


def _fnmatch(path: str, glob: str) -> bool:
    """Main's test of one path: fnmatch, with a leading ``**/`` also matching no folder."""
    return fnmatch.fnmatchcase(path, glob) or (
        glob.startswith("**/") and fnmatch.fnmatchcase(path, glob[3:])
    )


@functools.lru_cache(maxsize=1)
def message_paths(text: str, project_roots: tuple[str, ...]) -> tuple[str, ...]:
    """Each whole path of *text*, then its project-relative form where it has one.

    Main's ``[\\w./\\\\-]+`` tokens are left out: one cut from a longer path, such as
    ``src/main.py`` out of ``src/main.py~``, names a file the text does not. The guides
    of a snapshot read one message, so its paths up to the comparison bound are kept.
    """
    text = text.replace("](", "] (")
    paths = []
    for path in dict.fromkeys(_WHOLE_PATH.findall(text)):
        paths.append(_trim(path))
        if path.startswith(("(", "[")):
            paths.append(_trim(path[1:]))
    below = [path[2:] for path in paths if path.startswith("./")]
    for root in project_roots:
        under_root = rf"{_PATH_START}{re.escape(root.rstrip('/'))}/({_WHOLE_CHAR}+)"
        below += [_trim(rest) for rest in re.findall(under_root, text)]
    inside = [posixpath.normpath(path.lstrip("/")) for path in below]
    paths += [path for path in inside if path not in (".", "..") and not path.startswith("../")]
    return tuple(itertools.islice((p for p in dict.fromkeys(paths) if p), _MAX_COMPARISONS + 1))


def _trim(path: str) -> str:
    """*path* without a sentence-final ``.`` or a closing bracket it does not open."""
    if not path.endswith((".", ")", "]")):
        return path
    count = {bracket: path.count(bracket) for bracket in "()[]"}
    end = len(path)
    while end:
        last = path[end - 1]
        if last == ".":
            end -= 1
        elif last in _OPENER and count[last] > count[_OPENER[last]]:
            count[last] -= 1
            end -= 1
        else:
            break
    return path[:end]


def _globs(pattern: str) -> list[str]:
    """*pattern*, then each spelling with some of its ``/**/`` parts read as ``/``."""
    if _REPEATED_FOLDERS.sub("", pattern).count(_FOLDERS) > _MAX_FOLDER_SKIPS:
        logger.warning(
            "fileMatchPattern has more than %d /**/ parts, the rest need a folder: %.80r",
            _MAX_FOLDER_SKIPS,
            pattern,
        )
    return list(dict.fromkeys([pattern, *_folder_skips(_REPEATED_FOLDERS.sub("", pattern))]))


def _folder_skips(glob: str) -> list[str]:
    """*glob*, then each spelling with some of its first ``/**/`` parts read as ``/``."""
    pieces = glob.split(_FOLDERS)
    spellings = [pieces[0]]
    for index, piece in enumerate(pieces[1:]):
        joins = (_FOLDERS, "/") if index < _MAX_FOLDER_SKIPS else (_FOLDERS,)
        spellings = [head + join + piece for head in spellings for join in joins]
    return spellings
