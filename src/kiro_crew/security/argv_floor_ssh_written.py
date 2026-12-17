"""The words as written that the ssh self-target floor gives its nested readings.

The floor reads a wrapper's option words in the case they were written: ``sudo -H``
takes no value, ``sudo -h`` takes one. The line itself gets its submitted text. This
module finds that text for three readings nested in the line: each double-quoted
``$( )`` body, each quoted script that opens with an assignment, and (through
:func:`_written_nested`) each function body bound to a same-line call. Each is found by
running the same step on the written line, and is kept only where it stands at the same
place as the lowered reading and lowers to it exactly; everywhere else the reading stays
lowered. The floor (``argv_floor_ssh._unsubstituted``) also drops a written text that its
pre-walk changes or whose frame tokens put a ``-`` into a word
(:func:`_resolves_no_option_word`). A change to when a nested reading keeps its written
case goes here.

``kiro_crew.security.argv_floor`` serves every name defined here, and a patch through it
reaches this module (:mod:`kiro_crew._facade_mirror`). This module reads the script
finder and payload walk in ``argv_floor_self``, the body finder in ``shell_commands``
and the tokenizer in ``shell_normalizer``, all below it. ``argv_floor_ssh`` and
``argv_floor_ssh_bodies`` import from here.
"""

from __future__ import annotations

from collections import Counter

from . import shell_commands as _shell_commands
from . import shell_normalizer as _shell_normalizer
from .argv_floor_self import _quoted_assignment_scripts, _shell_payload_sources


def _written_nested(nested: str, written: "str | None") -> "str | None":
    """*written* as the submitted text of a nested reading of *nested*, or None: only a
    spelling of *nested* with upper case (lowercase text would turn on the case-arm and
    ``sudo -e`` readings), never where *nested* holds ``<<`` or ``case`` anywhere, and
    never where *nested* carries a shell payload of its own: the line's frame walk pairs
    a payload's written frames with its lowered ones by count."""
    if written is None or written == nested or written.lower() != nested:
        return None
    if "<<" in nested or "case" in nested:
        return None
    return written if len(_shell_payload_sources(nested)) == 1 else None


def _written_bodies(
    bodies: "list[str]", unmasked: str, written: "str | None", messages: bool
) -> "list[str | None]":
    """Each of *bodies*, the double-quoted ``$( )`` bodies of *unmasked*, as written in
    *written* (*unmasked* as written), or None: only where the written line holds its
    bodies at the same spans, each kept where :func:`_written_nested` allows."""
    found: "list[str | None]" = [None] * len(bodies)
    if bodies and written is not None and len(written) == len(unmasked):
        spans = _shell_commands._double_quoted_substitution_spans(unmasked)
        if _shell_commands._double_quoted_substitution_spans(written) == spans:
            found = list(_shell_commands._double_quoted_substitution_bodies(written, messages))
    return [_written_nested(body, w) for body, w in zip(bodies, found)]


def _resolves_no_option_word(*texts: str) -> bool:
    """Whether the frame walk's tokens of each of *texts* hold no word with a ``-`` that
    its tokens before resolution lack, so that each option word the written reading
    reads in its case was typed in that case, not built from a same-line value."""
    for text in texts:
        raw = Counter(_shell_normalizer._self_tokens(text, resolve=False))
        if Counter(w for w in _shell_normalizer._self_tokens(text) if "-" in w) - raw:
            return False
    return True


def _shells_read_alike(raw_text: str) -> bool:
    """Whether *raw_text*'s payload walk finds the sources it finds lowered, and each of
    those sources names the same shell payloads as written as lowered, in each tokenizing
    the walk and the script finder use. A shell named in upper case (``BASH``, which a
    case-insensitive file system runs) can carry one only lowered, where the script finder
    can merge it with another script that lowers to the same text."""
    n = _shell_normalizer
    walk = n._shell_payload_walk(raw_text)
    if [s.lower() for s, _ in walk] != _shell_payload_sources(raw_text.lower()):
        return False
    for source, _tokens in walk:
        for resolve in (True, False):
            written = n._self_tokens(source, resolve=resolve)
            lowered = n._self_tokens(source.lower(), resolve=resolve)
            for join in (True, False):
                payloads = n._nested_shell_payloads(written, allow_join=join)
                if [p.lower() for p in payloads] != n._nested_shell_payloads(
                    lowered, allow_join=join
                ):
                    return False
    return True


def _written_scripts(
    text_lower: str, raw_text: "str | None", scripts: "list[str]"
) -> "list[str | None]":
    """Each of *scripts*, the quoted assignment scripts of *text_lower*, as written in
    *raw_text*, or None. A script keeps its written text only where the written line's
    payload walk reads as the lowered one does (:func:`_shells_read_alike`),
    the written line yields the same scripts in the same order, and the script is written
    once and verbatim. The finder keeps each lowered text once, so one lowered script can
    stand for several spellings; with the same payloads on both sides, a lowered script
    that occurs once has one place, and a verbatim written script that lowers to it is the
    text there."""
    out: "list[str | None]" = [None] * len(scripts)
    if not scripts or raw_text is None or raw_text == text_lower:
        return out
    if len(raw_text) != len(text_lower) or raw_text.lower() != text_lower:
        return out
    if not _shells_read_alike(raw_text):
        return out
    found = _quoted_assignment_scripts(raw_text)
    if [written.lower() for written in found] != scripts:
        return out
    for i, (script, written) in enumerate(zip(scripts, found)):
        if text_lower.count(script) == 1 and written in raw_text:
            out[i] = _written_nested(script, written)
    return out
