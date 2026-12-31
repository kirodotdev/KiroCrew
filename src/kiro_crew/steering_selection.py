"""Whether a message selects a conditional steering guide in a Bot chat.

On a harness without native steering, a Bot chat's essentials inline a conditional guide
only when the user's text selects it, and otherwise carry a pointer to the guide
(:func:`kiro_crew.member_essential_context.documents_for_member`): a ``fileMatch`` guide by
a path its ``fileMatchPattern`` matches (:func:`file_match_selected`), any conditional
guide by ``#<name>`` (:func:`guide_mentions`).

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
import hashlib
import itertools
import logging
import posixpath
import re
from collections.abc import Collection, Iterable, Mapping
from pathlib import Path

logger = logging.getLogger(__name__)

_PATH_CHAR = r"[\w./\\-]"
_PATH_TOKEN = re.compile(_PATH_CHAR + "+")
_WHOLE_CHAR = r"[\w./\\()\[\]@+~-]"
_WHOLE_PATH = re.compile(_WHOLE_CHAR + "+")
_PATH_START = r"(?:^|(?<=[\s\"'`(\[<=:*]))"
_OPENER = {")": "(", "]": "["}
_REPEATED_FOLDERS = re.compile(r"/\*\*(?=/\*\*(?:/|$))")
_FOLDERS = "/**/"
_MENTION = re.compile(r"(?<![\w-])#")
# A ``#name`` ends where the text stops spelling a guide name: after ``.md`` when no
# word, ``-`` or ``.x`` follows, or before a character other than a word character,
# ``-`` or a symbol file names hold.
_NAME_END = r"(?:\.[mM][dD](?![\w-]|\.\w)|(?![\w+@#$%&=~^-]|\.[\w+@#$%&=~^-]))"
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


def guide_mentions(text: str, guide_names: Collection[str]) -> set[str]:
    """The *guide_names* that *text* names as ``#<name>``, with or without ``.md``.

    Each ``#`` names the longest of *guide_names* it spells, and the text that name spells
    is not read again, so ``#api(v2)`` names only ``api(v2).md``; *text* is read once.
    """
    longest_first = sorted(set(guide_names), key=lambda name: (-len(name), name))
    if not longest_first:
        return set()
    spelling = re.compile("(" + "|".join(map(re.escape, longest_first)) + ")" + _NAME_END)
    named = set()
    resume = 0
    for mention in _MENTION.finditer(text):
        if mention.start() < resume:
            continue
        spelled = spelling.match(text, mention.end())
        if spelled:
            named.add(spelled.group(1))
            resume = spelled.end()
    return named


def selection_pointer(path: Path, inclusion: str, fields: Mapping[str, str], body: str) -> str:
    """The pointer a snapshot carries for a conditional guide its message does not select."""
    condition = {
        "manual": f"Only when the user explicitly requests #{path.stem} or this guide.",
        "filematch": "Only before working on a file matching fileMatchPattern; an empty pattern never matches.",
        "auto": "Only when the description is relevant to the current task; an empty description requires an explicit request.",
    }[inclusion]
    return (
        "CONDITIONAL GUIDE, NOT ACTIVE INSTRUCTIONS. "
        + condition
        + f"\nRead {path} with the file tool when that condition holds, then apply its full current contents."
        + f"\nDescription: {fields.get('description', '')}"
        + f"\nfileMatchPattern: {fields.get('fileMatchPattern', '')}"
        + f"\nContent version: {hashlib.sha256(body.encode('utf-8')).hexdigest()}"
    )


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
