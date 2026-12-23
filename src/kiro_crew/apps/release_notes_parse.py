"""Split an app's release-notes markdown into keyed sections, within the host's caps.

A pure string function with no I/O, so the rules are tested directly;
``release_notes_read`` reads the file and calls in.

## Sections

A section starts at any line the host changelog's ``_H2_RE`` matches (``## `` and a
non-space) and runs to the next one. Text before the first heading is ignored. A line
inside a fenced code block (opened by a line starting ```` ``` ```` or ``~~~``, after
leading spaces) never starts a section, so a ``## `` line in a code sample stays in
its body. A ``#`` or ``###`` line is body text: ``_H2_RE`` needs whitespace right
after the two hashes.

## Keys

A section is identified by its heading, never by a version: many app changelogs do
not number their releases. The title is the heading text with the ``## `` removed,
Unicode NFC applied, each whitespace run collapsed to one space, trimmed, and cut to
:data:`MAX_HEADING_UNITS`. The key is that title, except for repeated headings:

- the LAST copy of a heading in the file keeps the plain key, and each earlier copy
  is keyed ``title#`` plus the first 8 hex characters of the sha256 of its (capped)
  body. Changelogs put the newest section first, so a release that repeats a heading
  gets a new key and every key already seen stays the same;
- "last" counts every complete section in the text, including sections past
  :data:`MAX_SECTIONS`, so the section cap never changes a key;
- two earlier copies with the same heading and body get the same key and count as
  one section: the first is kept.

A renamed heading is a new key, so the section shows again. That is the documented
cost of keying by heading.

## Caps

Every text cap counts UTF-16 units (``_mirrored_len``), as the dashboard's
``.length`` does, so both sides cut at the same place.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass

from kiro_crew.apps.manifest_contributes import _mirrored_len
from kiro_crew.changelog import _H2_RE

#: Bytes of the file read. Kiro Crew's own changelog is about 217 KB; a busy app's
#: measured 116 KB. Changelogs are newest first, so the cut drops the oldest.
MAX_FILE_BYTES = 256 * 1024
#: Sections parsed; later ones are ignored. Also bounds the seen set per app.
MAX_SECTIONS = 200
#: A heading, and so a title and the stem of a key.
MAX_HEADING_UNITS = 200
#: A section body, cut at a line boundary. The same bound as a notification body.
MAX_BODY_UNITS = 20_000
#: Unseen sections one app shows per dialog; the rest are acknowledged unseen.
MAX_SHOWN_SECTIONS = 10
#: Apps per dialog; the rest wait for the next page load.
MAX_APPS_PER_DIALOG = 3
#: An app's ``displayName`` in its part's header.
MAX_DISPLAY_NAME_UNITS = 40

_FENCES = ("```", "~~~")
_WHITESPACE_RUN = re.compile(r"\s+")
_HEADING_PREFIX = re.compile(r"^##\s+")


@dataclass(frozen=True)
class Section:
    key: str
    title: str
    body: str
    #: Whether the body was cut to :data:`MAX_BODY_UNITS`.
    truncated: bool = False

    def to_dict(self) -> dict[str, object]:
        out: dict[str, object] = {"key": self.key, "title": self.title, "body": self.body}
        if self.truncated:
            out["truncated"] = True
        return out


def cut_units(text: str, limit: int) -> str:
    """*text* cut to at most *limit* UTF-16 units, never inside a surrogate pair."""
    if _mirrored_len(text) <= limit:
        return text
    used = 0
    for index, char in enumerate(text):
        width = 2 if ord(char) > 0xFFFF else 1
        if used + width > limit:
            return text[:index]
        used += width
    return text


def cap_display_name(name: str) -> str:
    """*name* within :data:`MAX_DISPLAY_NAME_UNITS`, an ellipsis marking a cut."""
    if _mirrored_len(name) <= MAX_DISPLAY_NAME_UNITS:
        return name
    return cut_units(name, MAX_DISPLAY_NAME_UNITS - 1) + "…"


def section_hash(key: str) -> str:
    """The seen-state token for *key*: 16 hex characters of its sha256.

    The host's state stores these, never the key, so it holds no app text and every
    entry has one size.
    """
    return hashlib.sha256(key.encode("utf-8", errors="surrogatepass")).hexdigest()[:16]


def _title(heading: str) -> str:
    text = unicodedata.normalize("NFC", _HEADING_PREFIX.sub("", heading, count=1))
    return cut_units(_WHITESPACE_RUN.sub(" ", text).strip(), MAX_HEADING_UNITS)


def _cap_body(lines: list[str]) -> tuple[str, bool]:
    """The body's lines joined, blank edges trimmed, cut at a line boundary."""
    start, end = 0, len(lines)
    while start < end and not lines[start].strip():
        start += 1
    while end > start and not lines[end - 1].strip():
        end -= 1
    kept: list[str] = []
    used = 0
    for line in lines[start:end]:
        width = _mirrored_len(line) + (1 if kept else 0)
        if used + width > MAX_BODY_UNITS:
            if not kept:
                # One line longer than the whole cap: cut inside it rather than
                # return an empty body.
                kept.append(cut_units(line, MAX_BODY_UNITS))
            return "\n".join(kept), True
        kept.append(line)
        used += width
    return "\n".join(kept), False


def _split(text: str) -> list[tuple[str, list[str]]]:
    """``(heading line, body lines)`` for every section, in file order."""
    sections: list[tuple[str, list[str]]] = []
    fence = ""
    for line in text.splitlines():
        lead = line.lstrip(" ")
        if fence:
            width = len(lead) - len(lead.lstrip(fence[0]))
            if width >= len(fence) and not lead[width:].strip():
                fence = ""
        elif lead.startswith(_FENCES):
            # A shorter run can be content inside a longer fence.
            width = len(lead) - len(lead.lstrip(lead[0]))
            fence = lead[0] * width
        elif _H2_RE.match(line):
            sections.append((line, []))
            continue
        if sections:
            sections[-1][1].append(line)
    return sections


def parse_sections(text: str, *, cut_short: bool = False) -> list[Section]:
    """The keyed sections of *text*, newest (first in the file) first.

    *cut_short* says *text* stops at the byte cap rather than at the end of the
    file: its last section is then incomplete, so it is dropped and its heading does
    not count toward the repeated-heading rule.
    """
    raw = _split(text)
    if cut_short and raw:
        raw.pop()
    capped = [(_title(heading), *_cap_body(lines)) for heading, lines in raw]
    last_index: dict[str, int] = {}
    for index, (title, _body, _cut) in enumerate(capped):
        last_index[title] = index
    sections: list[Section] = []
    keys: set[str] = set()
    for index, (title, body, cut) in enumerate(capped):
        if last_index[title] == index:
            key = title
        else:
            digest = hashlib.sha256(body.encode("utf-8", errors="surrogatepass")).hexdigest()
            key = f"{title}#{digest[:8]}"
        if key in keys:
            continue
        keys.add(key)
        sections.append(Section(key=key, title=title, body=body, truncated=cut))
        if len(sections) >= MAX_SECTIONS:
            break
    return sections


__all__ = [
    "MAX_APPS_PER_DIALOG",
    "MAX_BODY_UNITS",
    "MAX_DISPLAY_NAME_UNITS",
    "MAX_FILE_BYTES",
    "MAX_HEADING_UNITS",
    "MAX_SECTIONS",
    "MAX_SHOWN_SECTIONS",
    "Section",
    "cap_display_name",
    "cut_units",
    "parse_sections",
    "section_hash",
]
